# /// script
# requires-python = ">=3.11"
# ///
"""Record what an existing CI command cost, without running it a second time.

  formal_ci.py run NAME --kind KIND [--language L] [--scope S] [--cache cold|warm] [--tools a,b] [--dir D]
                   -- COMMAND...
  formal_ci.py report DIR... [--languages a,b] [--output FILE]

`run` executes COMMAND once, passes its output and exit code through, and writes D/NAME.json
(default .work/reports/ci): a run ID, commit, CI job and attempt, machine, tool versions, the directory
inside the repository, the argv and the wall interval. The record is written as `incomplete` before the
command starts, so a killed job stays visible. Output and environment values are not recorded; values of
secret-like variables are masked in the argv and the host name is stored as a digest. Template
deployment tests started by COMMAND add D/NAME.fixtures.jsonl.

KIND
  full-build    the product's whole build of one language (requires --language)
  release       the release verification command
  verification  any other verification command (--language when it checks one language)
--scope names the product part that a run covers; without it the run covers the whole product.

`report` reads the records below DIR, for example downloaded artifacts, and counts each run ID once.
  legs               per CI leg every recorded interval, each language's full build and verification,
                     and apart from these product costs the template's example projects
  links              a language's full build beside its verification commands
  cache_comparisons  one command with a cold cache against the same command with a warm one
Runs are joined only when commit, CI leg, machine, tool versions, language and scope are equal, and
for a comparison also kind, directory and argv, for a link also the cache state. A join is `missing`
(one side was not recorded), `ambiguous` (a side was recorded more than once), `unverified` (commit,
clean tree, tool versions or cache state unknown) or `not_passed`; only `paired` gets a difference.
What no record measured is `missing`, never zero.
"""

import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
from time import perf_counter_ns
from uuid import uuid4


SCHEMA = 'verification-ci/2'
KINDS = ('full-build', 'release', 'verification')
FIXTURES = 'FORMAL_CI_FIXTURES'
NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]*')
SECRET = re.compile(r'TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|KEY', re.I)
VERSION_ARGS = {'go': ['version'], 'java': ['-version']}
# Fixture steps and the report field that sums them. Neither one is a product build.
STEPS = {'fixture': 'fixture_commands', 'adapter-regression': 'adapter_regressions'}


def first_line(argv):
    """The first output line of a probe that says something, '' for none, None when it cannot run."""
    if not (path := shutil.which(argv[0])):
        return None
    try:
        proc = subprocess.run([path, *argv[1:]], capture_output=True, encoding='utf-8', errors='replace',
                              timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode:
        return None
    # `java -version` answers on stderr. `gradle --version` opens with a rule that every version shares.
    return next((line.rstrip() for line in (proc.stdout + proc.stderr).splitlines()
                 if any(map(str.isalnum, line))), '')


def masked(argv):
    secrets = sorted((value for name, value in os.environ.items() if SECRET.search(name) and len(value) >= 6),
                     key=len, reverse=True)
    for value in secrets:
        argv = [arg.replace(value, '***') for arg in argv]
    return argv


def now():
    return datetime.now(timezone.utc).isoformat()


def write(path, value):
    """Replace the file at once: a killed job leaves the previous record, not half of one."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + '.tmp')
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    os.replace(temp, path)


def run(args, command):
    folder = Path(args.dir).resolve()
    target = folder / f'{args.name}.json'
    fixtures = folder / f'{args.name}.fixtures.jsonl'
    fixtures.unlink(missing_ok=True)  # The tests append: an earlier run must not be counted again.
    dirty = first_line(['git', 'status', '--porcelain', '--untracked-files=no'])
    env = os.environ
    record = {
        'schema': SCHEMA, 'id': uuid4().hex, 'name': args.name, 'kind': args.kind, 'language': args.language,
        'scope': args.scope, 'cache': args.cache, 'cwd': first_line(['git', 'rev-parse', '--show-prefix']),
        'command': masked(command), 'status': 'incomplete', 'exit_code': None,
        'ci': {'commit': first_line(['git', 'rev-parse', 'HEAD']), 'dirty': None if dirty is None else bool(dirty),
               'job_id': env.get('FORMAL_CI_JOB_ID'), 'leg': env.get('FORMAL_CI_LEG'),
               'run_id': env.get('GITHUB_RUN_ID'), 'attempt': env.get('GITHUB_RUN_ATTEMPT'),
               'job': env.get('GITHUB_JOB')},
        'machine': {'os': platform.platform(), 'arch': platform.machine(), 'cpu_count': os.cpu_count(),
                    'python': platform.python_version(),
                    'host': sha256(platform.node().encode()).hexdigest()[:12]},
        'tools': {tool: first_line([tool, *VERSION_ARGS.get(tool, ['--version'])])
                  for tool in filter(None, args.tools.split(','))},
        'started_at': now(), 'finished_at': None, 'duration_ms': None,
    }
    write(target, record)
    status, code = 'not_run', 2
    started = perf_counter_ns()
    if path := shutil.which(command[0]):
        try:
            code = subprocess.run([path, *command[1:]], env={**env, FIXTURES: str(fixtures)}).returncode
            status = 'passed' if code == 0 else 'failed'
        except OSError as error:
            print(f'formal_ci: {error}', file=sys.stderr)
    else:
        print(f'formal_ci: 실행 파일이 없습니다: {command[0]}', file=sys.stderr)
    elapsed = (perf_counter_ns() - started) / 1e6
    record.update(status=status, exit_code=code, finished_at=now(), duration_ms=round(elapsed, 3))
    write(target, record)
    return code if code >= 0 else 128 - code  # A signal-terminated command is still a failure.


def records(roots):
    """Every run below the folders once, with the fixture rows that belong to it.

    Copies of one run that differ are conflicting evidence: none of them is counted.
    """
    unreadable, found, conflicts = [], {}, {}
    for root in map(Path, roots):
        if not root.is_dir():
            raise ValueError(f'보고서 폴더가 없습니다: {root}')
        for path in sorted(root.rglob('*.json')):
            try:
                record = json.loads(path.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                unreadable.append(path.as_posix())
                continue
            schema = record.get('schema') if isinstance(record, dict) else None
            if schema != SCHEMA:
                # A record of another format version is evidence that cannot be read, not a foreign file.
                if str(schema).startswith('verification-ci/') and not schema.endswith('+report'):
                    unreadable.append(path.as_posix())
                continue
            rows = []
            fixtures = path.with_name(f'{path.stem}.fixtures.jsonl')
            if fixtures.is_file():
                for line in fixtures.read_text(encoding='utf-8').splitlines():
                    try:
                        rows.append(json.loads(line))
                    except ValueError:  # The job was killed in the middle of a line.
                        unreadable.append(fixtures.as_posix())
            first = found.setdefault(record['id'], (record, rows, path))
            if first[:2] != (record, rows):
                conflicts.setdefault(record['id'], {first[2].as_posix()}).add(path.as_posix())
    return ([(record, rows) for key, (record, rows, _) in found.items() if key not in conflicts],
            list(dict.fromkeys(unreadable)),
            [{'id': key, 'files': sorted(files)} for key, files in conflicts.items()])


def refs(runs):
    return [{'job_id': run['ci']['job_id'],
             **{name: run[name] for name in ('id', 'name', 'scope', 'cache', 'status', 'duration_ms')}}
            for run in runs] or 'missing'


def verdict(first, second, repeated, joined):
    """Whether two sides of one group can be set side by side; `joined` when they can."""
    if not first or not second:
        return 'missing'
    if repeated:
        return 'ambiguous'
    run = first[0]  # The group shares commit, tree state, tools and cache state.
    if (not run['ci']['commit'] or run['ci']['dirty'] is not False or not run['tools']
            or not all(run['tools'].values()) or run['cache'] == 'unknown'):
        return 'unverified'
    return joined if all(run['status'] == 'passed' for run in (*first, *second)) else 'not_passed'


def joins(found):
    """Language links and cold/warm comparisons. A group that cannot be joined gets no derived number."""
    links, pairs = {}, {}
    for record, _ in found:
        ci = record['ci']
        same = [ci['commit'], ci['dirty'], ci['leg'], record['machine'], record['tools'], record['language'],
                record['scope']]
        if record['language']:
            key = json.dumps([*same, record['cache']], sort_keys=True)
            links.setdefault(key, {'full-build': [], 'verification': []})[record['kind']].append(record)
        if record['cache'] != 'unknown':
            key = json.dumps([*same, record['kind'], record['cwd'], record['command']], sort_keys=True)
            pairs.setdefault(key, {'cold': [], 'warm': []})[record['cache']].append(record)

    def subject(run, *names):
        return {'commit': run['ci']['commit'], 'leg': run['ci']['leg'],
                **{name: run[name] for name in ('language', 'scope', *names)}}

    linked, compared = [], []
    for group in links.values():
        builds, checks = group['full-build'], group['verification']
        commands = {(run['cwd'], *run['command']) for run in checks}
        status = verdict(builds, checks, len(builds) > 1 or len(commands) < len(checks), 'linked')
        linked.append({'status': status, **subject((builds or checks)[0], 'cache'),
                       'full_build': refs(builds), 'verification': refs(checks)})
    for group in pairs.values():
        cold, warm = group['cold'], group['warm']
        status = verdict(cold, warm, len(cold) > 1 or len(warm) > 1, 'paired')
        compared.append({
            'status': status, **subject((cold or warm)[0], 'kind', 'cwd', 'command'),
            'cold': refs(cold), 'warm': refs(warm),
            'cold_minus_warm_ms': round(cold[0]['duration_ms'] - warm[0]['duration_ms'], 3)
                                  if status == 'paired' else 'missing'})
    return linked, compared


def report(roots, languages):
    found, unreadable, conflicts = records(roots)
    languages = set(filter(None, languages.split(',')))
    for record, rows in found:
        languages.update(filter(None, (record['language'], *(row['language'] for row in rows))))
    legs = {}
    for record, rows in found:
        ci, machine = record['ci'], record['machine']
        key = (ci['commit'], ci['job_id'], ci['leg'], machine['os'], machine['python'])
        leg = legs.setdefault(key, {
            'commit': ci['commit'], 'job_id': ci['job_id'], 'leg': ci['leg'], 'os': machine['os'],
            'python': machine['python'], 'runs': [],
            'languages': {name: {'full_build': 'missing', 'verification': 'missing'}
                          for name in sorted(languages)},
            'example_projects': {name: dict.fromkeys(STEPS.values(), 'missing') for name in sorted(languages)}})
        leg['runs'].append({name: record[name] for name in (
            'id', 'name', 'kind', 'language', 'scope', 'cwd', 'cache', 'status', 'duration_ms', 'command', 'tools')})
        if record['language']:
            product, field = leg['languages'][record['language']], record['kind'].replace('-', '_')
            if product[field] == 'missing':
                product[field] = []
            product[field] += refs([record])
        for row in rows:
            if not row['language']:
                continue
            for step in row['steps']:
                field = STEPS[step['step']]
                totals = leg['example_projects'][row['language']]
                if totals[field] == 'missing':
                    totals[field] = {'count': 0, 'duration_ms': 0, 'complete': True}
                totals[field]['count'] += 1
                totals[field]['duration_ms'] = round(totals[field]['duration_ms'] + step['duration_ms'], 3)
                # A run that did not pass may have stopped before all of its tests.
                totals[field]['complete'] &= record['status'] == 'passed'
    links, comparisons = joins(found)
    return {'schema': f'{SCHEMA}+report', 'legs': list(legs.values()), 'links': links,
            'cache_comparisons': comparisons, 'unreadable': unreadable, 'conflicts': conflicts}


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    split = argv.index('--') if '--' in argv else len(argv)
    argv, command = argv[:split], argv[split + 1:]
    parser = argparse.ArgumentParser(description='CI 명령의 실행 구간과 환경을 기록하고 모읍니다.')
    modes = parser.add_subparsers(dest='mode', required=True)
    measure = modes.add_parser('run')
    measure.add_argument('name')
    measure.add_argument('--kind', choices=KINDS, required=True)
    measure.add_argument('--language')
    measure.add_argument('--scope', help='실행이 다루는 제품 부분. 생략하면 제품 전체')
    measure.add_argument('--cache', choices=('cold', 'warm', 'unknown'), default='unknown')
    measure.add_argument('--tools', default='', help='버전을 기록할 도구. 쉼표로 구분')
    measure.add_argument('--dir', default='.work/reports/ci')
    collect = modes.add_parser('report')
    collect.add_argument('dirs', nargs='+')
    collect.add_argument('--languages', default='', help='기록이 없어도 missing으로 표시할 언어')
    collect.add_argument('--output')
    args = parser.parse_args(argv)
    if args.mode == 'run':
        if not NAME.fullmatch(args.name):
            parser.error('NAME은 영문·숫자로 시작하고 . _ - 만 더 쓸 수 있습니다')
        if args.kind == 'full-build' and not args.language:
            parser.error('--kind full-build에는 --language가 필요합니다')
        if args.kind == 'release' and args.language:
            parser.error('--kind release에는 --language를 쓰지 않습니다')
        if not command:
            parser.error('-- 뒤에 실행할 명령이 필요합니다')
        return run(args, command)
    try:
        result = report(args.dirs, args.languages)
    except (OSError, ValueError, KeyError) as error:
        print(f'formal_ci: {error}', file=sys.stderr)
        return 2
    if args.output:
        write(Path(args.output), result)
    else:
        sys.stdout.reconfigure(encoding='utf-8')
        print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    sys.exit(main())
