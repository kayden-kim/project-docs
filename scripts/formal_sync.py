"""List what to re-review since each verification skill's sync_commit. Reads only; judges nothing.

.agents/skills/verify-*/coverage.json:
  {"sync_commit": "<commit id>",
   "covers": [{"path": "src/a.py", "symbols": ["Order.cancel"], "checks": ["RefundOnce"]}]}
Other keys are ignored. Exit: 0 nothing changed, 1 review candidates, 2 could not determine.

Template-only, optional: --evaluate FILE measures a review of known past changes. Run it inside
the reviewed repository. It reads recorded files and Git trees, runs nothing else, and never
infers that a finding means the same as a known mismatch: only the adjudicator's verdicts say so.
report, review and evidence are relative to FILE's directory, which may be outside the repository;
code and model are repository paths.
  {"version": 1, "adjudicator": "<person who confirmed the answers>",
   "cases": [{"id": "lock-release", "skill": "verify-a", "before": "<commit>", "after": "<commit>",
     "report": "<stored --json output>", "review": "<review file>", "evidence": ["<file>"],
     "mismatches": [{"id": "m1", "code": ["src/a.py"], "model": ["models/a.py"]}],
     "verdicts": {"f1": "m1", "f2": null}}]}
Review file, written without seeing the answers:
  {"reviewer": "...", "findings": [{"id": "f1", "code": ["src/a.py"], "model": [], "claim": "..."}]}
Model paths exist in `before` (the model under review); code paths exist in `before` or `after`,
and each mismatch names at least one changed file. A control case has no mismatches. A null
verdict is a false positive; every finding needs one.
The report is made in a checkout of `after` with sync_commit set to `before`; other local changes
and unsupported mappings are rejected. The summary keeps what the tool listed (candidates) apart
from what the review understood (meaning). Exit: 0 no miss or false positive, 1 some, 2 invalid.
"""

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys

SKILLS = '.agents/skills'
CODES = {'clean': 0, 'review': 1, 'error': 2}
CHANGES = {'modified': '수정', 'added': '추가', 'deleted': '삭제', 'renamed': '이동'}
ROLES = {'caller': '호출자', 'observation': '최종 관찰 지점'}
LAYERS = {'committed': '커밋', 'staged': '스테이징', 'unstaged': '미스테이징', 'untracked': '미추적'}
NOTE = '검토 후보만 추립니다. 모델과 코드의 의미 일치는 판정하지 않으며 sync_commit을 바꾸지 않습니다.'
EVALUATION_NOTE = '의미 일치는 verdicts만 따릅니다. 블라인드 검토와 사람의 정답 확인은 선언이며 검사하지 않습니다.'
RECORDS = re.compile(re.escape(SKILLS) + r'/verify-[^/]+/coverage\.json')


def git(root, *args, data=None, ok=(0,)):
    # Plumbing only: none of these commands refreshes the index or writes objects.
    proc = subprocess.run(['git', *args], cwd=root, input=data, capture_output=True)
    if proc.returncode not in ok:
        raise ValueError(f'git {args[0]} 실패: {proc.stderr.decode("utf-8", "replace").strip()}')
    return proc


def fields(root, *args):
    return [os.fsdecode(value) for value in git(root, *args).stdout.split(b'\0') if value]


def toplevel(start):
    return Path(os.fsdecode(git(start, 'rev-parse', '--show-toplevel').stdout.rstrip(b'\r\n')))


def read_tree(root, commit):
    entries = {}
    for record in fields(root, 'ls-tree', '-r', '-z', '--full-tree', commit):
        meta, path = record.split('\t', 1)
        mode, _, oid = meta.split()
        entries[path] = (mode, oid)
    return entries


def commit_id(root, value, label):
    if not isinstance(value, str) or not re.fullmatch(r'[0-9a-fA-F]{7,64}', value):
        raise ValueError(f'{label}: 7자 이상의 커밋 ID가 필요합니다: {value!r}')
    proc = git(root, 'rev-parse', '--verify', '--quiet', f'{value}^{{commit}}', ok=(0, 1, 128))
    commit = proc.stdout.decode().strip()
    # A branch or tag that looks like hex would silently move the baseline.
    if proc.returncode or not commit.startswith(value.lower()):
        raise ValueError(f'{label}: 커밋을 찾을 수 없습니다: {value} (얕은 복제라면 이력을 가져오세요)')
    return commit


def repo_path(path):
    if not isinstance(path, str):
        raise ValueError(f'경로 문자열이 필요합니다: {path!r}')
    pure = PurePosixPath(path)
    if (not path.strip() or not pure.parts or '\\' in path or pure.is_absolute() or '..' in pure.parts
            or str(pure) != path or ':' in pure.parts[0]):
        raise ValueError(f'저장소 루트 기준의 정규화한 / 경로가 필요합니다: {path!r}')
    return path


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
            self.trees[commit] = read_tree(self.root, commit)
        return self.trees[commit]

    def resolve(self, value):
        """Return (commit id, whether HEAD descends from it); skills often share one."""
        if not isinstance(value, str) or value not in self.commits:
            commit = commit_id(self.root, value, 'sync_commit')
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


def cover(entry):
    if not isinstance(entry, dict) or not isinstance(entry.get('path'), str):
        raise ValueError('covers 항목에 path 문자열이 필요합니다')
    row = {'path': repo_path(entry['path']), 'symbols': strings(entry.get('symbols', []), 'symbols'),
           'checks': strings(entry.get('checks', []), 'checks')}
    if 'role' in entry:
        if not isinstance(entry['role'], str) or entry['role'] not in ROLES:
            raise ValueError('covers.role에는 caller 또는 observation을 지정하세요')
        row['role'] = entry['role']
    return row


def review_entry(repo, entry, base, changes, renames):
    """Keep unchanged callers and observations until we know which checks changed."""
    row = cover(entry)
    path, symbols = row['path'], row['symbols']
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
    if not change and not stale and 'role' not in row:
        return None
    item = {**row, 'change': change['change'] if change else None,
            'layers': change['layers'] if change else [], 'stale': stale, 'symbols': states}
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
        covered, unchanged = set(), []
        for number, entry in enumerate(covers):
            path = entry.get('path') if isinstance(entry, dict) else None
            try:
                item = review_entry(repo, entry, base, changes, renames)
            except (OSError, ValueError) as error:
                label = path if isinstance(path, str) else f'covers[{number}]'
                result['unsupported'].append({'path': label, 'reason': str(error)})
            else:
                if item:
                    if item['change'] or item['stale']:
                        result['mapped'].append(item)
                    else:
                        unchanged.append(item)
            if isinstance(path, str):
                covered.update((path, renames.get(path, path)))
        if unchanged and result['mapped']:
            # An entry without labels applies to the whole skill. Do not expand transitively through a shared caller.
            affected = {check for item in result['mapped'] for check in item['checks']}
            all_checks = any(not item['checks'] for item in result['mapped'])
            result['mapped'].extend(item for item in unchanged
                                    if all_checks or not item['checks'] or not affected.isdisjoint(item['checks']))
        result['mapped'].sort(key=lambda item: item['path'])
        result['unsupported'].sort(key=lambda item: (item['path'] or '', item['reason']))
        result['unmapped'] = [changes[p] for p in sorted(changes)
                              if p not in covered and not RECORDS.fullmatch(p)]
        result['status'] = ('error' if result['unsupported'] else
                            'review' if result['mapped'] or result['unmapped'] else 'clean')
    except (OSError, ValueError) as error:
        result['errors'].append(str(error))
    return result


def review(start, skill=None):
    report = {'version': 1, 'status': 'error', 'head': None, 'skills': [], 'errors': []}
    try:
        root = toplevel(start)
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


def unique_keys(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError(f'중복 키: {[key for key, _ in pairs]}')
    return data


def read_json(path):
    """Return the parsed file and the digest of the exact bytes that were parsed."""
    raw = path.read_bytes()
    try:
        data = json.loads(raw.decode('utf-8-sig'), object_pairs_hook=unique_keys)
    except ValueError as error:
        raise ValueError(f'{path.name}: {error}') from error
    return data, hashlib.sha256(raw).hexdigest()


def recorded(base, ref):
    """A preserved record beside the evaluation file; it may live outside the repository."""
    ref, = strings([ref], '기록 경로')
    target = base / ref
    if not target.is_file():
        raise ValueError(f'파일이 아닙니다: {ref}')
    return target


def exact(item, keys, where):
    if not isinstance(item, dict) or item.keys() != keys:
        raise ValueError(f'{where}: 필드는 {", ".join(sorted(keys))}여야 합니다')
    return item


def identified(items, keys, where):
    """Return {id: item} for a list of objects with exactly these fields."""
    if not isinstance(items, list):
        raise ValueError(f'{where}: 배열이 필요합니다')
    found = {}
    for item in items:
        exact(item, keys, where)
        name, = strings([item['id']], f'{where}.id')
        if name in found:
            raise ValueError(f'{where}: 중복 ID {name}')
        found[name] = item
    return found


def locations(value, known, where, *, required=True):
    """Repository paths that exist in the given tree."""
    if not isinstance(value, list) or required and not value:
        raise ValueError(f'{where}: 경로 배열이 필요합니다')
    for path in value:
        if repo_path(path) not in known:
            raise ValueError(f'{where}: 해당 커밋에 없는 경로입니다: {path}')
    return value


def candidates(report, skill, before, after, changed):
    """Return {path: (mapped or unmapped, changed while every checked name stayed)} from a stored report."""
    try:
        if report['version'] != 1 or report['head'] != after:
            raise ValueError(f'report의 head가 after({after})가 아닙니다')
        entries = [item for item in report['skills'] if item['skill'] == skill]
        if len(entries) != 1:
            raise ValueError(f'report에 {skill}의 결과가 없습니다')
        entry, = entries
        if entry['sync_commit'] != before:
            raise ValueError(f'report의 sync_commit이 before({before})가 아닙니다')
        if entry['status'] not in ('clean', 'review'):
            raise ValueError(f'report가 {skill}의 후보를 확정하지 못했습니다')
        listed = {}
        for kind in ('mapped', 'unmapped'):
            for item in entry[kind]:
                names = {item[key] for key in ('path', 'new_path', 'old_path') if key in item}
                if set(item['layers']) - {'committed'}:
                    raise ValueError(f'report에 커밋하지 않은 변경이 있습니다: {item["path"]}')
                if item['change'] and not names & changed:
                    raise ValueError(f'report의 변경이 before..after에 없습니다: {item["path"]}')
                kept = bool(kind == 'mapped' and item['change'] and not item['stale'] and item['symbols'])
                for name in names:
                    listed.setdefault(name, (kind, kept))
    except (KeyError, TypeError) as error:
        raise ValueError(f'formal-sync --json 보고서 형식이 아닙니다: {error!r}') from error
    if missing := changed - listed.keys():
        raise ValueError(f'report에 before..after의 변경이 빠졌습니다: {", ".join(sorted(missing))}')
    return listed


def evaluate_case(root, base, case):
    before = commit_id(root, case['before'], 'before')
    after = commit_id(root, case['after'], 'after')
    old, new = read_tree(root, before), read_tree(root, after)
    known = old.keys() | new.keys()
    changed = {path for path in known if old.get(path) != new.get(path) and not RECORDS.fullmatch(path)}
    if not changed:
        raise ValueError('before와 after 사이에 변경이 없습니다')
    skill, = strings([case['skill']], 'skill')

    report, report_hash = read_json(recorded(base, case['report']))
    listed = candidates(report, skill, before, after, changed)
    if git(root, 'merge-base', '--is-ancestor', before, after, ok=(0, 1)).returncode:
        raise ValueError('after는 before 이후의 커밋이어야 합니다')
    review, review_hash = read_json(recorded(base, case['review']))
    exact(review, {'reviewer', 'findings'}, 'review')
    reviewer, = strings([review['reviewer']], 'reviewer')
    findings = identified(review['findings'], {'id', 'code', 'model', 'claim'}, 'findings')
    for name, finding in findings.items():
        strings([finding['claim']], f'findings.{name}.claim')
        locations(finding['code'], known, f'findings.{name}.code')
        locations(finding['model'], old, f'findings.{name}.model', required=False)
    if not strings(case['evidence'], 'evidence'):
        raise ValueError('사람이 확인한 정답의 evidence 파일이 필요합니다')
    evidence = {}
    for ref in case['evidence']:
        raw = recorded(base, ref).read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        if not raw.strip() or digest in (report_hash, review_hash):
            raise ValueError('후보·검토 기록과 별개의 비어 있지 않은 정답 근거가 필요합니다')
        evidence[ref] = digest

    mismatches = identified(case['mismatches'], {'id', 'code', 'model'}, 'mismatches')
    verdicts = case['verdicts']
    if not isinstance(verdicts, dict) or verdicts.keys() != findings.keys():
        raise ValueError(f'verdicts는 검토의 모든 finding ID를 판정해야 합니다: {sorted(findings)}')
    for name, verdict in verdicts.items():
        if verdict is not None and (not isinstance(verdict, str) or verdict not in mismatches):
            raise ValueError(f'verdicts.{name}: 없는 mismatch ID입니다: {verdict!r}')

    def kept(paths):
        return any(listed.get(path, (None, False))[1] for path in paths)

    results, relevant = {}, set()
    for name, mismatch in mismatches.items():
        code = locations(mismatch['code'], known, f'mismatches.{name}.code')
        locations(mismatch['model'], old, f'mismatches.{name}.model')
        if not changed.intersection(code):
            raise ValueError(f'mismatches.{name}.code: before..after에서 바뀐 파일이 하나는 필요합니다')
        relevant.update(code)
        # Every changed file is listed, so at least one location of each mismatch is a candidate.
        kinds = {listed[path][0] for path in code if path in listed}
        results[name] = {'candidate': 'mapped' if 'mapped' in kinds else 'unmapped',
                         'unlisted': sorted(set(code) - listed.keys()),
                         'found_by': sorted(finding for finding, verdict in verdicts.items() if verdict == name),
                         'same_symbols': kept(code)}
    false_positives = sorted(name for name, verdict in verdicts.items() if verdict is None)
    return {'id': case['id'], 'skill': skill, 'before': before, 'after': after, 'reviewer': reviewer,
            'same_symbols': kept(listed), 'mismatches': results, 'findings': len(findings),
            'false_positives': false_positives,
            'same_symbol_false_positives': [name for name in false_positives if kept(findings[name]['code'])],
            'extra_files': sorted(listed.keys() - relevant),
            'sha256': {'report': report_hash, 'review': review_hash, 'evidence': evidence}}


def summarize(cases):
    def labels(key, selected=lambda case: True):
        return [f'{case["id"]}/{name}' for case in cases if selected(case) for name in case[key]]

    mismatches = [(f'{case["id"]}/{name}', item) for case in cases for name, item in case['mismatches'].items()]
    return {'cases': len(cases),
            'controls': sum(not case['mismatches'] for case in cases),
            'same_symbol_cases': sum(case['same_symbols'] for case in cases),
            'mismatches': len(mismatches),
            # What formal-sync listed; no verdict changes these.
            'candidates': {'mapped': [label for label, item in mismatches if item['candidate'] == 'mapped'],
                           'unmapped_only': [label for label, item in mismatches if item['candidate'] == 'unmapped'],
                           'missed_files': [f'{label}:{path}' for label, item in mismatches
                                            for path in item['unlisted']],
                           'extra_files': sum(len(case['extra_files']) for case in cases)},
            # What the review understood, according to the adjudicator.
            'meaning': {'found': sum(bool(item['found_by']) for _, item in mismatches),
                        'missed': [label for label, item in mismatches if not item['found_by']],
                        'findings': sum(case['findings'] for case in cases),
                        'false_positives': labels('false_positives'),
                        'control_false_positives': labels('false_positives', lambda case: not case['mismatches']),
                        'same_symbol_false_positives': labels('same_symbol_false_positives')}}


def evaluate(start, source):
    result = {'version': 1, 'status': 'error', 'adjudicator': None, 'input_sha256': None,
              'cases': [], 'summary': None, 'errors': [], 'note': EVALUATION_NOTE}
    try:
        root = toplevel(start)
        source = start / source
        data, result['input_sha256'] = read_json(source)
        exact(data, {'version', 'adjudicator', 'cases'}, '평가 파일')
        if data['version'] != 1:
            raise ValueError('지원하는 평가 파일 version은 1입니다')
        result['adjudicator'], = strings([data['adjudicator']], 'adjudicator')
        cases = identified(data['cases'], {'id', 'skill', 'before', 'after', 'report', 'review',
                                           'evidence', 'mismatches', 'verdicts'}, 'cases')
        if not cases:
            raise ValueError('cases가 비어 있습니다')
        seen = set()
        for name, case in sorted(cases.items()):
            try:
                item = evaluate_case(root, source.parent, case)
                key = item['skill'], item['before'], item['after']
                if key in seen:
                    raise ValueError('같은 검증 스킬의 동일한 변경은 한 사례로 모으세요')
                seen.add(key)
                result['cases'].append(item)
            except (OSError, ValueError) as error:
                result['errors'].append(f'{name}: {error}')
    except (OSError, ValueError) as error:
        result['errors'].append(str(error))
    # A total over only the readable cases would hide the others.
    if not result['errors']:
        summary = result['summary'] = summarize(result['cases'])
        missed = (summary['candidates']['missed_files'] or summary['meaning']['missed']
                  or summary['meaning']['false_positives'])
        result['status'] = 'review' if missed else 'clean'
    return result


def describe(item):
    path = item['path']
    if item.get('new_path'):
        path = f'{path} -> {item["new_path"]}'
    elif item.get('old_path'):
        path = f'{item["old_path"]} -> {path}'
    label = CHANGES.get(item['change'], '대응 낡음' if item['stale'] else '미변경')
    if 'role' in item:
        label += ' ' + ROLES[item['role']]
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
    parser.add_argument('--evaluate', metavar='FILE',
                        help='알려진 과거 변경의 검토 결과를 평가 (템플릿 전용, 항상 JSON)')
    args = parser.parse_args(argv)
    if args.evaluate and args.skill:
        parser.error('--evaluate는 --skill과 함께 쓸 수 없습니다')
    # File names may not be valid in the console code page.
    sys.stdout.reconfigure(encoding='utf-8', errors='backslashreplace')
    report = evaluate(Path.cwd(), args.evaluate) if args.evaluate else review(Path.cwd(), args.skill)
    if args.json or args.evaluate:
        print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        print(render(report, args.skill is not None))
    return CODES[report['status']]


if __name__ == '__main__':
    sys.exit(main())
