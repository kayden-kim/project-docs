"""Run one model command or a unittest module, recording results and observed inputs."""

from importlib.util import module_from_spec, source_from_cache, spec_from_file_location
import json
import os
from pathlib import Path
import runpy
import sys
import traceback
import unittest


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


def test_ids(suite):
    for test in suite:
        if isinstance(test, unittest.TestSuite):
            yield from test_ids(test)
        else:
            yield test.id().removeprefix('_formal_tests.')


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


def properties():
    spec = spec_from_file_location('_formal_tests', sys.argv[0])
    module = module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    suite = unittest.TestLoader().loadTestsFromModule(module)
    ids = list(test_ids(suite)) if os.environ.get('FORMAL_COLLECT_IDS') == '1' else None
    collected = len(ids) if ids is not None else suite.countTestCases()
    result = unittest.TextTestRunner(resultclass=VerdictResult).run(suite)
    # A skipped or broken subtest must not cancel an assertion failure in the same method.
    failed = cases(result.failures)
    skipped = (cases(result.skipped) | cases(result.expectedFailures)) - failed
    unjudged = skipped | (cases(result.errors) - failed)
    executed = max(len(failed), result.testsRun - len(unjudged))
    counts = dict(collected=collected, executed=executed, skipped=min(len(skipped), collected - executed))
    if failed:
        if result.errors or result.skipped or result.expectedFailures:
            return dict(status='failed', reason='위반과 함께 실행 오류 또는 건너뛴 시험·하위 사례가 있습니다', **counts)
        return dict(status='failed', **counts)
    if result.errors or result.unexpectedSuccesses:
        return dict(status='not_run', reason='테스트 준비·실행 오류 또는 예상하지 않은 성공', **counts)
    if not collected or result.skipped or result.expectedFailures or result.testsRun != collected:
        return dict(status='not_run', reason='검사 0건, 건너뛰기 또는 실행 누락', **counts)
    if ids is not None:
        counts['test_ids'] = ids
    return dict(status='passed', **counts)


def main():
    root = Path.cwd().resolve()
    trace = Path(os.environ.pop('FORMAL_READS'))
    output = Path(os.environ.pop('FORMAL_RESULT'))
    check = os.environ.pop('FORMAL_CHECK_ID')
    scope = os.environ.pop('FORMAL_SCOPE')
    files = set()
    complete = sys.argv[1:2] != ['--no-reuse']
    sys.argv = sys.argv[1:] if complete else sys.argv[2:]
    if not sys.argv:
        sys.exit('사용법: formal_python.py [--no-reuse] 검사파일 [인수 ...]')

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

    sys.path[:0] = [str(Path(sys.argv[0]).resolve().parent), str(root)]
    sys.addaudithook(observe)
    try:
        result = model() if scope == 'formal' else properties()
    except (Exception, SystemExit) as error:
        traceback.print_exc()
        result = dict(status='not_run', reason=f'검사 실행 오류: {type(error).__name__}',
                      collected=0, executed=0, skipped=0)
    trace.write_text(json.dumps({'files': sorted(files), 'complete': complete}), encoding='utf-8')
    output.write_text(json.dumps(dict(check=check, **result)), encoding='utf-8')
    return {'passed': 0, 'failed': 1, 'not_run': 2}[result['status']]


if __name__ == '__main__':
    sys.exit(main())
