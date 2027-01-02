"""Read one completed maintenance run as material for the next plan. This asks Git what changed; it runs nothing else.

A journal alone proves little: anyone can edit it. It counts here only when its archive is sealed as complete, the
adopted plan and required steps match that seal, and the reports and the original results of the final run are intact.
Even then it says what held for that input. Whether it still holds is for the next run to measure.
"""

from datetime import datetime
import subprocess

from continuity import condition_map
from evidence import checksum, digest, environment, read, verify_raw
from ledger import VERSION, _archived, _fold, _paths, cohort
from operations import REPORTS, STORE, _sealed_by
from policy import required_map
from portfolio import PROBLEMS, rank_candidates
from runtime import _git
from scope import covers
from verdict import accepted, check_final, current_plan, expected


READABLE = (3, VERSION)  # Version 3 has the same journal, but its archive does not seal the required steps.


class Completed:
    def __init__(self, path, root):
        source = (root / path).resolve()
        if source.parent != root / STORE:
            raise ValueError(f'{path}: 현재 프로젝트의 {STORE} 아래에 있는 실행 저널이 필요합니다.')
        state = read(source)
        if type(state.get('version')) is not int or state['version'] not in READABLE:
            raise ValueError(f'{path}: 저널 형식이 다릅니다. 작성한 버전의 도구로 확인하세요.')
        if state['id'] != source.stem or state['complete'] is not True or state['interrupted']:
            raise ValueError(f'{path}: --check까지 통과한 완료 실행만 다음 계획의 근거로 씁니다.')
        self.id, self.state, self.scope = state['id'], state, state['plan']['scope']
        self.plan, self.folder = current_plan(state), root / REPORTS / state['id']
        self.final = [run for run in state['finals'][-1]['runs'] if run['side'] == 'final']
        self._check_seal(source, path)
        self._check_originals(path)
        self._read_history(source.parent, path)

    def _check_seal(self, source, path):
        folder, _ = _paths(source.parent, self.scope)
        self.record, seal = _archived(folder / source.name, self.scope)
        if not self.record['complete'] or not _sealed_by(seal, self.state, self.scope):
            raise ValueError(f'{path}: 저널과 봉인한 완료 기록이 다릅니다.')
        if self.state['version'] == VERSION and self.record.get('plan_sha') != digest(self.state['plan']):
            raise ValueError(f'{path}: 검증 경로와 영향 범위를 포함한 시작 계획이 봉인한 기록과 다릅니다.')
        # The seal covers the summary, so the plan in the journal has to agree with what the summary says about it.
        planned = condition_map(self.plan)
        sealed = self.record['conditions']
        if planned.keys() != sealed.keys() or any(
                planned[key].get(field) != value for key, row in sealed.items() for field, value in row.items()):
            raise ValueError(f'{path}: 저널의 관찰 조건이 봉인한 기록과 다릅니다.')
        if 'required' in self.record and self.record['required'] != required_map(self.plan):
            raise ValueError(f'{path}: 저널의 필수 단계가 봉인한 기록과 다릅니다.')

    def _check_originals(self, path):
        for name, sha in self.state['outputs'].items():
            report = self.folder / name
            if report.resolve() != report or checksum(report) != sha:
                raise ValueError(f'{path}: 완료 보고서가 기록한 지문과 다릅니다: {name}')
        final = self.state['finals'][-1]
        for run in (*final['runs'], *(item['run'] for item in final['replays'])):
            verify_raw(self.folder, run)
        check_final(self.state, final)

    def _read_history(self, store, path):
        """Later runs may have found what this one did not. Reads the index without rewriting it."""
        index, _ = _fold(store, self.scope, None)
        records = cohort([*index['records'], *([index['last']] if index['last'] else [])], self.plan)
        position = self.record['started'], self.id
        if newer := [row['id'] for row in records if row['complete'] and (row['started'], row['id']) > position]:
            raise ValueError(f'{path}: 더 최근에 완료한 실행이 있습니다. 그 저널을 지정하세요: {newer[-1]}')
        self.defects = {row['id']: row for record in records for row in record['defects']}
        self.deferrals = {row['id']: row['reason'] for row in rank_candidates(records)[1]}
        seen = {(record['environment'], row['test']): (record['id'], row['status'])
                for record in records for row in record['observations']}
        self.problems = {test: f'{run}: {status}' for (_, test), (run, status) in seen.items() if status in PROBLEMS}

    @property
    def finished(self):
        return datetime.fromisoformat(self.state['checked_at']).timestamp()

    @property
    def same_machine(self):
        return self.state['machine'] == environment()

    def witnesses(self):
        """Each counterexample that a repair reproduced, with the exact command and the fingerprint of its input."""
        found = [item for guard in self.record.get('regression_guards', {}).values()
                 for item in guard['witnesses'].values()]
        found += [item['witness'] for row in accepted(self.state) if row['change']['goal'] == 'repair'
                  for item in row['replays'] if item['side'] == 'before']
        return list({item['fingerprint']: item for item in found}.values())

    def regressions(self):
        """Map each test that keeps a repaired defect from returning to the conditions that it was repaired under."""
        found = {}
        for item in self.witnesses():
            replay = item['replay']
            found.setdefault(replay.get('regression', item['test']), set()).add(replay['rule'])
        for row in self.defects.values():
            if replay := row.get('replay'):
                found.setdefault(replay['regression'], set()).add(replay['rule'])
        return found

    def changed(self, root, files):
        """Paths that differ from the input of this run, or None when they cannot be listed.

        The run kept one fingerprint of all files. An uncommitted edit from before it that was taken back since then
        shows only as a difference that no listed path explains.
        """
        if digest(files) == expected(self.state):
            return set()
        base = self.state['revision']
        if base == 'unborn':
            return None
        try:
            tracked = _git(root, 'ls-tree', '-r', '-z', '--name-only', '--full-tree', base)
            edited = _git(root, '-c', 'core.safecrlf=false', 'diff', '-z', '--name-only', '--no-renames',
                          '--no-ext-diff', base, '--')
        except (ValueError, subprocess.SubprocessError):
            return None  # A rewritten or shallow history no longer has the commit.
        tracked, edited = (set(filter(None, output.decode('utf-8').split('\0'))) for output in (tracked, edited))
        adopted = {path for row in accepted(self.state) for path in row['change']['files']}
        return edited | (files.keys() - tracked) | adopted or None


def affected(plan, paths):
    """Return (suites, undeclared paths). Every suite is affected when the impact of one path is not declared."""
    impact, chosen, undeclared = plan.get('impact', {}), set(), []
    for path in sorted(paths):
        suites = [names for entry, names in impact.items() if covers(entry, path)]
        if not suites:
            undeclared.append(path)
        chosen.update(*suites)
    if undeclared:
        return list(plan['suites']), undeclared
    # A condition that several suites observe together cannot be judged by some of them. See scope.select_suites.
    groups = [{test.partition('::')[0] for test in row['tests']} for row in plan['coverage'].values()]
    while grown := [group for group in groups if group & chosen and not group <= chosen]:
        chosen.update(*grown)
    return [name for name in plan['suites'] if name in chosen], []
