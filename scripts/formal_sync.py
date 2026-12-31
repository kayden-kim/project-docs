"""List what to re-review since each verification skill's sync_commit. Reads only; judges nothing.

.agents/skills/verify-*/coverage.json:
  {"sync_commit": "<commit id>",
   "covers": [{"path": "src/a.py", "symbols": ["Order.cancel"], "checks": ["RefundOnce"]}]}
Other keys are ignored. Exit: 0 nothing changed, 1 review candidates, 2 could not determine.
"""

import argparse
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys

SKILLS = '.agents/skills'
CODES = {'clean': 0, 'review': 1, 'error': 2}
CHANGES = {'modified': '수정', 'added': '추가', 'deleted': '삭제', 'renamed': '이동'}
LAYERS = {'committed': '커밋', 'staged': '스테이징', 'unstaged': '미스테이징', 'untracked': '미추적'}
NOTE = '검토 후보만 추립니다. 모델과 코드의 의미 일치는 판정하지 않으며 sync_commit을 바꾸지 않습니다.'


def git(root, *args, data=None, ok=(0,)):
    # Plumbing only: none of these commands refreshes the index or writes objects.
    proc = subprocess.run(['git', *args], cwd=root, input=data, capture_output=True)
    if proc.returncode not in ok:
        raise ValueError(f'git {args[0]} 실패: {proc.stderr.decode("utf-8", "replace").strip()}')
    return proc


def fields(root, *args):
    return [os.fsdecode(value) for value in git(root, *args).stdout.split(b'\0') if value]


class Repository:
    """One snapshot of HEAD, the index and the working tree as {path: (mode, object id)}."""

    def __init__(self, root):
        self.root = root
        head = git(root, 'rev-parse', '--verify', '--quiet', 'HEAD^{commit}', ok=(0, 1, 128))
        if head.returncode:
            raise ValueError('커밋이 없는 저장소입니다')
        self.head = head.stdout.decode().strip()
        self.trees = {}
        self.histories = {}
        self.commits = {}
        self.index, self.conflicts = {}, set()
        for record in fields(root, 'ls-files', '-s', '-z'):
            meta, path = record.split('\t', 1)
            mode, oid, stage = meta.split()
            self.index[path] = (mode, oid)
            if stage != '0':
                self.conflicts.add(path)
        self.work = dict(self.index)
        dirty = fields(root, 'diff-files', '--name-only', '-z')
        untracked = [p for p in fields(root, 'ls-files', '-o', '--exclude-standard', '-z') if not p.endswith('/')]
        regular = []
        for path in {*dirty, *untracked}:
            target = root / path
            mode = self.index.get(path, ('100644', ''))[0]
            if target.is_symlink():
                link = os.fsencode(os.readlink(target))
                oid = git(root, 'hash-object', '--stdin', data=link).stdout.decode().strip()
                self.work[path] = ('120000', oid)
            elif target.is_file():
                regular.append((path, mode))
            elif not target.is_dir():  # A directory here is a submodule; keep its index entry.
                self.work.pop(path, None)
        while regular:
            size, count = 0, 0
            while count < len(regular) and size < 20000:  # Windows limits one command line.
                size += len(regular[count][0]) + 3
                count += 1
            chunk, regular = regular[:count], regular[count:]
            oids = git(root, 'hash-object', '--', *(path for path, _ in chunk)).stdout.decode().split()
            for (path, mode), oid in zip(chunk, oids, strict=True):
                self.work[path] = (mode, oid)

    def tree(self, commit):
        if commit not in self.trees:
            entries = {}
            for record in fields(self.root, 'ls-tree', '-r', '-z', '--full-tree', commit):
                meta, path = record.split('\t', 1)
                mode, _, oid = meta.split()
                entries[path] = (mode, oid)
            self.trees[commit] = entries
        return self.trees[commit]

    def resolve(self, value):
        """Return (commit id, whether HEAD descends from it); skills often share one."""
        if not isinstance(value, str) or not re.fullmatch(r'[0-9a-fA-F]{7,64}', value):
            raise ValueError(f'sync_commit은 7자 이상의 커밋 ID여야 합니다: {value!r}')
        if value not in self.commits:
            proc = git(self.root, 'rev-parse', '--verify', '--quiet', f'{value}^{{commit}}', ok=(0, 1, 128))
            commit = proc.stdout.decode().strip()
            # A branch or tag that looks like hex would silently move the baseline.
            if proc.returncode or not commit.startswith(value.lower()):
                raise ValueError(f'sync_commit을 찾을 수 없습니다: {value} (얕은 복제라면 이력을 가져오세요)')
            ancestor = not git(self.root, 'merge-base', '--is-ancestor', commit, self.head, ok=(0, 1)).returncode
            self.commits[value] = commit, ancestor
        return self.commits[value]

    def changes(self, commit):
        """Return {current path: change} plus {old path: new path} for renames since commit."""
        if commit in self.histories:
            return self.histories[commit]
        base, head, index, work = self.tree(commit), self.tree(self.head), self.index, self.work
        paths = {p for p in base.keys() | index.keys() | work.keys()
                 if p in self.conflicts or index.get(p) != base.get(p) or work.get(p) != base.get(p)}
        gone = {p for p in paths if p in base and p not in work}
        new = {p for p in paths if p in work and p not in base}

        renames = {}
        records = fields(self.root, 'diff-index', '--cached', '--name-status', '-z', '-M', '-l10000',
                         '--diff-filter=R', commit)
        for _, old, path in zip(records[::3], records[1::3], records[2::3], strict=True):
            if old in gone and path in new:
                renames[old] = path
        # An unstaged move is invisible to git; pair only unambiguous identical content.
        sources, targets = {}, {}
        for p in gone - renames.keys():
            sources.setdefault(base[p][1], []).append(p)
        for p in new - set(renames.values()):
            targets.setdefault(work[p][1], []).append(p)
        for oid, old in sources.items():
            path = targets.get(oid, [])
            if len(old) == 1 and len(path) == 1 and (self.root / path[0]).stat().st_size:
                renames[old[0]] = path[0]

        def layers(*names):
            found = set()
            for p in names:
                if head.get(p) != base.get(p):
                    found.add('committed')
                if index.get(p) != head.get(p):
                    found.add('staged')
                if work.get(p) != index.get(p):
                    found.add('unstaged' if p in index else 'untracked')
            return [name for name in LAYERS if name in found]

        changes = {}
        previous = {path: old for old, path in renames.items()}
        for p in paths - renames.keys():
            old = previous.get(p)
            status = 'renamed' if old else 'deleted' if p in gone else 'added' if p in new else 'modified'
            item = {'path': p, 'change': status, 'layers': layers(p, *([old] if old else []))}
            if old:
                item['old_path'] = old
            if p in self.conflicts:
                item['conflict'] = True
            changes[p] = item
        self.histories[commit] = changes, renames
        return self.histories[commit]

    def blob(self, oid):
        return git(self.root, 'cat-file', 'blob', oid).stdout


def decode(data):
    if b'\0' in data:
        return None
    try:
        return data.decode('utf-8-sig')
    except UnicodeDecodeError:
        return None


def mentions(name, text):
    def word(part):
        start = r'(?<![\w$])' if re.match(r'[\w$]', part[0]) else ''
        end = r'(?![\w$])' if re.match(r'[\w$]', part[-1]) else ''
        # The plain scan is far cheaper than a lookbehind pattern over a large file.
        return part in text and re.search(start + re.escape(part) + end, text)

    if word(name):
        return True
    # Qualified names (Class.method, mod::item, Type#member) rarely appear literally.
    parts = [part for part in re.split(r'::|\.|#', name) if part]
    return len(parts) > 1 and all(map(word, parts))


def symbol_states(repo, names, current, base_entry):
    """Text presence only: 'present' does not say the definition or behavior is unchanged."""
    old = new = ''
    if current is not None:
        target = repo.root / current
        if target.is_symlink():
            raise ValueError('심볼릭 링크의 기호는 확인할 수 없습니다. 실제 파일을 적으세요')
        new = decode(target.read_bytes())
    states = []
    if base_entry and (new is None or current is None or not all(mentions(n, new) for n in names)):
        old = decode(repo.blob(base_entry[1]))
    if new is None or old is None:
        raise ValueError('UTF-8 텍스트가 아니어서 기호를 확인할 수 없습니다')
    for name in names:
        state = ('present' if current is not None and mentions(name, new)
                 else 'removed' if base_entry and mentions(name, old) else 'not_found')
        states.append({'name': name, 'state': state})
    return states


def strings(value, label):
    if not isinstance(value, list) or not all(isinstance(item, str) and item.strip() for item in value):
        raise ValueError(f'{label}는 비어 있지 않은 문자열 배열이어야 합니다')
    return value


def review_entry(repo, entry, base, changes, renames):
    """Return a review candidate, or None when the mapping resolves and the file is unchanged."""
    if not isinstance(entry, dict) or not isinstance(entry.get('path'), str):
        raise ValueError('covers 항목에 path 문자열이 필요합니다')
    path = entry['path']
    pure = PurePosixPath(path)
    if not path or '\\' in path or pure.is_absolute() or '..' in pure.parts or str(pure) != path or ':' in pure.parts[0]:
        raise ValueError('저장소 루트 기준의 정규화한 / 경로가 필요합니다')
    symbols = strings(entry.get('symbols', []), 'symbols')
    checks = strings(entry.get('checks', []), 'checks')
    current = renames.get(path, path)
    if current not in repo.work:
        current = None
    if current is None and path not in base:
        if any(name.startswith(path + '/') for name in (*repo.work, *base)):
            raise ValueError('디렉터리 대응은 지원하지 않습니다. 파일을 적으세요')
        if '*' in path or '?' in path:
            raise ValueError('glob 대응은 지원하지 않습니다. 파일을 적으세요')
        if (repo.root / path).exists() and path not in repo.index:
            raise ValueError('Git이 무시하거나 이름의 대소문자가 다른 경로입니다')
    elif repo.work.get(current, base.get(path))[0] == '160000':
        raise ValueError('서브모듈 대응은 지원하지 않습니다')
    change = changes.get(current or path)
    old_path = change.get('old_path') if change else None
    base_entry = base.get(path) or (base.get(old_path) if old_path else None)
    states = symbol_states(repo, symbols, current, base_entry) if symbols else []
    stale = current != path or any(item['state'] != 'present' for item in states)
    if not change and not stale:
        return None
    item = {'path': path, 'change': change['change'] if change else None,
            'layers': change['layers'] if change else [], 'stale': stale, 'symbols': states, 'checks': checks}
    if current and current != path:
        item['new_path'] = current
    if old_path and old_path != path:
        item['old_path'] = old_path
    if change and change.get('conflict'):
        item['conflict'] = True
    return item


def review_skill(repo, name):
    result = {'skill': name, 'status': 'error', 'sync_commit': None, 'covers': 0,
              'mapped': [], 'unmapped': [], 'unsupported': [], 'warnings': [], 'errors': []}
    try:
        source = repo.root / SKILLS / name / 'coverage.json'
        if not source.is_file():
            raise ValueError(f'{SKILLS}/{name}/coverage.json이 없습니다')
        data = json.loads(source.read_text(encoding='utf-8-sig'))
        if not isinstance(data, dict):
            raise ValueError('coverage.json은 객체여야 합니다')
        commit, ancestor = repo.resolve(data.get('sync_commit'))
        result['sync_commit'] = commit
        if not ancestor:
            result['warnings'].append('sync_commit이 HEAD의 조상이 아닙니다. 두 트리의 차이를 보여 줍니다')
        base = repo.tree(commit)
        changes, renames = repo.changes(commit)
        covers = data.get('covers')
        if not isinstance(covers, list) or not covers:
            result['unsupported'].append({'path': None, 'reason': 'covers 배열이 없어 파일·기호를 대조할 수 없습니다'})
            covers = []
        result['covers'] = len(covers)
        covered = set()
        for number, entry in enumerate(covers):
            path = entry.get('path') if isinstance(entry, dict) else None
            try:
                item = review_entry(repo, entry, base, changes, renames)
            except (OSError, ValueError) as error:
                label = path if isinstance(path, str) else f'covers[{number}]'
                result['unsupported'].append({'path': label, 'reason': str(error)})
            else:
                if item:
                    result['mapped'].append(item)
            if isinstance(path, str):
                covered.update((path, renames.get(path, path)))
        result['mapped'].sort(key=lambda item: item['path'])
        result['unsupported'].sort(key=lambda item: (item['path'] or '', item['reason']))
        record = re.compile(re.escape(SKILLS) + r'/verify-[^/]+/coverage\.json')
        result['unmapped'] = [changes[p] for p in sorted(changes)
                              if p not in covered and not record.fullmatch(p)]
        result['status'] = ('error' if result['unsupported'] else
                            'review' if result['mapped'] or result['unmapped'] else 'clean')
    except (OSError, ValueError) as error:
        result['errors'].append(str(error))
    return result


def review(start, skill=None):
    report = {'version': 1, 'status': 'error', 'head': None, 'skills': [], 'errors': []}
    try:
        top = git(start, 'rev-parse', '--show-toplevel').stdout
        root = Path(os.fsdecode(top.rstrip(b'\r\n')))
        names = sorted(path.name for path in (root / SKILLS).glob('verify-*') if path.is_dir())
        if skill is not None:
            if skill not in names:
                raise ValueError(f'검증 스킬이 없습니다: {skill}')
            names = [skill]
        report['status'] = 'clean'
        if names:
            repo = Repository(root)
            report['head'] = repo.head
            report['skills'] = [review_skill(repo, name) for name in names]
            report['status'] = max((item['status'] for item in report['skills']), key=CODES.get)
    except (OSError, ValueError) as error:
        report['status'] = 'error'
        report['errors'].append(str(error))
    return report


def describe(item):
    path = item['path']
    if item.get('new_path'):
        path = f'{path} -> {item["new_path"]}'
    elif item.get('old_path'):
        path = f'{item["old_path"]} -> {path}'
    label = CHANGES.get(item['change'], '대응 낡음')
    layers = f' [{", ".join(LAYERS[name] for name in item["layers"])}]' if item['layers'] else ''
    return f'{label} {path}{layers}{" (충돌 미해결)" if item.get("conflict") else ""}'


def render(report, detail):
    lines = [f'오류: {error}' for error in report['errors']]
    if not report['skills'] and not lines:
        lines.append(f'대상 없음: {SKILLS}/verify-*가 없습니다')
    for skill in report['skills']:
        status = {'clean': '변경 없음', 'review': '검토 후보', 'error': '확인 불가'}[skill['status']]
        if skill['status'] == 'review' and not skill['mapped']:
            status = '검토 후보 (대응한 파일은 그대로, 매핑 밖만 변경)'
        sync = f' (sync {skill["sync_commit"][:10]}, 대응 {skill["covers"]}개)' if skill['sync_commit'] else ''
        lines.append(f'{skill["skill"]}: {status}{sync}')
        lines.extend(f'  오류: {error}' for error in skill['errors'])
        lines.extend(f'  주의: {warning}' for warning in skill['warnings'])
        lines.extend(f'  지원 불가 {item["path"] or "대응"}: {item["reason"]}' for item in skill['unsupported'])
        for item in skill['mapped']:
            lines.append('  ' + describe(item))
            for state, label in (('present', '검토 기호'), ('removed', '사라진 기호'),
                                 ('not_found', '찾지 못한 기호')):
                if names := [s['name'] for s in item['symbols'] if s['state'] == state]:
                    lines.append(f'    {label}: {", ".join(names)}')
            if item['checks']:
                lines.append(f'    관련 검사: {", ".join(item["checks"])}')
        if unmapped := skill['unmapped']:
            hint = '' if detail else f' (목록: --skill {skill["skill"]})'
            lines.append(f'  매핑 밖 변경 {len(unmapped)}개. 새 호출자·쓰기 경로·스펙인지 확인하세요{hint}')
            if detail:
                lines.extend('    ' + describe({**item, 'stale': False}) for item in unmapped)
    lines.append(NOTE)
    return '\n'.join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description='sync_commit 이후의 검토 후보를 읽기 전용으로 추립니다.',
                                     epilog='종료 코드: 0 변경 없음, 1 검토 후보, 2 확인 불가')
    parser.add_argument('--skill', help='verify-로 시작하는 검증 스킬 이름')
    parser.add_argument('--json', action='store_true', help='결정적인 JSON 출력')
    args = parser.parse_args(argv)
    # File names may not be valid in the console code page.
    sys.stdout.reconfigure(encoding='utf-8', errors='backslashreplace')
    report = review(Path.cwd(), args.skill)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        print(render(report, args.skill is not None))
    return CODES[report['status']]


if __name__ == '__main__':
    sys.exit(main())
