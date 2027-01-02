"""Decide which files one change may edit and which suites it must run.

    plan['permissions'] = {'tests': ['tests/'], 'product': ['src/cart.py'], 'approval': 'repair approved by ...',
                           'protected': ['tests/policy.py']}
    plan['impact'] = {'tests/': ['unit', 'integration'], 'src/cart.py': ['unit', 'integration', 'web']}
    change['suites'] = ['unit', 'integration']

A path that ends in `/` is a folder; any other path is one file. Without `permissions` a run may only observe.
Product files need an approval and are editable only in a repair. Protected paths override both lists. Without a
complete `impact` for every changed file, a change runs every suite. Each `impact` value lists all suites that can
observe the path, including the ones that reach it through a caller.
"""

import re
import unicodedata

from comparison import ids, text


# CI, adopted decisions and agent instructions stay closed even inside an allowed folder, at any depth.
CLOSED = ('.git', '.work', '.gitignore', 'deploy', 'formal-coverage.json', 'formal-kit.lock.json',
          '.github', '.gitlab', '.gitea', '.forgejo', '.circleci', '.buildkite', '.woodpecker',
          '.gitlab-ci.yml', '.travis.yml', '.drone.yml', 'azure-pipelines.yml', 'bitbucket-pipelines.yml',
          'jenkinsfile', 'codeowners', 'agents.md', 'claude.md', 'gemini.md', 'skill.md',
          'docs/requirements', 'docs/specs', 'docs/contracts', 'docs/decisions', 'docs/design', 'docs/conventions')
# `?` and `*` are globs, `:` opens a drive or a stream, and `NAME~1` is the short name of another Windows file.
ALIAS = re.compile(r'[\\:*?"<>|\x00-\x1f]|~\d+(\.|$)')


def command_files(commands, files):
    """Files named by an argument, an option value or the path part of a test ID."""
    return {name for command in commands for arg in command for part in (arg, arg.partition('=')[2])
            if (name := part.partition('::')[0].replace('\\', '/').removeprefix('./')) in files}


def fold(path):
    """Spellings that a case-insensitive or normalizing file system opens as the same file."""
    return unicodedata.normalize('NFC', path).casefold()


def paths(values, *, folders=False):
    for value in ids(values):
        parts = (value.removesuffix('/') if folders else value).split('/')
        # Windows ignores a final dot or space, so `policy.py.` is `policy.py`.
        if any(not part or part[-1] in '. ' or ALIAS.search(part) for part in parts):
            raise ValueError(f'와일드카드·별칭 없는 프로젝트 상대 경로가 필요합니다: {value!r}')
    if len({fold(value) for value in values}) != len(values):
        raise ValueError('대소문자만 다른 경로가 중복됩니다.')
    return values


def covers(entry, path):
    return path == entry or entry.endswith('/') and path.startswith(entry)


def closed(permissions, path):
    """A protected folder without its final `/` still protects everything inside it."""
    path = '/' + fold(path).removesuffix('/') + '/'
    return (any(f'/{name}/' in path for name in CLOSED)
            or any(path.startswith('/' + fold(entry).removesuffix('/') + '/')
                   for entry in permissions.get('protected', ())))


def validate_permissions(permissions):
    if not isinstance(permissions, dict) or permissions.keys() - {'tests', 'product', 'approval', 'protected'}:
        raise ValueError('permissions: tests·product·approval·protected만 지정합니다. 관찰만 하려면 생략하세요.')
    tests, product, protected = (paths(permissions.get(name, []), folders=True)
                                 for name in ('tests', 'product', 'protected'))
    if not tests and not product:
        raise ValueError('permissions: 수정할 경로가 필요합니다. 관찰만 하려면 생략하세요.')
    if bool(product) != ('approval' in permissions):
        raise ValueError('permissions: product와 사람의 승인 근거 approval을 함께 지정하세요.')
    if product:
        text(permissions['approval'])
    for entry in protected:
        # Read literally, a pattern would protect nothing.
        if set(entry) & set('[]{}'):
            raise ValueError(f'permissions.protected: 패턴 대신 상위 폴더를 지정하세요: {entry}')
    for entry in (*tests, *product):
        if closed(permissions, entry):
            raise ValueError(f'permissions: 보호 경로는 수정 대상으로 지정할 수 없습니다: {entry}')
    for test in map(fold, tests):
        for source in map(fold, product):
            if covers(test, source) or covers(source, test):
                raise ValueError(f'permissions: 시험과 제품 경로가 겹칩니다: {test}, {source}')


def validate_scope(plan):
    """Check the optional `permissions` and `impact` of a plan whose suites are already valid."""
    if 'permissions' in plan:
        validate_permissions(plan['permissions'])
    if 'impact' in plan:
        impact = plan['impact']
        if not isinstance(impact, dict) or not impact:
            raise ValueError('impact: 경로별 검증 묶음이 필요합니다. 전체 묶음을 실행하려면 생략하세요.')
        paths(list(impact), folders=True)
        for entry, suites in impact.items():
            if not ids(suites) or set(suites) - plan['suites'].keys():
                raise ValueError(f'impact: 계획에 있는 묶음을 하나 이상 지정하세요: {entry}')


def authorize(plan, change):
    if 'permissions' not in plan:
        raise ValueError('관찰 전용 계획입니다. 수정할 경로를 permissions에 먼저 지정하세요.')
    permissions = plan['permissions']
    if not paths(change['files']):
        raise ValueError('변경할 프로젝트 내 파일 목록을 먼저 고정하세요.')
    for file in change['files']:
        if closed(permissions, file):
            raise ValueError(f'보호 경로는 수정할 수 없습니다: {file}')
        if any(covers(entry, file) for entry in permissions.get('tests', ())):
            continue
        if not any(covers(entry, file) for entry in permissions.get('product', ())):
            raise ValueError(f'수정 권한이 없는 경로입니다: {file}')
        if change['goal'] != 'repair':
            raise ValueError(f'제품 파일은 결함 수정(repair)에서만 변경합니다: {file}')


def select_suites(plan, change):
    """Return the suites to measure in plan order. Raise if the change is not allowed or its subset is too small."""
    authorize(plan, change)
    suites = list(plan['suites'])
    if 'suites' not in change:
        return suites
    chosen = set(ids(change['suites']))
    if not chosen or chosen - set(suites):
        raise ValueError('suites: 계획에 있는 묶음을 하나 이상 지정하세요.')
    if len(chosen) == len(suites):
        return suites

    def require(names, where):
        if missing := set(names) - chosen:
            raise ValueError(f'{where}: 함께 실행할 묶음 누락: {", ".join(sorted(missing))}')

    impact = plan.get('impact', {})
    for file in change['files']:
        matched = [names for entry, names in impact.items() if covers(entry, file)]
        if not matched:
            raise ValueError(f'{file}: 영향 범위를 선언하지 않은 경로는 전체 묶음을 실행해야 합니다.')
        # A narrower entry adds to its folder; it never hides the callers declared for the folder.
        require(set().union(*matched), file)

    reductions, added = change.get('reductions', {}), change.get('add', {})
    touched = {*reductions, *(item['to'] for item in reductions.values())}.union(*added.values())
    for test, replay in change.get('replays', {}).items():
        touched.update({test, replay.get('regression', test)})
    require((test.partition('::')[0] for test in touched), '변경하거나 재현할 검사')
    for key, row in plan['coverage'].items():
        owners = {test.partition('::')[0] for test in (*row['tests'], *added.get(key, ()))}
        if owners & chosen:
            require(owners, f'관찰 조건 {key}')
    return [name for name in suites if name in chosen]
