# /// script
# requires-python = ">=3.11"
# dependencies = ["jsonschema==4.25.1"]
# ///
"""Inject concurrency, crash recovery and restart defects into one TLA+ model and count detections,
and check that fair retry and recovery eventually confirm every request.

Needs git, Java 11+ and the pinned tla2tools.jar (TLA2TOOLS, or
~/.cache/tlaplus/v1.7.4/tla2tools.jar). A missing tool fails; nothing is skipped.
The result covers the model within two requests and one crash, not product code.

The lost update counterexample that TLC prints is also replayed on the sample implementation
tests/native/point_credit.py with two SQLite connections. That checks this one schedule on the
sample, not other schedules and not a deployed product.
"""

from contextlib import chdir
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import sys
import unittest
from unittest.mock import patch
from uuid import uuid4

sys.dont_write_bytecode = True

from formal_coverage import merge_results, report, verify_evidence_files
from formal_mutations import execution_header
from test_formal_tools import DeploymentCase, NATIVE, java


MODEL = 'tests/native/PointCredit.tla'
CONFIG = 'tests/native/PointCredit.cfg'
PROGRESS = 'tests/native/PointCreditProgress.cfg'
PROPERTY = 'EveryRequestAcked'
REACH = {
    'both-read': 'phase = [r1 |-> "read", r2 |-> "read"]',
    'crash-before-ack': 'atCrash = <<{"r1"}, {}>>',
    'restart-after-ack': 'atCrash = <<{"r1"}, {"r1"}>>',
}
INVARIANTS = ['AckedSurvives', 'NoDoubleApply', 'NoLostUpdate']
# One defect each, applied to the unchanged original:
# (description, old text, new text, violated invariant, what its counterexample must pass through).
DEFECTS = {
    'concurrent-overwrite': (
        '읽은 뒤 잔액이 바뀌었는지 확인하지 않고 덮어쓴다.',
        'IF balance = seen[r]', 'IF TRUE', 'NoLostUpdate',
        (r'phase = \[r1 \|-> "read", r2 \|-> "read"\]',)),
    'recovery-reapplies': (
        '복구 후 저장된 처리 기록을 확인하지 않고 다시 더한다.',
        r'IF r \in applied', 'IF FALSE', 'NoDoubleApply',
        (r'atCrash = <<\{"r[12]"\}, \{\}>>', r'balance = 2')),
    'restart-forgets': (
        '재시작이 저장된 상태를 읽지 않고 초기화한다.',
        r'/\ UNCHANGED <<balance, applied, acked>>', r"/\ balance' = 0 /\ applied' = {} /\ UNCHANGED acked",
        'AckedSurvives', (r'atCrash = <<\{"r[12]"\}, \{"r[12]"\}>>', r'applied = \{\}')),
}


def schedule(counterexample):
    """(action, request, stored balance, stored requests) of each step TLC printed.

    The request of a step is the one whose phase it changed.
    """
    steps, before = [], None
    for action, body in re.findall(r'^\d+: <(\w+)[^>]*>\n((?:/\\ .*\n?)+)', counterexample, re.M):
        state = dict(re.findall(r'^/\\ (\w+) = (.*)$', body, re.M))
        phase = dict(re.findall(r'(\w+) \|-> "(\w+)"', state['phase']))
        if before:
            request, = (r for r in phase if phase[r] != before[r])
            steps.append((action, request, int(state['balance']), set(re.findall(r'"(\w+)"', state['applied']))))
        before = phase
    return steps


def load(path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def stored(database):
    """Read the durable balance and requests without the implementation under test."""
    db = sqlite3.connect(database)
    try:
        return (db.execute('SELECT points FROM balance').fetchone()[0],
                {request for request, in db.execute('SELECT request FROM applied')})
    finally:
        db.close()


def run_schedule(implementation, database, steps):
    """Run the steps with one connection per request, restart, then let every client retry.

    Returns what was stored after each step.
    """
    requests = sorted({request for _, request, *_ in steps})
    workers = {request: implementation.Worker(database) for request in requests}
    seen, after = {}, []
    for action, request, *_ in steps:
        if action == 'Read':
            seen[request] = workers[request].read(request)
        elif action == 'Write':
            workers[request].write(request, seen[request])
        else:
            raise ValueError(f'구현에 옮기지 않은 모델 동작: {action}')
        after.append(stored(database))
    for worker in workers.values():
        worker.close()
    for request in requests:
        worker = implementation.Worker(database)
        if (points := worker.read(request)) is not None:
            worker.write(request, points)
        worker.close()
    return after


class RecoveryTest(DeploymentCase):
    def deploy(self, *names):
        binary = java()
        self.env['JAVA'] = binary
        self.env['PATH'] = os.pathsep.join((str(Path(binary).parent), self.env['PATH']))
        self.env.setdefault('TLA2TOOLS', str(Path.home() / '.cache/tlaplus/v1.7.4/tla2tools.jar'))
        for name in ('PointCredit.tla', 'tlc_check.py', *names):
            self.copy(NATIVE / name, f'tests/native/{name}')

    def use(self, config, states, predicates, *options):
        """Make one configuration of the model the required check."""
        reach = [arg for name in states for arg in ('--reach', f'{name}={REACH[name]}')]
        self.register(
            'formal', ['python', 'tests/native/tlc_check.py', MODEL, config, *reach, *options],
            [MODEL, config, 'tests/native/tlc_check.py'],
            {'kind': 'model', 'required_states': dict.fromkeys(states, 1), 'required_predicates': predicates},
            env=['TLA2TOOLS', 'JAVA'], tools=['java'])

    def test_each_defect_is_rejected_by_its_own_invariant(self):
        self.deploy('PointCredit.cfg')
        self.use(CONFIG, list(REACH), INVARIANTS)
        data = json.loads((self.root / 'formal-coverage.json').read_text(encoding='utf-8'))
        data['rules'][0]['description'] = '같은 요청은 재시작 후에도 한 번만 적립하며 승인한 포인트는 보존한다.'
        data['mutations'] = {
            key: {'axis': 'design', 'target': 'accept-once', 'check': self.check, 'description': description,
                  'expected': f'Invariant {invariant} is violated'}
            for key, (description, _, _, invariant, _) in DEFECTS.items()}
        data['protection'] = {'rules': [], 'scenarios': [], 'mutations': list(DEFECTS)}
        data['rules'][0]['bindings'] = {self.check: INVARIANTS}
        self.write('formal-coverage.json', json.dumps(data, ensure_ascii=False))
        baseline, _ = self.verify('passed')
        self.assertEqual(baseline['run']['workload']['checked_predicates'], INVARIANTS)
        receipt = json.loads((self.root / '.work/reports/formal/formal.json').read_bytes())
        fingerprint = hashlib.sha256((self.root / 'formal-coverage.json').read_bytes()).hexdigest()
        normal = merge_results([receipt], data['revision'], fingerprint, required_properties={})

        # Never replace the normal run's receipt or logs with an injected failure.
        clone = shutil.copytree(self.root, self.temp / 'isolated', ignore=shutil.ignore_patterns('.work', '.git'))
        with patch.object(self, 'root', clone):
            self.command(['git', 'init', '-q'])
            run_id = uuid4().hex
            observed, counterexamples = self.check_mutations(run_id)
            restored, _ = self.verify('passed')
            self.assertEqual(restored['run']['input_hash'], baseline['run']['input_hash'])
        shutil.copytree(clone / '.work/mutants', self.root / '.work/mutants')
        runs = {'revision': data['revision'], 'run_id': run_id, 'mutations': {
            key: dict(record, check=self.check, baseline_run=baseline['run']['id'],
                      baseline_input_hash=baseline['run']['input_hash']) for key, record in observed.items()}}
        result = report(data, normal, adopted={'example.md:SCN-1': {}}, mutations=runs)
        with chdir(self.root):
            verify_evidence_files(result, runs, Path('.work/summary.json'))
        self.assertEqual(result['mutations']['summary']['design'], {
            'total': 3, 'detected': 3, 'survived': 0, 'inconclusive': 0, 'not_run': 0, 'detected_percent': 100.0})
        self.assertEqual(result['mutations']['unmet'], [])
        # Deliberately not part of the report above: the sample is not the checked design or a product.
        self.replay_on_implementation(counterexamples['concurrent-overwrite'])

    def replay_on_implementation(self, counterexample):
        """TLC's lost update schedule must break the unguarded sample and no longer the sample itself."""
        steps = schedule(counterexample)
        self.assertEqual([action for action, *_ in steps], ['Read', 'Read', 'Write', 'Write'])
        requests = {request for _, request, *_ in steps}
        self.assertEqual(len(requests), 2)

        source = NATIVE / 'point_credit.py'
        text = source.read_text(encoding='utf-8')
        self.assertEqual(text.count('WHERE points = ?1'), 1)
        self.write('../unguarded_point_credit.py', text.replace('WHERE points = ?1', 'WHERE ?1 IS NOT NULL'))
        guarded, unguarded = load(source), load(self.temp / 'unguarded_point_credit.py')

        def exactly_once(database):
            balance, applied = stored(database)
            self.assertEqual(applied, requests)
            self.assertEqual(balance, len(applied), 'NoLostUpdate, NoDoubleApply')

        # Without the guard the database goes through the very states of the counterexample,
        # and restart and retry cannot repair them.
        lost = self.temp / 'unguarded.db'
        self.assertEqual(run_schedule(unguarded, lost, steps), [tuple(step[2:]) for step in steps])
        with self.assertRaisesRegex(AssertionError, 'NoLostUpdate'):
            exactly_once(lost)

        # The guard refuses the second write; the retry after the restart adds that point once.
        kept = self.temp / 'guarded.db'
        self.assertEqual(run_schedule(guarded, kept, steps)[-1], (1, {steps[2][1]}))
        exactly_once(kept)

        # One request after the other does not expose the defect, so the interleaving is what detects it.
        serial = self.temp / 'serial.db'
        run_schedule(unguarded, serial, sorted(steps, key=lambda step: step[1]))
        exactly_once(serial)

    def test_progress_needs_fair_steps_and_unblocked_recovery(self):
        self.deploy('PointCredit.cfg', 'PointCreditProgress.cfg')
        progress = (PROGRESS, ['crash-before-ack'], [PROPERTY], '--temporal', PROPERTY)
        self.use(*progress)
        baseline, _ = self.verify('passed')
        self.assertEqual(baseline['run']['workload']['checked_predicates'], [PROPERTY])

        # Without fairness, and with fairness for one worker only, a request may wait forever.
        for old, new, confirmed in (
                ('FairSpec == Spec /\\ Fairness', 'FairSpec == Spec', r'\{("r[12]")?\}'),
                ('Fairness == \\A r \\in Requests :', 'Fairness == \\A r \\in {"r1"} :', r'\{"r1"\}')):
            undo = self.mutate(MODEL, old, new)
            item, _ = self.verify('failed')
            undo()
            self.assertIn('Temporal properties were violated', item['replay'])
            self.assertIn('Stuttering', item['replay'])
            self.assertRegex(re.findall(r'acked = (.*)', item['replay'])[-1], f'^{confirmed}$')

        # Recovery retries a stored request with a stale balance forever: safe, but never confirmed.
        undo = self.mutate(
            MODEL, 'THEN phase\' = [phase EXCEPT ![r] = "stored"] /\\ UNCHANGED seen',
            'THEN phase\' = [phase EXCEPT ![r] = "read"] /\\ seen\' = [seen EXCEPT ![r] = 0]')
        self.use(CONFIG, ['crash-before-ack'], INVARIANTS)
        self.verify('passed')
        self.use(*progress)
        item, _ = self.verify('failed')
        undo()
        self.assertIn('Temporal properties were violated', item['replay'])
        self.assertIn('Back to state', item['replay'])
        self.assertRegex(item['replay'], r'atCrash = <<\{"r')

        # TLC succeeds in both cases below, so only the evidence of the temporal check rejects them.
        for name, old, new, reason in (
                (PROGRESS, 'PROPERTY', '\\* PROPERTY', '현재 []'),
                (MODEL, '\\A r \\in Requests : <>(r \\in acked)', '[](acked \\subseteq Requests)',
                 '시간 속성 검사 근거가 없습니다')):
            undo = self.mutate(name, old, new)
            item, log = self.verify('not_run')
            undo()
            self.assertIn('No error has been found', log)
            self.assertIn(reason, item['reason'])

    def check_mutations(self, run_id):
        # TLC itself succeeds when no requests can overlap or no crash happens.
        for name, old, new, missing in ((CONFIG, '{"r1", "r2"}', '{"r1"}', 'both-read'),
                                        (MODEL, 'Crash ==\n    /\\ atCrash = <<>>', 'Crash ==\n    /\\ FALSE',
                                         'crash-before-ack')):
            undo = self.mutate(name, old, new)
            item, log = self.verify('not_run')
            self.assertIn('No error has been found', log)
            self.assertIn(f'state_hits.{missing}', item['reason'])
            undo()

        observed, counterexamples = {}, {}
        (self.root / '.work/mutants').mkdir()
        for key, (_, old, new, invariant, path) in DEFECTS.items():
            undo = self.mutate(MODEL, old, new)
            mutant_hash = hashlib.sha256((self.root / MODEL).read_bytes()).hexdigest()
            item, log = self.verify('failed')
            undo()
            counterexamples[key] = item['replay']
            self.assertIn(f'Invariant {invariant} is violated', item['replay'])
            for line in path:
                self.assertRegex(item['replay'], line)
            # The next run overwrites the numbered log, so keep the one that shows this defect.
            evidence = f'.work/mutants/{key}.log'
            execution_id = item['run']['id']
            violation = re.search(r'Invariant (\w+) is violated', log)
            header = execution_header(run_id, execution_id, key, 1, self.check, mutant_hash,
                                      violation[0], violation[1])
            with (self.root / evidence).open('xb') as dest, (self.root / item['evidence']).open('rb') as src:
                dest.write(json.dumps(header).encode() + b'\n')
                shutil.copyfileobj(src, dest)
            with (self.root / evidence).open('rb') as saved:
                digest = hashlib.file_digest(saved, 'sha256').hexdigest()
            observed[key] = {
                'status': item['status'], 'evidence': evidence, 'mutant_hash': mutant_hash,
                'failure': violation[0], 'failed_id': violation[1],
                'execution_id': execution_id, 'log_hash': digest}

        return observed, counterexamples


if __name__ == '__main__':
    unittest.main()
