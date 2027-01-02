# /// script
# requires-python = ">=3.11"
# dependencies = ["jsonschema==4.25.1"]
# ///
"""Give the project's own validators and the standalone maintenance reader and gate the same runner evidence.

The maintenance skill may not import the project, so it repeats part of scripts/formal_contract.py. One real
`formal-verify` of the example ledger supplies the evidence. Both sides must agree on each edit of it, except where
a test names the stricter rule of the maintenance run. The reports of ordinary test tools are judged the same way by
scripts/formal_native.py, which reduces a whole report to one verdict.
"""

from contextlib import chdir, redirect_stderr, redirect_stdout
import copy
from io import BytesIO, StringIO, TextIOWrapper
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True
SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS.parent / '.agents/skills/verification-maintenance/scripts'))
import formal
import formal_bench
import formal_coverage
import formal_native
from formal_contract import validate_counts, workload_volume
from evidence import collect
from gates import expand_required, gate_issue, validate_required
from readers import parse_results


DESIGN = '''import json, os
from pathlib import Path

# Each request records its key and adds one point; a repeated key changes nothing.
start = (frozenset(), 0)
seen, frontier, depth = {start}, {start}, 0
while frontier:
    frontier = {(keys | {key}, points + (key not in keys)) for keys, points in frontier for key in (0, 1)} - seen
    seen |= frontier
    depth += bool(frontier)
Path(os.environ['FORMAL_WORKLOAD']).write_text(json.dumps({
    'states': len(seen), 'depth': depth, 'state_hits': {'recorded': sum(bool(keys) for keys, _ in seen)},
    'checked_predicates': ['CountedOnce'], 'bounds': 'two request keys'}))
raise SystemExit(int(any(len(keys) != points for keys, points in seen)))
'''
GENERATED = '''from itertools import product
import unittest

from ledger import Ledger
from metering import Meter

meter = Meter(sequence_limit=3)


class Requests(unittest.TestCase):
    def judge(self, sequences):
        record = meter.record(self)
        for keys in sequences:
            record.start()
            ledger = Ledger()
            record.prepared()
            accepted = [ledger.accept(key) for key in keys]
            expected = [key not in keys[:index] for index, key in enumerate(keys)]
            record.judged(accepted == expected, len(keys), {'duplicate': len(set(keys)) < len(keys)})
            self.assertEqual(accepted, expected)

    def test_each_order(self):
        self.judge(product((0, 1, 2), repeat=3))

    def test_retry(self):
        self.judge([(0, 0), (1, 1)])
'''
FIXED = '''import unittest

from ledger import Ledger


class First(unittest.TestCase):
    def test_first_request(self):
        self.assertTrue(Ledger().accept('a'))
'''
# Hands over an existing completion as if its command had just written it, so that only its content is judged.
SUBMIT = '''from datetime import datetime, timezone
import json, os, sys
from pathlib import Path

at = datetime.now(timezone.utc).isoformat()
for name in ('formal/formal.json', 'formal/properties.json', 'formal-coverage/summary.json', 'formal/completion.json'):
    path = Path('.work/reports') / name
    if path.is_file():
        raw = path.read_bytes()
        if path.name == 'completion.json' and '--keep-time' not in sys.argv:
            raw = json.dumps(dict(json.loads(raw), at=at)).encode()
        fresh = path.with_suffix('.new')
        fresh.write_bytes(raw)
        os.replace(fresh, path)
'''
EACH, RETRY = 'Requests.test_each_order', 'Requests.test_retry'
INVENTORY = {
    'revision': 'ledger-v1',
    'rules': [{'id': 'accept-once', 'source': 'example', 'description': 'A request key counts once.', 'scenarios': [],
               'basis': 'example rule', 'coverage': 'direct', 'checks': ['ledger/model'],
               'properties': {'coverage': 'direct', 'checks': ['ledger/first', 'ledger/orders']}}],
    'check_policy': {
        'ledger/model': {'kind': 'model', 'required_states': {'recorded': 1}, 'required_predicates': ['CountedOnce']},
        'ledger/first': {'kind': 'test', 'test_ids': ['First.test_first_request']},
        'ledger/orders': {'kind': 'generated', 'test_ids': [EACH, RETRY], 'required_classes': {'duplicate': 10}}},
    'minimums': {'ledger/orders': {'cases': 20}}}
VERIFY = [sys.executable, '-B', str(SCRIPTS / 'formal_verify.py')]
PROPERTIES = {'kind': 'properties', 'command': VERIFY, 'tests': ['ledger/first', 'ledger/orders'], 'completion': True,
              'result': '.work/reports/formal/properties.json'}
FORMAL = PROPERTIES | {'kind': 'formal', 'tests': ['ledger/model'], 'result': '.work/reports/formal/formal.json'}
# The same verdict in both vocabularies, unless every test without a verdict was marked to be skipped.
VERDICTS = {'passed': 'passed', 'failed': 'failed', 'not_run': 'error'}
# Where a batch keeps the record and the measurements of each check.
MODEL, FIRST, ORDERS = ('results', 'ledger/model'), ('properties', 'ledger/first'), ('properties', 'ledger/orders')
WORK = ('run', 'workload')


def put(*path):
    """An edit of nested objects: the names down to one field, then its new value."""
    *parents, key, value = path

    def edit(data):
        for parent in parents:
            data = data[parent]
        data[key] = copy.deepcopy(value)
    return edit


def drop(*path):
    *parents, key = path

    def edit(data):
        for parent in parents:
            data = data[parent]
        del data[key]
    return edit


def go_events(*events):
    """Each event of package m is an action, optionally a test, and optionally a dict of other fields."""
    rows = []
    for action, *rest in events:
        fields = rest.pop() if rest and isinstance(rest[-1], dict) else {}
        rows.append(json.dumps({'Action': action, 'Package': 'm'} | ({'Test': rest[0]} if rest else {}) | fields))
    return '\n'.join(rows)


def recorded(check, *change):
    """The same edit in the receipt and in the summary that aggregated it."""
    return put('properties', 'properties', check, *change), put('summary', 'properties', 'results', check, *change)


class ContractTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.base = Path(tmp.name).resolve()
        env = {key: value for key, value in os.environ.items() if not key.startswith(('GIT_', 'FORMAL_'))}
        cls.enterClassContext(patch.dict(os.environ, env | {'PYTHONUTF8': '1'}, clear=True))
        cls.records, cls.submit, cls.project = cls.base / 'records', cls.base / 'submit.py', cls.base / 'project'
        (cls.records / 'raw').mkdir(parents=True)
        cls.submit.write_text(SUBMIT, encoding='utf-8')
        cls.write_project()
        # The second run keeps the design result of the first one and repeats both implementation checks.
        for name, spec in (('fresh', PROPERTIES), ('reused', FORMAL)):
            row, issue = cls.step(spec, cls.project)
            if issue:
                log = cls.records / row['path'] / 'output.log'
                raise AssertionError(f"{issue}\n{log.read_text(encoding='utf-8', errors='replace')}")
            shutil.copytree(cls.project / '.work', cls.base / name / '.work')
        reports = Path('.work/reports/formal')
        cls.batches = {'formal': formal.read(cls.base / 'fresh' / reports / 'formal.json'),
                       'properties': formal.read(cls.base / 'fresh' / reports / 'properties.json'),
                       'reused': formal.read(cls.base / 'reused' / reports / 'formal.json')}

    @classmethod
    def write_project(cls):
        native, adapter = SCRIPTS.parent / 'tests/native', 'scripts/formal_python.py'
        schema = formal.MANIFEST_SCHEMA.as_posix()
        files = {'.gitignore': '/.work/\n', 'formal-coverage.json': json.dumps(INVENTORY),
                 'tests/formal/ledger/check.py': DESIGN, 'tests/properties/ledger/test_ledger.py': GENERATED,
                 'tests/properties/fixed/test_first.py': FIXED}
        for name, source in ((adapter, SCRIPTS / 'formal_python.py'), (schema, SCRIPTS.parent / schema),
                             ('ledger.py', native / 'ledger.py'), ('metering.py', native / 'metering.py')):
            files[name] = source.read_text(encoding='utf-8')
        for check, script, *inputs in (
                ('ledger/model', 'tests/formal/ledger/check.py'),
                ('ledger/first', 'tests/properties/fixed/test_first.py', 'ledger.py'),
                ('ledger/orders', 'tests/properties/ledger/test_ledger.py', 'ledger.py', 'metering.py')):
            files[(Path(script).parent / 'manifest.json').as_posix()] = json.dumps({
                'schema_version': 1, 'inputs': [adapter, script, *inputs],
                'commands': {check: [sys.executable, adapter, script]}})
        for name, content in files.items():
            path = cls.project / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding='utf-8', newline='\n')
        subprocess.run(['git', 'init', '-q'], cwd=cls.project, check=True)

    @classmethod
    def step(cls, spec, root):
        """Run one required command as a maintenance run does. Return its record and why it is incomplete."""
        plan = {'suites': {}, 'required': {'step': spec}}
        validate_required(plan)
        (name, spec), = expand_required(plan)
        state = {'deadline': time.time() + 120, 'reserve': 0, 'sequence': 0}
        row = collect(cls.records, state, root, name, spec, 'required')
        return row, gate_issue(spec, row)

    def folder(self):
        return Path(tempfile.mkdtemp(dir=self.base))

    def checkout(self):
        """A copy of the project after its second completion."""
        return Path(shutil.copytree(self.project, self.folder() / 'project'))

    def judged(self, source, *edits):
        """The same bytes read by the project's receipt validator and by the maintenance reader. None is a refusal."""
        batch = copy.deepcopy(self.batches[source])
        for edit in edits:
            edit(batch)
        axis = 'formal' if source == 'reused' else source
        path = self.folder() / f'{axis}.json'
        path.write_text(json.dumps(batch), encoding='utf-8')
        try:
            native = formal_bench.load_report(path)[2]
        except ValueError:
            native = None
        try:
            reader = parse_results(axis, path)
        except ValueError:
            reader = None
        return native, reader

    def submission(self, source, *edits, decision=()):
        """A copy of a real completion. All hashes are bound to the edited reports before `decision` edits apply."""
        root = self.folder()
        shutil.copytree(self.base / source / '.work', root / '.work')
        reports = root / formal.OUTPUT
        paths = {'formal': reports / 'formal.json', 'properties': reports / 'properties.json',
                 'summary': root / formal_coverage.DEFAULT_OUTPUT}
        data = {name: formal.read(path) for name, path in paths.items()}
        for edit in edits:
            edit(data)
        for name, path in paths.items():
            path.write_text(json.dumps(data[name]), encoding='utf-8')
        done = formal.read(reports / 'completion.json')
        done.update(reports={axis: formal.file_hash(paths[axis]) for axis in ('formal', 'properties')},
                    summary_hash=formal.file_hash(paths['summary']))
        for edit in decision:
            edit(done)
        (reports / 'completion.json').write_text(json.dumps(done), encoding='utf-8')
        return root

    def completed(self, root, spec=PROPERTIES, *options):
        """Why the project's archive and the maintenance gate refuse this completion. None is acceptance."""
        try:
            formal_bench.archive(root, self.folder(), 'ledger', 'host-a')
            native = None
        except ValueError as error:
            native = str(error)
        row, issue = self.step(spec | {'command': [sys.executable, '-B', str(self.submit), *options]}, root)
        self.assertEqual(row['code'], 0)
        return native, issue

    def test_valid_receipts_give_the_same_verdicts_and_the_same_volume(self):
        partial = {'cases': 2, 'rejected': 0, 'setup_ns': 1, 'judge_ns': 1, 'sequence_limit': 3, 'max_sequence': 2,
                   'class_hits': {'duplicate': 2}, 'test_cases': {RETRY: 2},
                   'test_class_hits': {RETRY: {'duplicate': 2}}}
        children = [{'kind': 'scenario', 'id': 'late', 'duration_ns': 5, 'count': 2},
                    {'kind': 'build', 'id': 'late', 'duration_ns': 9}]
        for name, source, *edits in (
                ('fresh design', 'formal'), ('fresh implementation', 'properties'), ('reused design', 'reused'),
                ('design reused from another version', 'reused', put(*MODEL, 'run', 'source_revision', 'ledger-v0')),
                ('inputs not fully observed', 'formal', put(*MODEL, 'run', 'observed', False)),
                ('named proofs', 'formal', put(*MODEL, *WORK, {'proofs': 2, 'checked_predicates': ['Once', 'Kept'],
                                                               'bounds': 'all integers'})),
                ('limit reached', 'formal', put(*MODEL, *WORK, 'depth_limit', 2)),
                ('child measurements', 'properties', put(*ORDERS, *WORK, 'children', children)),
                ('older receipt', 'properties', drop(*FIRST, 'run', 'batch_id'), drop(*ORDERS, 'run', 'batch_id')),
                ('counterexample before all tests ran', 'properties', put(*ORDERS, 'status', 'failed'),
                 put(*ORDERS, *WORK, partial)),
                ('counterexample without test IDs', 'properties', put(*ORDERS, 'status', 'failed'),
                 put(*ORDERS, *WORK, partial), drop(*ORDERS, 'test_ids')),
                ('time limit', 'properties', put(*ORDERS, 'status', 'not_run'), put(*ORDERS, 'reason', 'timeout'),
                 put(*ORDERS, 'executed', 0), drop(*ORDERS, *WORK))):
            with self.subTest(name):
                native, reader = self.judged(source, *edits)
                self.assertIsNotNone(native)
                self.assertIsNotNone(reader)
                self.assertEqual(reader['cases'], {check: VERDICTS[item['status']] for check, item in native.items()})
                self.assertEqual(reader['reused'], source == 'reused')
                for check, item in native.items():
                    expected, work = workload_volume(item['run'].get('workload', {})), dict(reader['workload'][check])
                    self.assertEqual(work.pop('collected'), item['collected'])
                    self.assertCountEqual(work.pop('test_ids', []), item.get('test_ids', []))
                    if 'children' in work:
                        work['children'] = frozenset((child['kind'], child['id'], child.get('count'))
                                                     for child in work['children'])
                    if 'checked_predicates' in expected:
                        expected['checked_predicates'] = sorted(expected['checked_predicates'])
                    self.assertEqual(work, expected)

    def test_a_check_whose_missing_tests_were_all_skipped_is_not_broken(self):
        native, reader = self.judged(
            'properties', put(*FIRST, 'status', 'not_run'), put(*FIRST, 'reason', 'skipped'),
            put(*FIRST, 'executed', 0), put(*FIRST, 'skipped', 1),
            lambda batch: batch['properties']['ledger/first'].pop('test_ns', None))
        self.assertEqual(native['ledger/first']['status'], 'not_run')
        self.assertEqual(reader['cases']['ledger/first'], 'skipped')

    def test_a_failed_check_names_the_violation_that_the_project_recorded(self):
        for source, check, replay, violation in (
                ('formal', MODEL, 'Invariant CountedOnce is violated.\nState 1: <Initial predicate>',
                 'Invariant CountedOnce is violated.'),
                ('properties', ORDERS, 'go test ./...\nm::TestA: keys=[0, 0]', 'm::TestA: keys=[0, 0]'),
                ('properties', ORDERS, 'test_bad.py::Broken.test_violation\nAssertionError: 1 != 2', 'AssertionError: 1 != 2'),
                ('formal', MODEL, 'python check.py', None), ('properties', ORDERS, 'python check.py', None)):
            with self.subTest(source=source, replay=replay):
                native, reader = self.judged(source, put(*check, 'status', 'failed'), put(*check, 'replay', replay))
                self.assertEqual(native[check[1]]['replay'], replay)
                self.assertEqual(reader['cases'][check[1]], 'failed')
                self.assertEqual(reader.get('violations', {}), {check[1]: violation} if violation else {})

    def refused(self, source, **cases):
        for name, edits in cases.items():
            native, reader = self.judged(source, *edits)
            for side, accepted in (('project', native), ('maintenance', reader)):
                with self.subTest(name, source=source, side=side):
                    self.assertIsNone(accepted)

    def test_impossible_measurements_are_refused_by_both(self):
        def orders(*change):
            return put(*ORDERS, *WORK, *change)

        def model(*change):
            return put(*MODEL, *WORK, *change)

        split = drop(*ORDERS, *WORK, 'test_class_hits')  # Leaves one reason to refuse, not two.
        self.refused(
            'properties',
            text_count=[orders('cases', '29')],
            no_judgment=[put(*ORDERS, *WORK, {'cases': 0})],
            test_without_judgment=[split, orders('test_cases', {EACH: 29, RETRY: 0})],
            lost_cases=[split, orders('test_cases', {EACH: 26, RETRY: 2})],
            judgments_of_unnamed_tests=[drop(*ORDERS, 'test_ids')],
            more_hits_than_cases=[split, orders('class_hits', {'duplicate': 30})],
            hits_without_cases=[put(*ORDERS, *WORK, {'class_hits': {'duplicate': 1}})],
            hits_disagree_by_test=[orders('test_class_hits', {EACH: {'duplicate': 20}, RETRY: {'duplicate': 2}})],
            more_hits_than_the_test_judged=[orders('test_class_hits', {EACH: {'duplicate': 20},
                                                                       RETRY: {'duplicate': 3}})],
            beyond_the_sequence_limit=[orders('max_sequence', 4)],
            no_children=[orders('children', [])],
            unknown_child=[orders('children', [{'kind': 'setup', 'id': 'db', 'duration_ns': 1}])],
            repeated_child=[orders('children', [{'kind': 'scenario', 'id': 'late', 'duration_ns': 1, 'count': count}
                                                for count in (1, 2)])],
            skipped_test_in_a_pass=[put(*ORDERS, 'executed', 1), put(*ORDERS, 'skipped', 1)],
            fewer_ids_than_tests=[put(*ORDERS, 'test_ids', [EACH])])
        self.refused(
            'formal',
            no_state=[put(*MODEL, *WORK, {'states': 0})],
            more_hits_than_states=[model('state_hits', {'recorded': 5})],
            beyond_the_depth_limit=[model('depth_limit', 1)],
            rejections_without_cases=[model('rejected', 0)],
            proof_without_its_name=[put(*MODEL, *WORK, {'proofs': 1, 'checked_predicates': []})],
            name_without_a_proof_or_state=[put(*MODEL, *WORK, {'depth': 2, 'checked_predicates': ['CountedOnce']})],
            number_as_bounds=[model('bounds', 2)])

    def test_evidence_of_another_run_scope_or_selection_is_refused_by_both(self):
        self.refused(
            'properties',
            earlier_result=[put(*FIRST, 'run', 'origin', 'previous')],
            another_run=[put(*FIRST, 'run', 'id', 'other'), put(*FIRST, 'run', 'batch_id', 'other')],
            another_batch=[put(*FIRST, 'run', 'batch_id', 'other')],
            partly_labelled_batch=[drop(*FIRST, 'run', 'batch_id')],
            another_revision=[put(*FIRST, 'run', 'revision', 'ledger-v0')],
            extended_result_in_a_basic_batch=[put(*FIRST, 'run', 'scope', 'properties-extended')],
            reused_implementation=[put(*FIRST, 'run', 'origin', 'reused'), put('metrics', 'executed', 1),
                                   put('metrics', 'reused', 1)],
            unknown_inventory=[drop('inventory_hash')],
            no_selection=[drop('selection')],
            unknown_selection=[put('selection', 'mode', 'everything')],
            no_groups=[put('selection', 'groups', [])],
            design_group=[put('selection', 'groups', ['verify-ledger'])],
            excluded_from_all=[put('metrics', 'excluded', 1)],
            another_total=[put('metrics', 'executed', 3)])
        self.refused(
            'formal',
            implementation_scope=[put(*MODEL, 'run', 'scope', 'properties')],
            implementation_batch=[put(*MODEL, 'run', 'batch_id', 'other')],
            source_of_a_fresh_run=[put(*MODEL, 'run', 'source_revision', 'ledger-v0')])
        self.refused(
            'reused',
            unobserved_inputs=[put(*MODEL, 'run', 'observed', False)],
            reused_failure=[put(*MODEL, 'status', 'failed')],
            own_revision_as_source=[put(*MODEL, 'run', 'source_revision', 'ledger-v1')])

    def test_a_partial_run_is_a_measurement_for_the_project_but_never_a_result_for_maintenance(self):
        self.enterContext(chdir(self.checkout()))
        required = formal.property_owners({'ledger/first', 'ledger/orders'})

        def complete(batch):
            return formal_coverage.merge_results([batch], batch['revision'], batch['inventory_hash'],
                                                 required_properties=required)

        whole = formal.read(formal.OUTPUT / 'properties.json')
        self.assertEqual(complete(whole)['properties'], whole['properties'])
        fixed = Path('tests/properties/fixed/test_first.py')
        for name, edit, axis, *argv in (
                ('one subsystem', '', 'properties', '--scope', 'properties', '--subsystem', 'ledger'),
                ('nothing changed', '', 'properties', '--scope', 'properties', '--changed'),
                ('one change', '# edited\n', 'properties', '--scope', 'properties', '--changed'),
                ('one design', '', 'formal', '--subsystem', 'ledger')):
            fixed.write_text(fixed.read_text(encoding='utf-8') + edit, encoding='utf-8')
            output = StringIO()
            with redirect_stdout(output), redirect_stderr(output):
                code = formal.main(argv)
            self.assertEqual(code, 0, output.getvalue())
            path = formal.OUTPUT / f'{axis}.json'
            with self.subTest(name):
                self.assertEqual(formal_bench.load_report(path)[0], axis)
                with self.assertRaises(ValueError):  # The project does not accept it as a whole run either.
                    if axis == 'formal':
                        formal_bench.measured_run(path)
                    else:
                        complete(formal.read(path))
                with self.assertRaises(ValueError):
                    parse_results(axis, path)

    def test_an_extended_run_can_be_measured_but_cannot_complete_a_step(self):
        labels = [edit for check in (FIRST, ORDERS) for edit in (
            put(*check, 'run', 'scope', 'properties-extended'), drop(*check, 'run', 'batch_id'))]
        native, reader = self.judged('properties', *labels, put('selection', 'groups', [
            'properties-extended/fixed', 'properties-extended/ledger']))
        self.assertIsNone(native)
        self.assertEqual(reader['cases'], {'ledger/first': 'passed', 'ledger/orders': 'passed'})
        self.assertIsNotNone(self.uncompleted(reader))

    def uncompleted(self, reader):
        """The gate's answer for a step that declares no completion although the project adopted an inventory."""
        row = {'code': 0, 'interruption': None, 'inventory_hash': self.batches['properties']['inventory_hash']} | reader
        return gate_issue(PROPERTIES | {'completion': False}, row)

    def test_a_valid_receipt_without_the_adopted_decision_completes_nothing(self):
        native, reader = self.judged('properties')
        self.assertIsNotNone(native)
        self.assertIn('completion', self.uncompleted(reader))

    def test_real_completions_are_accepted_with_and_without_design_reuse(self):
        for source in ('fresh', 'reused'):
            for spec in (PROPERTIES, FORMAL):
                with self.subTest(source=source, kind=spec['kind']):
                    self.assertEqual(self.completed(self.submission(source), spec), (None, None))

    def test_a_completion_that_does_not_cover_its_evidence_is_refused_by_both(self):
        digest = '0' * 64
        cases = {
            'inventory of another catalog': [put('properties', 'inventory_hash', digest)],
            'revision of another catalog': [put('properties', 'revision', 'ledger-v0')],
            'partial selection': [put('properties', 'selection', 'mode', 'changed')],
            'check missing from the aggregate': [drop('summary', 'properties', 'results', 'ledger/first')],
            'failed check': recorded('ledger/first', 'status', 'failed'),
            'reused implementation': [*recorded('ledger/first', 'run', 'origin', 'reused'),
                                      put('properties', 'metrics', 'executed', 1),
                                      put('properties', 'metrics', 'reused', 1)]}
        decisions = {
            'another receipt': put('reports', 'properties', digest), 'missing axis': drop('reports', 'formal'),
            'another aggregate': put('summary_hash', digest), 'no attempt': put('attempt', '')}
        submissions = [(name, self.submission('fresh', *edits)) for name, edits in cases.items()]
        submissions += [(name, self.submission('fresh', decision=[edit])) for name, edit in decisions.items()]
        # The content is equal, but these are not the bytes that the project judged.
        for path in (formal.OUTPUT / 'properties.json', formal_coverage.DEFAULT_OUTPUT):
            root = self.submission('fresh')
            (root / path).write_bytes((root / path).read_bytes() + b' ')
            submissions.append((f'rewritten {path.name}', root))
        root = self.submission('fresh')
        (root / formal_coverage.DEFAULT_OUTPUT).unlink()
        submissions.append(('no aggregate', root))
        for name, root in submissions:
            native, issue = self.completed(root)
            for side, problem in (('project', native), ('maintenance', issue)):
                with self.subTest(name, side=side):
                    self.assertIsNotNone(problem)

    def test_maintenance_also_needs_the_execution_to_belong_to_its_own_command(self):
        # The project may archive an earlier decision at any time.
        native, issue = self.completed(self.submission('fresh'), PROPERTIES, '--keep-time')
        self.assertIsNone(native)
        self.assertIsNotNone(issue)
        # It also accepts a pass that `go test` took from its cache, because the tool checked the inputs.
        cached = recorded('ledger/first', 'tool_observations', {'go_test_cached': 1, 'go_test_ran': 0})
        native, issue = self.completed(self.submission('fresh', *cached))
        self.assertIsNone(native)
        self.assertIn('재사용', issue)

    def test_an_aggregate_of_earlier_receipts_is_current_for_the_project_only_until_an_input_changes(self):
        root = self.checkout()
        spec = PROPERTIES | {'command': [sys.executable, '-B', str(SCRIPTS / 'formal_coverage.py'), '--complete']}
        # Nothing is executed here, so maintenance has no direct evidence even while the project accepts it.
        for change, code in (('', 0), ('\n# edited after the run\n', 2)):
            with (root / 'ledger.py').open('a', encoding='utf-8') as product:
                product.write(change)
            with self.subTest(code=code):
                row, issue = self.step(spec, root)
                self.assertEqual(row['code'], code)
                self.assertIsNotNone(issue)

    def test_a_defect_or_an_unmet_policy_leaves_no_completion_for_either_side(self):
        for name, old, new, status in (
                ('ledger.py', 'self._keys.add(key)', 'pass', 'failed'),
                ('formal-coverage.json', '"cases": 20', '"cases": 1000', 'not_run')):
            with self.subTest(name):
                root = self.checkout()
                text = (root / name).read_text(encoding='utf-8')
                self.assertEqual(text.count(old), 1)
                (root / name).write_text(text.replace(old, new), encoding='utf-8', newline='\n')
                row, issue = self.step(PROPERTIES, root)
                receipt = formal.read(root / PROPERTIES['result'])
                self.assertEqual(receipt['properties']['ledger/orders']['status'], status)
                self.assertEqual(row['cases'], {'ledger/first': 'passed', 'ledger/orders': VERDICTS[status]})
                self.assertFalse((root / formal.OUTPUT / 'completion.json').exists())
                self.assertNotEqual(row['code'], 0)
                self.assertIsNotNone(issue)


class ReportContractTest(unittest.TestCase):
    """Only the start of the tool is replaced: both sides read the bytes that it would have written."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name).resolve()
        env = {key: value for key, value in os.environ.items() if not key.startswith('FORMAL_')}
        self.enterContext(patch.dict(os.environ, env | {
            'FORMAL_RESULT': str(self.folder / 'result.json'), 'FORMAL_CHECK_ID': 'ledger/native',
            'FORMAL_COLLECT_IDS': '1'}, clear=True))

    def judged(self, mode, raw, *, code=1):
        """The result of the project's adapter and of the maintenance reader. None is a refusal."""
        def execute(argv, env, on_line=None):
            if on_line:
                for line in raw.splitlines():
                    on_line(line)
            else:
                Path(argv[-1]).write_text(raw, encoding='utf-8')
            return code

        command = ['go', 'test', './...'] if mode == 'go' else ['tool', '{report}']
        with (patch.object(formal_native, 'execute', execute), redirect_stderr(StringIO()),
              redirect_stdout(TextIOWrapper(BytesIO(), encoding='utf-8'))):
            formal_native.main([mode, '--', *command])
        native = formal.read(self.folder / 'result.json')
        validate_counts(native, 'ledger/native')
        path = self.folder / 'report'
        path.write_text(raw, encoding='utf-8')
        try:
            reader = parse_results(mode, path)
        except ValueError:
            reader = None
        return native, reader

    def agree(self, mode, reports):
        for name, (expected, raw) in reports.items():
            with self.subTest(name, mode=mode):
                native, reader = self.judged(mode, raw, code=int(expected != 'passed'))
                statuses = set(reader['cases'].values()) if reader else set()
                verdict = ('failed' if 'failed' in statuses else 'passed' if statuses == {'passed'} else 'not_run')
                self.assertEqual((native['status'], verdict), (expected, expected))
                # An error is never offered as a counterexample.
                failed = {test for test, status in reader['cases'].items() if status == 'failed'} if reader else set()
                self.assertLessEqual((reader or {}).get('violations', {}).keys(), failed)

    def test_junit_failures_errors_and_mixed_evidence_get_the_same_verdict(self):
        def case(name, body=''):
            return f'<testcase classname="shop.Cart" name="{name}">{body}</testcase>'

        def suite(*cases, **fields):
            attributes = ''.join(f' {name}="{value}"' for name, value in fields.items())
            return f'<testsuite name="shop"{attributes}>{"".join(cases)}</testsuite>'

        failure, error = '<failure message="1 != 2"/>', '<error message="no database"/>'
        self.agree('junit', {
            'pass': ('passed', suite(case('adds'), case('pays'), tests=2)),
            'failure': ('failed', suite(case('adds'), case('pays', failure), tests=2, failures=1)),
            'error': ('not_run', suite(case('adds'), case('pays', error), tests=2, errors=1)),
            'failure and error in one test': ('not_run', suite(case('pays', failure + error), tests=1)),
            'failure beside the error of another test': ('failed', suite(case('adds', error), case('pays', failure))),
            'teardown error after a failure': ('failed', suite(case('pays', failure), case('pays', error))),
            'error of the suite': ('not_run', suite(case('adds'), error, tests=1, errors=1)),
            'failure of the suite': ('not_run', suite(case('adds'), failure, tests=1, failures=1)),
            'failing todo': ('not_run', suite(case('later', failure + '<skipped type="todo"/>'))),
            'skipped': ('not_run', suite(case('adds'), case('later', '<skipped/>'))),
            'expected failure': ('not_run', suite(case('known', '<skipped type="pytest.xfail"/>'))),
            'missing test': ('not_run', suite(case('adds'), tests=2)),
            'no test': ('not_run', suite()),
            'truncated': ('not_run', suite(case('pays', failure))[:-5])})

    def test_go_declared_violations_and_crashes_get_the_same_verdict(self):
        run, failed, package = ('run', 'TestA'), ('fail', 'TestA'), ('fail',)
        declared = 'attr', 'TestA', {'Key': 'formal.violation', 'Value': 'keys=[0, 0]'}
        panic = [('output', 'TestB', {'Output': text}) for text in ('panic: nil map\n', 'goroutine 9 [running]:\n')]
        reports = {
            'pass': ('passed', go_events(run, ('pass', 'TestA'), ('pass',))),
            'declared violation': ('failed', go_events(run, declared, failed, package)),
            'violation of a subtest': ('failed', go_events(
                run, ('run', 'TestA/x'), (declared[0], 'TestA/x', declared[2]), ('fail', 'TestA/x'), failed, package)),
            'violation beside a panic': ('failed', go_events(
                run, declared, failed, ('run', 'TestB'), *panic, ('fail', 'TestB'), package)),
            'panic': ('not_run', go_events(('run', 'TestB'), *panic, ('fail', 'TestB'), package)),
            'exit inside a test': ('not_run', go_events(run, package)),
            'build': ('not_run', '{"Action": "build-fail", "ImportPath": "m"}\n'
                      + go_events(('start',), ('fail', {'FailedBuild': 'm'}))),
            'skipped': ('not_run', go_events(run, ('skip', 'TestA'), ('pass',))),
            'violation of a passing test': ('not_run', go_events(run, declared, ('pass', 'TestA'), ('pass',)))}
        self.agree('go', reports)
        native, reader = self.judged('go', reports['declared violation'][1])
        self.assertEqual(reader['violations'], {'m::TestA': 'keys=[0, 0]'})
        self.assertIn('m::TestA: keys=[0, 0]', native['replay'])

    def test_a_failed_test_has_the_id_that_a_mutation_record_names(self):
        # `failed_id` must be one of the `test_ids` that the normal run of the same check collected.
        reports = {
            'junit': ('<testsuite><testcase classname="shop.Cart" name="adds"/>'
                      '<testcase classname="shop.Cart" name="pays">{}</testcase></testsuite>', '', '<failure/>'),
            'go': (go_events(('run', 'TestA'), ('pass', 'TestA'), ('run', 'TestB'), ('VERDICT', 'TestB'), ('VERDICT',)),
                   'pass', 'fail')}
        for mode, (raw, passed, failed) in reports.items():
            with self.subTest(mode):
                place = '{}' if mode == 'junit' else 'VERDICT'
                native, reader = self.judged(mode, raw.replace(place, passed), code=0)
                self.assertCountEqual(native['test_ids'], reader['cases'])
                _, reader = self.judged(mode, raw.replace(place, failed))
                failures = [test for test, status in reader['cases'].items() if status == 'failed']
                self.assertEqual(len(failures), 1)
                self.assertIn(failures[0], native['test_ids'])

    def test_maintenance_also_reports_what_the_adapter_cannot_use(self):
        # The adapter has no verdict for a retry, which it takes for a pass.
        native, reader = self.judged('junit', '<testsuite><testcase name="sync"><flakyFailure/></testcase></testsuite>',
                                     code=0)
        self.assertEqual((native['status'], reader['cases']), ('passed', {'sync': 'flaky'}))
        # The adapter takes every <failure> for a violation. Maintenance wants to see what was violated, and says that
        # a failed hook or class gave no verdict.
        for name, failure, expected in (
                ('pays', '<failure type="java.lang.IllegalStateException" message="no database"/>', ('failed', {})),
                ('pays', '<failure message="negative balance"/>', ('failed', {})),
                ('pays', '<failure type="AssertionError" message="negative balance"/>',
                 ('failed', {'pays': 'negative balance'})),
                ('pays', '<failure type="hookFailed" message="failed running beforeEach hook"/>', ('error', {})),
                ('initializationError', '<failure type="java.lang.IllegalStateException"/>', ('error', {}))):
            with self.subTest(failure):
                native, reader = self.judged(
                    'junit', f'<testsuite><testcase name="{name}">{failure}</testcase></testsuite>')
                self.assertEqual(native['status'], 'failed')
                self.assertEqual((reader['cases'][name], reader.get('violations', {})), expected)
        # A property has to declare its violation. An ordinary Go test only calls t.Error.
        native, reader = self.judged('go', go_events(
            ('run', 'TestA'), ('output', 'TestA', {'Output': '    a_test.go:3: got 1 want 2\n', 'OutputType': 'error'}),
            ('fail', 'TestA'), ('fail',)))
        self.assertEqual(native['status'], 'not_run')
        self.assertEqual((reader['cases'], reader['violations']),
                         ({'m::TestA': 'failed'}, {'m::TestA': 'got 1 want 2'}))

    def test_the_reader_works_without_the_project(self):
        skill = Path(sys.modules['readers'].__file__).resolve()
        shutil.copyfile(skill, self.folder / 'readers.py')
        report = self.folder / 'report'
        report.write_text('<testsuite><testcase name="pays" time="0.5"><failure message="1 != 2"/></testcase>'
                          '<testcase name="store"><error/></testcase></testsuite>', encoding='utf-8')
        code = ('import json, sys; sys.path.insert(0, "."); from readers import parse_results; '
                'print(json.dumps([parse_results("junit", "report"), '
                '[getattr(module, "__file__", None) or "" for module in list(sys.modules.values())]]))')
        proc = subprocess.run([sys.executable, '-I', '-B', '-c', code], cwd=self.folder, check=True,
                              capture_output=True, text=True, encoding='utf-8')
        result, files = json.loads(proc.stdout)
        self.assertEqual(result, parse_results('junit', report))
        self.assertEqual(result['cases'], {'pays': 'failed', 'store': 'error'})
        self.assertEqual([file for file in files if Path(file).parent in (SCRIPTS, skill.parent)], [])


if __name__ == '__main__':
    unittest.main()
