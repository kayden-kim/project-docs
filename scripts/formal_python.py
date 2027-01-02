"""Run one model command, one unittest module or a --suite of modules, recording results and observed inputs."""

import sys

# The runner points bytecode at an empty folder so a stale cache cannot hide a changed source. The adapter's
# own standard library imports keep their compiled caches; everything imported afterwards does not.
_prefix, sys.pycache_prefix = sys.pycache_prefix, None
from importlib.util import module_from_spec, source_from_cache, spec_from_file_location
import json
import os
from pathlib import Path
import runpy
from time import perf_counter_ns
import traceback
import unittest
sys.pycache_prefix = _prefix
del _prefix


def model():
    # A model entry point represents one atomic check. Only an explicit 1 is a counterexample.
    try:
        runpy.run_path(sys.argv[0], run_name='__main__')
    except SystemExit as exit:
        code = exit.code
    else:
        code = 0
    if code not in (None, 0, 1):
        return dict(status='not_run', reason=f'모델 실행 오류: {code}', collected=1, executed=0, skipped=0)
    return dict(status='failed' if code else 'passed', collected=1, executed=1, skipped=0)


def not_run(reason):
    return dict(status='not_run', reason=reason, collected=0, executed=0, skipped=0)


def test_ids(suite, prefix):
    for test in suite:
        if isinstance(test, unittest.TestSuite):
            yield from test_ids(test, prefix)
        else:
            yield test.id().removeprefix(prefix)


def cases(outcomes):
    """Ids of the test methods behind unittest outcomes; class and module fixtures are not tests."""
    found = (getattr(test, 'test_case', test) for test, _ in outcomes)
    return {id(test) for test in found if isinstance(test, unittest.TestCase)}


class VerdictResult(unittest.TextTestResult):
    """unittest also calls addFailure for assertions in setup, teardown and cleanup."""

    @staticmethod
    def in_body(test, frames):
        return any(frame.f_code.co_name == '_callTestMethod' and frame.f_locals.get('self') is test
                   for frame, _ in frames)

    def addFailure(self, test, err):
        if not self.in_body(test, traceback.walk_tb(err[2])):
            return self.addError(test, err)
        super().addFailure(test, err)

    def addSubTest(self, test, subtest, err):
        # subTest catches the exception inside the method, before its frame unwinds.
        if err is not None and not self.in_body(test, traceback.walk_stack(None)):
            return self.addError(subtest, err)
        super().addSubTest(test, subtest, err)


class TimedResult(VerdictResult):
    """Also time each test from setUp through its cleanups; class and module fixtures are outside."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.times = {}

    def startTest(self, test):
        super().startTest(test)
        self.started = perf_counter_ns()

    def stopTest(self, test):
        self.times[test.id()] = perf_counter_ns() - self.started
        super().stopTest(test)


def judge(name, path, collect_ids, timed):
    """Load one unittest module under its own name; return its verdict and, if collected, its test ids."""
    spec = spec_from_file_location(name, path)
    module = module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    suite = unittest.TestLoader().loadTestsFromModule(module)
    ids = list(test_ids(suite, f'{name}.')) if collect_ids else None
    collected = len(ids) if ids is not None else suite.countTestCases()
    result = unittest.TextTestRunner(resultclass=TimedResult if timed else VerdictResult).run(suite)
    # A skipped or broken subtest must not cancel an assertion failure in the same method.
    failed = cases(result.failures)
    skipped = (cases(result.skipped) | cases(result.expectedFailures)) - failed
    unjudged = skipped | (cases(result.errors) - failed)
    executed = max(len(failed), result.testsRun - len(unjudged))
    counts = dict(collected=collected, executed=executed, skipped=min(len(skipped), collected - executed))
    if failed:
        if result.errors or result.skipped or result.expectedFailures:
            return dict(status='failed', reason='위반과 함께 실행 오류 또는 건너뛴 시험·하위 사례가 있습니다', **counts), ids
        if len(result.failures) == 1:
            case, trace = result.failures[0]
            # A receipt without a specific assertion cannot prove which counterexample was repaired.
            marker = case.failureException.__name__ + ': '
            failures = [line for line in trace.splitlines() if line.startswith(marker)]
            if len(failures) == 1:
                method = case.id().removeprefix(f'{name}.')
                counts['replay'] = f'{Path(path).name}::{method}\n{failures[0].strip()}'
        return dict(status='failed', **counts), ids
    if result.errors or result.unexpectedSuccesses:
        return dict(status='not_run', reason='테스트 준비·실행 오류 또는 예상하지 않은 성공', **counts), ids
    if not collected or result.skipped or result.expectedFailures or result.testsRun != collected:
        return dict(status='not_run', reason='검사 0건, 건너뛰기 또는 실행 누락', **counts), ids
    if ids is not None:
        counts['test_ids'] = ids
        if timed:
            times = {test.removeprefix(f'{name}.'): ns for test, ns in result.times.items()}
            if times.keys() >= set(ids):
                counts['test_ns'] = {test: times[test] for test in ids}
    return dict(status='passed', **counts), ids


def properties(timed):
    collect = os.environ.get('FORMAL_COLLECT_IDS') == '1'
    result = judge('_formal_tests', sys.argv[0], collect, timed and collect)[0]
    # A fixed check need not register IDs, so repeated names must not start failing it.
    if timed and len(set(ids := result.get('test_ids', ()))) != len(ids):
        del result['test_ids']
        result.pop('test_ns', None)
    return result


def suite_selection(args):
    """Modules of the arguments before -- and the declared (modules, tests) counts of a folder selection.

    A folder selects its direct test_*.py files in name order, so both counts are required: a module or a
    test that disappears must not shrink the check silently.
    """
    files = args[:args.index('--')] if '--' in args else args
    if files[1:2] == ['--modules'] or (files and Path(files[0]).is_dir()):
        if (len(files) != 5 or files[1] != '--modules' or files[3] != '--tests'
                or not all(value.isdecimal() and int(value) for value in (files[2], files[4]))):
            raise ValueError('--suite의 폴더 선택은 --suite 폴더 --modules 모듈수 --tests 시험수 형식입니다')
        folder = Path(files[0])
        if folder.resolve() == Path.cwd().resolve():
            raise ValueError('--suite의 선택 폴더는 작업 트리의 하위 폴더여야 합니다')
        counts = int(files[2]), int(files[4])
        # Case-sensitive on every platform, unlike a glob on Windows.
        files = [(folder / name).as_posix() for name in sorted(os.listdir(folder))
                 if name.startswith('test_') and name.endswith('.py') and (folder / name).is_file()]
        if not files:
            raise ValueError(f'{folder.as_posix()}: 선택할 test_*.py 검사 파일이 없습니다')
    else:
        counts = None
        if len(files) < 2:
            raise ValueError('--suite에는 서로 다른 검사 파일이 2개 이상 필요합니다')
    paths = [Path(file).resolve() for file in files]
    if any(path.suffix != '.py' for path in paths):
        raise ValueError('--suite에는 .py 검사 파일을 지정하고 공통 인수 앞에 --를 붙이세요')
    if len(set(paths)) != len(paths):
        raise ValueError('--suite에 같은 검사 파일을 두 번 지정할 수 없습니다')
    # One import folder: same-named helpers of two folders would silently resolve to the first one.
    if len({path.parent for path in paths}) > 1:
        raise ValueError('--suite의 검사 파일은 한 폴더에 있어야 합니다')
    if not paths[0].is_relative_to(Path.cwd().resolve()):
        raise ValueError('--suite의 검사 파일은 작업 트리 안에 있어야 합니다')
    return files, paths, counts


def suite_files(args):
    """Validate arguments before --, resolving all paths before a test can change the directory."""
    return suite_selection(args)[:2]


def qualified(counts, label, ids, field):
    """Prefix one module's per-test entries, which must name exactly the tests it collected."""
    if not isinstance(counts, dict) or counts.keys() != set(ids):
        raise ValueError(f'{label}: {field}의 이름이 수집한 시험과 다릅니다')
    return {f'{label}::{name}': count for name, count in counts.items()}


def measurement(contract, path, label, ids, passed):
    """One module's statistics, with its test names qualified like the suite's test ids."""
    data = contract.read(path)
    if not isinstance(data, dict) or 'cases' not in data:
        raise ValueError(f'{label}: 모듈의 실제 판정 건수(cases)가 필요합니다')
    if 'test_cases' in data:
        counts = data['test_cases']
    elif len(ids) == 1:
        counts = {ids[0]: data['cases']}
    else:
        raise ValueError(f'{label}: 시험별 판정 건수(test_cases)가 필요합니다')
    data['test_cases'] = qualified(counts, label, ids, 'test_cases')
    if passed and not all(counts.values()):
        raise ValueError(f'{label}: 실제 판정 0건인 시험이 있습니다')
    if 'test_class_hits' in data:
        data['test_class_hits'] = qualified(data['test_class_hits'], label, ids, 'test_class_hits')
    return data


def suite_properties(selection, extra, contract, root, timed):
    """Judge several modules separately in this interpreter and report them as one check."""
    files, paths, expected = selection
    argv = sys.argv
    target = os.environ.pop('FORMAL_WORKLOAD', None)
    target = Path(target).resolve() if target else None
    sys.path.insert(0, str(paths[0].parent))
    results, total, gaps, measured, parts = {}, {}, [], set(), []
    for index, (file, path) in enumerate(zip(files, paths)):
        label = path.relative_to(root).as_posix()
        if target:
            part = Path(f'{target}.{index}')
            part.unlink(missing_ok=True)
            os.environ['FORMAL_WORKLOAD'] = str(part)
        sys.argv = [file, *extra]
        ids = []
        try:
            results[label], ids = judge(f'_formal_tests_{index}', path, True, timed)
        except (Exception, SystemExit) as error:
            traceback.print_exc()
            results[label] = not_run(f'검사 실행 오류: {type(error).__name__}')
        if len(set(ids)) != len(ids):
            gaps.append(f'{label}: 중복된 시험 ID')
        if target and part.exists():
            measured.add(label)
            try:
                data = measurement(contract, part, label, ids, results[label]['status'] == 'passed')
                parts.append((label, contract.validate_workload(data, label)))
            except (OSError, ValueError) as error:
                gaps.append(f'통계 수집 오류: {error}')
            part.unlink()
    sys.argv = argv
    # Generation, build and wait times are optional per module: drop a partial sum rather than understate it.
    partial = {key for key in contract.WORK_TIMES - contract.CASE_TIMES if any(key not in data for _, data in parts)}
    for label, data in parts:
        try:
            for key in partial:
                data.pop(key, None)
            # Modules name their children independently, like their tests.
            for child in data.get('children', ()):
                child['id'] = f'{label}::{child["id"]}'
            contract.add_generated_workload(total, data, label)
        except ValueError as error:
            gaps.append(f'통계 수집 오류: {error}')
    # Stays unset: a late writer must not replace the merged statistics.
    os.environ.pop('FORMAL_WORKLOAD', None)
    if measured and (absent := results.keys() - measured):
        gaps.append(f'FORMAL_WORKLOAD 통계가 없는 모듈: {", ".join(sorted(absent))}')
    counts = {key: sum(item[key] for item in results.values()) for key in ('collected', 'executed', 'skipped')}
    if expected:
        modules, tests = expected
        if len(files) != modules:
            gaps.append(f'--modules {modules}과 선택한 모듈 {len(files)}개가 다릅니다: {", ".join(results)}')
        if counts['collected'] != tests:
            gaps.append(f'--tests {tests}와 수집한 시험 {counts["collected"]}개가 다릅니다')
    # Partial statistics could satisfy a minimum on behalf of an unmeasured module.
    if total and not gaps:
        target.write_text(json.dumps(total), encoding='utf-8')
    problems = [f'{label}: {item["reason"]}' for label, item in results.items() if 'reason' in item] + gaps
    failed = any(item['status'] == 'failed' for item in results.values())
    if problems:
        return dict(status='failed' if failed else 'not_run', reason='; '.join(problems), **counts)
    if failed:
        violations = [item.get('replay') for item in results.values() if item['status'] == 'failed']
        if len(violations) == 1 and violations[0]:
            counts['replay'] = violations[0]
        return dict(status='failed', **counts)
    ids = [f'{label}::{name}' for label, item in results.items() for name in item['test_ids']]
    if all('test_ns' in item for item in results.values()):
        counts['test_ns'] = {f'{label}::{name}': ns for label, item in results.items()
                             for name, ns in item['test_ns'].items()}
    return dict(status='passed', test_ids=ids, **counts)


def main():
    root = Path.cwd().resolve()
    trace = Path(os.environ.pop('FORMAL_READS'))
    output = Path(os.environ.pop('FORMAL_RESULT'))
    check = os.environ.pop('FORMAL_CHECK_ID')
    scope = os.environ.pop('FORMAL_SCOPE')
    timed = os.environ.pop('FORMAL_FIXED_TIMING', None) == '1'
    files = set()
    complete = sys.argv[1:2] != ['--no-reuse']
    sys.argv = sys.argv[1:] if complete else sys.argv[2:]
    if not sys.argv:
        sys.exit('사용법: formal_python.py [--no-reuse] (검사파일 [인수 ...] | --suite 검사파일 검사파일 ... [-- 공통 인수 ...]'
                 ' | --suite 폴더 --modules N --tests M [-- 공통 인수 ...])')
    suite = sys.argv[0] == '--suite'
    selection = problem = None
    if suite:
        # The runner fingerprints this adapter dependency separately from each module's input trace.
        import formal_contract as contract
        # List a selected folder before the hook: the runner, not this trace, checks that every module is an input.
        try:
            selection = suite_selection(sys.argv[1:])
        except (OSError, ValueError) as error:
            problem = str(error)
            print(problem, file=sys.stderr)

    def observe(event, args):
        nonlocal complete
        if event == 'os.listdir':
            # Import path cache fills are not directory queries by the check. Module opens are traced below.
            caller = sys._getframe(1)
            if caller.f_globals.get('__name__') in ('importlib._bootstrap_external', '_frozen_importlib_external'):
                return
            complete = False
        elif event in ('os.scandir', 'subprocess.Popen', 'os.system', 'os.spawn', 'os.exec', 'os.fork'):
            complete = False
        if event != 'open' or not isinstance(args[0], (str, bytes)) or args[2] & os.O_WRONLY:
            return
        path = Path(os.fsdecode(args[0])).resolve()
        if not path.is_relative_to(root) or path.is_relative_to(root / '.work'):
            return
        if path.suffix == '.pyc' and path.parent.name == '__pycache__':
            path = Path(source_from_cache(str(path)))
        if path.is_file():
            files.add(path.relative_to(root).as_posix())

    sys.path[:0] = [str(root)] if suite else [str(Path(sys.argv[0]).resolve().parent), str(root)]
    sys.addaudithook(observe)
    try:
        if not suite:
            result = model() if scope == 'formal' else properties(timed)
        elif scope == 'formal':
            result = not_run('--suite는 구현 속성 검사에만 쓸 수 있습니다')
        elif problem:
            result = not_run(problem)
        else:
            extra = sys.argv[sys.argv.index('--') + 1:] if '--' in sys.argv else []
            timed = timed and os.environ.get('FORMAL_COLLECT_IDS') == '1'
            result = suite_properties(selection, extra, contract, root, timed)
    except (Exception, SystemExit) as error:
        traceback.print_exc()
        result = not_run(f'검사 실행 오류: {type(error).__name__}')
    if scope != 'formal':
        result['tool_observations'] = {'python_version': sys.version.split()[0]}
    trace.write_text(json.dumps({'files': sorted(files), 'complete': complete}), encoding='utf-8')
    output.write_text(json.dumps(dict(check=check, **result)), encoding='utf-8')
    return {'passed': 0, 'failed': 1, 'not_run': 2}[result['status']]


if __name__ == '__main__':
    sys.exit(main())
