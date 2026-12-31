"""Run one TLA+ model with TLC and record the verdict, distinct states and counterexample.

usage: tlc_check.py SPEC.tla CONFIG.cfg [--reach 'NAME=variable = value']... [--temporal NAME] [--isolated]

TLA2TOOLS is the pinned tla2tools.jar, by default ~/.cache/tlaplus/v1.7.4/tla2tools.jar.
JAVA overrides `java`. Each --reach counts the distinct states that contain that line of
TLC's state dump, for `required_states`; names must be unique. Without --reach no state
is dumped. FORMAL_COLLECT_PREDICATES=1 enables TLC invariant coverage for required_predicates.
--temporal NAME makes this a progress check of one temporal property. TLC does not name the
properties it checked, so NAME must be the configuration's only PROPERTY and TLC must report
temporal checking of the complete state space; otherwise the check is not_run.

By default the JVM's file access is unknown, so the result is never reused. --isolated allows
reuse of a closed, deterministic model. TLC runs a copy of CONFIG and the .tla files beside
SPEC in a scratch directory, with a copy of the pinned jar, no inherited Java options and
the JDK that scripts/formal.py fingerprinted. It needs that runner, and every parsed module
must be declared in the manifest's inputs. A missing precondition, a module outside SPEC's
directory and pinned Naturals, Integers, Sequences, FiniteSets, Bags and TLC, a local module
with a standard module's name, or RandomElement, JavaTime, TLCGet or TLCSet make a passing
check not_run.
Exit: 0 passed, 1 counterexample, 2 not_run.
"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile


JAR_URL = 'https://github.com/tlaplus/tlaplus/releases/download/v1.7.4/tla2tools.jar'
JAR_SHA256 = '936a262061c914694dfd669a543be24573c45d5aa0ff20a8b96b23d01e050e88'
MESSAGE = re.compile(r'@!@!@STARTMSG (\d+):(\d+) @!@!@\r?\n(.*?)@!@!@ENDMSG \1 @!@!@', re.S)
STATE = re.compile(r'State \d+:')
# Exit codes for a deadlock, a safety violation and a liveness violation. Others are tool errors.
VIOLATIONS = (11, 12, 13)
# Violation headline and the states of its behavior.
TRACE = {2107, 2110, 2114, 2116, 2121, 2122, 2217, 2218}
# Temporal formula has branches to check, checking them started and finished. A PROPERTY that
# is missing or only states safety produces none of these.
TEMPORAL = {2212, 2192, 2267}
# The pinned jar's modules and Java overrides. TLC loads an override by module name, even for a local module.
RESERVED = frozenset(name.casefold() for name in (
    'AnySet Bags BuiltInModuleHelper FiniteSets Integers Naturals Randomization RealTime Reals Sequences '
    'Strings TLC Toolbox TransitiveClosure'.split()))
CLOSED = frozenset('Bags FiniteSets Integers Naturals Sequences TLC'.split())
# Operators of module TLC whose value depends on chance, time or the run.
UNSTABLE = re.compile(r'\b(RandomElement|JavaTime|TLCGet|TLCSet)\b')
CFG_KEYWORDS = frozenset(
    'SPECIFICATION INIT NEXT CONSTANT CONSTANTS CONSTRAINT CONSTRAINTS ACTION_CONSTRAINT ACTION_CONSTRAINTS '
    'INVARIANT INVARIANTS PROPERTY PROPERTIES SYMMETRY VIEW CHECK_DEADLOCK POSTCONDITION ALIAS TYPE '
    'TYPE_CONSTRAINT'.split())


def parse_reach(values):
    reach = {}
    for value in values:
        name, separator, line = value.partition('=')
        if not separator or not name or name != name.strip() or not line.strip() or line != line.strip():
            raise ValueError(f'--reach는 NAME=variable = value 형식이어야 합니다: {value!r}')
        if name in reach:
            raise ValueError(f'--reach 이름 중복: {name}')
        reach[name] = line
    return reach


def dumped_states(dump):
    """Stream the dump: the variable lines of one state at a time."""
    lines = []
    with dump.open(encoding='utf-8') as stream:
        for line in stream:
            if STATE.match(line):
                if lines:
                    yield lines
                lines = []
            elif value := line.strip().removeprefix('/\\ '):
                lines.append(value)
    if lines:
        yield lines


def count_states(dump, reach, repeated):
    """The number of states and, per name, the states that contain its line.

    TLC dumps states again while it checks temporal properties; with `repeated`, each
    distinct state counts once.
    """
    states = 0
    hits = dict.fromkeys(reach, 0)
    seen = set()
    for lines in dumped_states(dump):
        if repeated:
            digest = hashlib.blake2b('\n'.join(lines).encode(), digest_size=16).digest()
            if digest in seen:
                continue
            seen.add(digest)
        states += 1
        for name, expected in reach.items():
            hits[name] += expected in lines
    return states, hits


def checked_predicates(messages):
    """Use the final TLC coverage report, not names in the configuration or model source."""
    checked = None
    predicate = None
    for code, _, body in messages:
        if code == 2201:  # TLC_COVERAGE_START; discard any intermediate report.
            checked = set()
            predicate = None
            complete = False
        elif checked is None or complete:
            continue
        elif code == 2774:  # TLC_COVERAGE_PROPERTY
            match = re.fullmatch(r'<(\S+) line .+>', body)
            predicate = match[1] if match else None
        elif code in (2772, 2773):  # NEXT or INIT
            predicate = None
        elif predicate and code in (2221, 2775):  # Expression evaluations, optionally followed by cost.
            count = re.search(r': (\d+)(?::\d+)?$', body)
            if count and int(count[1]) > 0:
                checked.add(predicate)
                predicate = None
        elif code in (2202, 2777):
            complete = True
            predicate = None
    return sorted(checked) if checked and complete else []


def declared_properties(config):
    """The names after PROPERTY or PROPERTIES in a TLC configuration, outside comments."""
    text = re.sub(r'\\\*[^\n]*|\(\*.*?\*\)', ' ', config.read_text(encoding='utf-8'), flags=re.S)
    names, collecting = [], False
    for token in text.split():
        if token in CFG_KEYWORDS:
            collecting = token in ('PROPERTY', 'PROPERTIES')
        elif collecting:
            names.append(token)
    return names


def closed_model(spec, config):
    """The sibling modules of an isolated model: with the config, every project file TLC may read."""
    root = Path.cwd().resolve()
    modules = sorted(path for path in spec.parent.glob('*.tla') if path.is_file())
    for path in (Path(__file__).absolute(), spec, config, *modules):
        real = path.resolve()
        if path != real or not real.is_file() or not real.is_relative_to(root) or real.is_relative_to(root / '.work'):
            raise ValueError(f'--isolated: 프로젝트 안의 일반 파일만 지원합니다: {path}')
    if shadowed := [path.name for path in modules if path.stem.casefold() in RESERVED]:
        raise ValueError(f'--isolated: TLC 표준 모듈 이름을 쓰는 지역 모듈은 지원하지 않습니다: {shadowed}')
    return modules


def parsed_closure(parsed, model, jvm, config):
    """The names of the parsed local modules, and why the model is not closed and deterministic."""
    local, problem = [], None
    for path in map(Path.resolve, map(Path, parsed)):
        if path.parent == model:
            local.append(path.name)
        elif path.parent != jvm or path.stem not in CLOSED:
            problem = f'--isolated: 지원하지 않는 모듈: {path.name}'
    for name in (config.name, *local):
        if match := UNSTABLE.search((model / name).read_text(encoding='utf-8')):
            problem = f'--isolated: {name}의 {match[1]}은 실행마다 값이 달라질 수 있습니다'
    return local, problem


def check_model(spec, config, reach, temporal=None, isolated=False):
    """The verdict, its measurements, the sources read and whether those are every input."""
    jar = Path(os.environ.get('TLA2TOOLS') or Path.home() / '.cache/tlaplus/v1.7.4/tla2tools.jar')
    pinned = f'{JAR_URL} (SHA-256 {JAR_SHA256})'
    if not jar.is_file():
        raise ValueError(f'tla2tools.jar 누락: {jar}. {pinned} 파일을 받아 TLA2TOOLS에 지정하세요')
    with jar.open('rb') as stream:
        if hashlib.file_digest(stream, 'sha256').hexdigest() != JAR_SHA256:
            raise ValueError(f'tla2tools.jar 지문 불일치: {jar}. 고정판은 {pinned}입니다')
    if isolated:
        java = os.environ.get('FORMAL_TLC_JAVA')
        if not java:
            raise ValueError(os.environ.get('FORMAL_TLC_ERROR')
                             or '--isolated: 실행 입력의 지문을 기록하는 scripts/formal.py로 실행하세요')
        modules = closed_model(spec, config)
    else:
        java = shutil.which(os.environ.get('JAVA') or 'java')
        if not java:
            raise ValueError('java 실행 파일 누락: PATH 또는 JAVA를 확인하세요')
    with tempfile.TemporaryDirectory(prefix='tlc-') as directory:
        folder = Path(directory).resolve()
        dump = ['-dump', str(folder / 'states')] if reach else []
        coverage = ['-coverage', '0'] if os.environ.get('FORMAL_COLLECT_PREDICATES') == '1' else []
        if isolated:
            model, jvm = folder / 'model', folder / 'jvm'
            model.mkdir()
            jvm.mkdir()
            for path in (config, *modules):
                shutil.copyfile(path, model / path.name)
            # Run a copy: beside the jar, its manifest's Class-Path would load CommunityModules.jar.
            shutil.copyfile(jar, folder / 'tla2tools.jar')
            options = ['-XX:-UsePerfData', f'-Djava.io.tmpdir={jvm}', f'-Duser.home={jvm}',
                       '-Duser.language=en', '-Duser.country=US', '-Duser.timezone=UTC']
            classpath, cwd, cfg, fixed = '../tla2tools.jar', model, config.name, ['-fp', '0']
            # Without JAVA_TOOL_OPTIONS, _JAVA_OPTIONS, JDK_JAVA_OPTIONS, CLASSPATH and the rest.
            env = {key: os.environ[key] for key in ('SystemRoot', 'LANG', 'LC_ALL', 'LC_CTYPE') if key in os.environ}
            env.update(TEMP=str(jvm), TMP=str(jvm))
        else:
            options, classpath, cwd, cfg, fixed, env = [], str(jar.resolve()), spec.parent, str(config), [], None
        # TLC resolves a module only from its own directory; all of its output goes to the scratch folder.
        proc = subprocess.run(
            [java, '-Dfile.encoding=UTF-8', '-Dstdout.encoding=UTF-8', '-XX:+UseParallelGC', *options,
             '-cp', classpath, 'tlc2.TLC', '-tool', '-workers', '1', *fixed, '-metadir', str(folder / 'meta'),
             *dump, *coverage, '-config', cfg, spec.stem],
            cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        output = proc.stdout.decode('utf-8', 'replace').replace('\r\n', '\n')
        print(output, flush=True)
        messages = [(int(code), int(level), body.strip()) for code, level, body in MESSAGE.findall(output)]
        bodies = {code: body for code, _, body in messages}
        dumped = folder / 'states.dump'
        # 2212 announces temporal checking.
        counts = count_states(dumped, reach, 2212 in bodies) if reach and dumped.is_file() else None
        # SANY names every module it loaded, including local EXTENDS and INSTANCE targets.
        parsed = re.findall(r'^Parsing file (.+)$', output, re.M)
        unsupported = None
        if isolated:
            local, unsupported = parsed_closure(parsed, model, jvm, config)
            closed = not unsupported and spec.name in local
            sources = [spec, config, *(spec.parent / name for name in local)]
        else:
            closed = False
            sources = [spec, config, *map(Path, parsed)]
    if unsupported:
        print(f'tlc_check: 재사용 불가: {unsupported}', flush=True)
    stats = re.search(r'([\d,]+) states generated, ([\d,]+) distinct states found, ([\d,]+) states left',
                      bodies.get(2199, ''))
    workload = None
    if stats:
        distinct, left = (int(stats[n].replace(',', '')) for n in (2, 3))
        workload = {'states': distinct, 'bounds': ' '.join(config.read_text(encoding='utf-8').split())}
        if depth := re.search(r'search is (\d+)', bodies.get(2194, '')):
            workload['depth'] = int(depth[1])
        if counts:
            total, hits = counts
            if proc.returncode == 0 and total != distinct:
                raise ValueError(f'상태 덤프 {total}건과 TLC 통계 {distinct}건이 다릅니다')
            workload['state_hits'] = hits
    trace = '\n'.join(body for code, _, body in messages if code in TRACE)
    if proc.returncode in VIOLATIONS and trace:
        return dict(status='failed', replay=trace), workload, sources, closed
    if unsupported:
        return dict(status='not_run', reason=unsupported), workload, sources, closed
    if proc.returncode == 0 and 2193 in bodies and stats and not left:
        checked = checked_predicates(messages) if coverage else []
        if temporal:
            if (declared := declared_properties(config)) != [temporal]:
                reason = f'시간 속성 {temporal}: {config.name}의 PROPERTY는 이 이름 하나여야 합니다 (현재 {declared})'
                return dict(status='not_run', reason=reason), workload, sources, closed
            if not TEMPORAL <= bodies.keys():
                reason = f'시간 속성 {temporal}: TLC의 시간 속성 검사 근거가 없습니다. 안전 속성은 INVARIANT로 검사하세요'
                return dict(status='not_run', reason=reason), workload, sources, closed
            checked = sorted({*checked, temporal})
        if coverage:
            workload['checked_predicates'] = checked
        return dict(status='passed'), workload, sources, closed
    errors = ' '.join(body for _, level, body in messages if level == 1)
    reason = f'TLC 판정 없음 (종료 코드 {proc.returncode}): {" ".join(errors.split())[:300]}'.rstrip(' :')
    return dict(status='not_run', reason=reason), workload, sources, closed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('spec', type=Path)
    parser.add_argument('config', type=Path)
    parser.add_argument('--reach', action='append', default=[], metavar='NAME=LINE')
    parser.add_argument('--temporal', metavar='NAME')
    parser.add_argument('--isolated', action='store_true')
    args = parser.parse_args()
    target, check = Path(os.environ['FORMAL_RESULT']), os.environ['FORMAL_CHECK_ID']
    workload, sources, closed = None, [], False
    try:
        reach = parse_reach(args.reach)
        # An isolated model rejects links, so keep them visible.
        locate = Path.absolute if args.isolated else Path.resolve
        result, workload, sources, closed = check_model(
            locate(args.spec), locate(args.config), reach, args.temporal, args.isolated)
    except (OSError, ValueError) as error:
        result = dict(status='not_run', reason=str(error))
    if 'reason' in result:
        print(f'tlc_check: {result["reason"]}', flush=True)
    if workload and 'FORMAL_WORKLOAD' in os.environ:
        Path(os.environ['FORMAL_WORKLOAD']).write_text(json.dumps(workload), encoding='utf-8')
    if 'FORMAL_READS' in os.environ:
        root = Path.cwd().resolve()
        files = {path.relative_to(root).as_posix() for path in map(Path.resolve, [Path(__file__), *sources])
                 if path.is_file() and path.is_relative_to(root) and not path.is_relative_to(root / '.work')}
        # The JVM's file access is not audited: only a closed model's verdict has known inputs.
        complete = closed and result['status'] != 'not_run'
        Path(os.environ['FORMAL_READS']).write_text(
            json.dumps({'files': sorted(files), 'complete': complete}), encoding='utf-8')
    ran = int(result['status'] != 'not_run')
    target.write_text(json.dumps(dict(check=check, collected=1, executed=ran, skipped=0, **result),
                                 ensure_ascii=False), encoding='utf-8')
    return {'passed': 0, 'failed': 1, 'not_run': 2}[result['status']]


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    sys.exit(main())
