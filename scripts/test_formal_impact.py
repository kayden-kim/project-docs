# /// script
# requires-python = ">=3.11"
# dependencies = ["jsonschema==4.25.1", "markdown-it-py==4.0.0", "mdurl==0.1.2"]
# ///
"""formal_impact against a small temporary Git project with shared inputs and changed links."""

from contextlib import chdir, redirect_stderr, redirect_stdout
from copy import deepcopy
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True
import formal
import formal_impact
from test_formal_workspace import ci_checkout


ROOT = Path(__file__).resolve().parents[1]
ORDERS = '.agents/skills/verify-orders'
PAYMENTS = '.agents/skills/verify-payments'
INDEPENDENT = 'tests/formal/orders'
MAIN = 'tests/properties/orders/manifest.json'
EXTRA = 'tests/properties/orders/extended.json'
SPEC = '''| 항목 | 값 |
| --- | --- |
| 상태 | Accepted |

| 시나리오 ID | 요구사항 ID | 기대 결과 |
| --- | --- | --- |
| SCN-1 | FR-1 | 환불 한 번 |
| SCN-2 | FR-1 | 응답 유실 재시도 |
| SCN-3 | FR-2 | 결제 한 번 |
'''
ONE, TWO, THREE = (f'orders.md:SCN-{number}' for number in (1, 2, 3))
CATALOG = {
    'revision': 'r2',
    'check_policy': {
        'orders/model': {'kind': 'model', 'required_predicates': ['RefundOnce']},
        'pay/model': {'kind': 'model'},
        'orders/prop': {'kind': 'test', 'test_ids': ['Refund.test_once']},
    },
    'mutations': {'skip-check': {'axis': 'design', 'target': 'refund', 'check': 'orders/model',
                                 'description': '중복 확인 제거', 'expected': 'RefundOnce'}},
    'protection': {'rules': ['refund'], 'scenarios': [], 'mutations': ['skip-check']},
    'rules': [
        {'id': 'refund', 'source': 'orders:cancel', 'description': '환불은 한 번', 'coverage': 'direct',
         'scenarios': [ONE, TWO], 'checks': ['orders/model'],
         'properties': {'coverage': 'direct', 'checks': ['orders/prop']},
         'boundaries': [{'id': 'lost-reply', 'description': '응답 유실', 'coverage': 'direct',
                         'checks': ['orders/model'],
                         'properties': {'coverage': 'none', 'note': '아직 생성하지 않음'}}]},
        {'id': 'charge', 'source': 'orders:charge', 'description': '결제는 한 번', 'coverage': 'direct',
         'scenarios': [THREE], 'checks': ['pay/model'],
         'properties': {'coverage': 'none', 'note': '시험 없음'}},
    ],
}


class ImpactTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.enterContext(chdir(directory.name))
        env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
        self.enterContext(patch.dict(os.environ, env, clear=True))
        subprocess.run(['git', 'init', '-q'], check=True)
        self.put(formal.MANIFEST_SCHEMA, (ROOT / formal.MANIFEST_SCHEMA).read_bytes())
        self.put('formal-coverage.json', CATALOG)
        self.put('docs/specs/orders.md', SPEC)
        for name in ('src/shared.py', 'src/orders.py', 'src/other.py', 'README.md',
                     'tests/properties/orders/test_refund.py', 'tests/properties/orders/corpus/case.json'):
            self.put(name, '{}')
        self.manifest(f'{ORDERS}/manifest.json', ['src/shared.py', 'src/orders.py'],
                      {'orders/model': ['model', '--token=SECRET-VALUE'], 'orders/stale': ['stale']})
        self.put(f'{ORDERS}/check.tla', 'model')
        self.put(f'{ORDERS}/coverage.json', {'covers': [
            {'path': 'src/orders.py', 'symbols': ['cancel'], 'checks': ['RefundOnce']},
            {'path': 'src/other.py', 'checks': ['orders/stale']},
            {'path': 'src/shared.py', 'checks': ['renamed-check']}]})
        self.manifest(f'{PAYMENTS}/manifest.json', ['src/shared.py'], {'pay/model': ['pay']})
        self.manifest(MAIN, ['src/orders.py', 'tests/properties/orders/test_refund.py'], {'orders/prop': ['unit']})
        self.manifest(EXTRA, ['tests/properties/orders/corpus'], {'orders/prop': ['unit', '--extended']})

    def put(self, name, value):
        path = Path(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(value, bytes):
            path.write_bytes(value)
        else:
            path.write_text(value if isinstance(value, str) else json.dumps(value), encoding='utf-8')

    def manifest(self, name, inputs, commands):
        self.put(name, {'schema_version': 1, 'inputs': inputs, 'commands': commands})

    def run_query(self, *args, expected=0):
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = formal_impact.main(args)
        self.assertEqual(code, expected, err.getvalue())
        return out.getvalue() if code == 0 else err.getvalue()

    def impact(self, *args):
        return json.loads(self.run_query(*args, '--json'))

    def gaps(self, result, code):
        return [item['id'] for item in result['gaps'] if item['gap'] == code]

    def files(self):
        return {path.as_posix(): path.read_bytes() for path in Path('.').rglob('*')
                if path.is_file() and path.parts[0] != '.git'}

    def test_shared_paths_select_every_owner_and_extension_inputs_stay_separate(self):
        shared = self.impact('--path', 'src\\shared.py')
        self.assertEqual(set(shared['checks']), {'orders/model', 'orders/stale', 'pay/model'})
        self.assertEqual(set(shared['manifests']), {f'{ORDERS}/manifest.json', f'{PAYMENTS}/manifest.json'})
        self.assertEqual(set(shared['rules']), {'refund', 'refund/lost-reply', 'charge'})
        self.assertEqual(self.gaps(shared, 'unlinked_check'), ['orders/stale'])
        self.assertEqual(self.gaps(shared, 'no_coverage_record'), ['verify-payments'])

        code = self.impact('--path', 'src/orders.py')
        self.assertEqual(set(code['checks']), {'orders/model', 'orders/stale', 'orders/prop'})
        self.assertEqual(code['checks']['orders/prop']['manifests'], [EXTRA, MAIN])

        # Only the extension reads the corpus, so the model checks stay out.
        corpus = self.impact('--path', 'tests/properties/orders/corpus/case.json')
        self.assertEqual(set(corpus['checks']), {'orders/prop'})
        self.assertEqual(corpus['manifests'][EXTRA]['tier'], 'extended')
        self.assertIn('src/orders.py', corpus['manifests'][EXTRA]['inputs'])

        both = self.impact('--path', 'src/shared.py', '--path', 'tests/properties/orders/corpus')
        self.assertEqual(set(both['checks']), {'orders/model', 'orders/stale', 'pay/model', 'orders/prop'})

    def test_rule_lists_boundaries_locations_and_never_copies_commands(self):
        result = self.impact('--rule', 'refund')
        self.assertEqual(set(result['rules']), {'refund', 'refund/lost-reply'})
        self.assertEqual(result['rules']['refund/lost-reply']['scenarios'], [ONE, TWO])
        self.assertEqual(result['rules']['refund/lost-reply']['bindings'], {'orders/model': ['RefundOnce']})
        self.assertEqual(set(result['checks']), {'orders/model', 'orders/prop'})
        self.assertEqual(result['checks']['orders/prop']['test_ids'], ['Refund.test_once'])
        self.assertEqual(result['specs'], ['docs/specs/orders.md'])
        self.assertIn(f'{ORDERS}/check.tla', result['manifests'][f'{ORDERS}/manifest.json']['inputs'])
        # The entry that names only another check is excluded; an unknown name cannot be excluded.
        self.assertEqual([(row['path'], row['match']) for row in result['implementation_locations']],
                         [('src/orders.py', 'check'), ('src/shared.py', 'unresolved')])
        self.assertEqual(result['protection']['rules'], {'refund': 'current'})
        self.assertEqual(result['protection']['mutations'], {'skip-check': 'current'})
        self.assertEqual(self.gaps(result, 'no_implementation_check'), ['refund/lost-reply'])

        boundary = self.impact('--rule', 'refund/lost-reply')
        self.assertEqual(set(boundary['rules']), {'refund/lost-reply'})
        self.assertEqual(set(boundary['checks']), {'orders/model'})
        self.assertEqual(set(self.impact('--scenario', THREE)['checks']), {'pay/model'})
        self.assertEqual(set(self.impact('--check', 'pay/model')['rules']), {'charge'})
        text = self.run_query('--rule', 'refund')
        self.assertIn(f'코드 대조 기록: {ORDERS}/coverage.json', text)
        self.assertIn('just properties → .work/reports/formal/properties.json', text)
        for output in (json.dumps(result), text):
            self.assertNotIn('SECRET-VALUE', output)

    def test_body_changes_with_stable_ids_reach_protected_rules_and_unchanged_observations(self):
        self.put(f'{ORDERS}/coverage.json', {'covers': [
            {'path': 'src/orders.py', 'checks': ['RefundOnce'], 'role': 'caller'},
            {'path': 'src/other.py', 'checks': ['RefundOnce'], 'role': 'observation'}]})
        subprocess.run(['git', 'add', '.'], check=True)
        before = ci_checkout(Path.cwd(), os.environ.copy())['commit']
        self.assertEqual(self.impact('--since', before)['review_candidates'], {})
        source = 'tests/properties/orders/test_refund.py'
        self.put(source, 'expected = 2\n')
        result = self.impact('--since', before)
        self.assertEqual(result['review_candidates'], {
            'orders/prop': {'axis': 'implementation', 'rules': ['refund'], 'paths': [source]}})
        self.assertEqual([(item['path'], item['role']) for item in result['implementation_locations']],
                         [('src/orders.py', 'caller'), ('src/other.py', 'observation')])
        self.assertIn('최종 관찰 지점 src/other.py', self.run_query('--path', source))
        self.assertIn('orders/model', self.impact('--path', 'src/other.py')['checks'])
        model = f'{ORDERS}/check.tla'
        Path(model).unlink()
        self.put(f'{PAYMENTS}/added.tla', 'unprotected')
        self.put('README.md', 'unrelated')
        subprocess.run(['git', 'add', model], check=True)
        changes = self.impact('--since', before)['review_candidates']
        self.assertEqual(set(changes), {'orders/prop', 'orders/model'})
        self.assertEqual(changes['orders/model'], {'axis': 'design', 'rules': ['refund'], 'paths': [model]})
        self.assertIn('생성기·기대값', self.run_query('--since', before))
        self.assertIn('--since', self.run_query('--since', 'HEAD', expected=2))

    def test_since_lists_unchanged_callers_without_selecting_their_checks(self):
        source = 'def cancel_order(order):\n    return {}\n'
        caller = 'from orders import cancel_order\ncancel_order(1)\n'
        self.put('src/orders.py', source.format('order'))
        self.put('src/other.py', caller)
        self.put('src/handler.py', caller)
        self.put('src/unrelated.py', 'def archive_order():\n    return 1\n')
        self.put('src/archiver.py', 'from unrelated import archive_order\narchive_order()\n')
        # An unchanged caller that another manifest reads must not select that manifest's check.
        self.manifest(f'{PAYMENTS}/manifest.json', ['src/handler.py'], {'pay/model': ['pay']})
        subprocess.run(['git', 'add', '.'], check=True)
        before = ci_checkout(Path.cwd(), os.environ.copy())['commit']
        self.put('src/orders.py', source.format('None'))
        self.put('src/unrelated.py', 'def archive_order():\n    return 2\n')

        result = self.impact('--since', before)
        reference = [{'name': 'cancel_order', 'source': 'src/orders.py'}]
        self.assertEqual(result['caller_candidates'], [
            {'path': 'src/handler.py', 'declared': False, 'references': reference},
            {'path': 'src/other.py', 'declared': True, 'references': reference}])
        self.assertNotIn('pay/model', result['checks'])
        self.assertIn('src/handler.py [대응에 없음]: cancel_order (src/orders.py)',
                      self.run_query('--since', before))
        self.assertEqual(self.impact('--path', 'src/orders.py')['caller_candidates'], [])

    def test_impact_distinguishes_a_dropped_repeat_floor_from_removing_protection(self):
        old = deepcopy(CATALOG)
        old['mutations']['skip-check']['min_rounds'] = 3
        self.put('previous.json', old)
        args = ('--baseline', 'previous.json')
        row = self.impact(*args)['mutations']['skip-check']
        self.assertEqual((row['former']['min_rounds'], row['min_rounds']), (3, 1))
        self.assertIn('최소 회차 3 → 1', self.run_query(*args))

        current = deepcopy(CATALOG)
        current['protection']['mutations'] = []
        self.put('formal-coverage.json', current)
        self.assertIn('최소 회차 3 → 없음', self.run_query(*args))

    def test_baseline_keeps_removed_moved_and_unprotected_links(self):
        old = deepcopy(CATALOG)
        old['revision'] = 'r1'
        refund = old['rules'][0]
        refund['description'] = '이전 설명'
        refund['checks'] = ['orders/model', 'orders/old', 'pay/model']
        old['rules'].append({'id': 'legacy', 'source': 'orders:legacy', 'description': '삭제된 규칙',
                             'coverage': 'direct', 'scenarios': ['orders.md:SCN-9'], 'checks': ['legacy/model']})
        old['check_policy'].update({'orders/old': {'kind': 'model'}, 'legacy/model': {'kind': 'proof'}})
        old['mutations']['old-mutant'] = dict(old['mutations']['skip-check'], check='orders/old')
        old['protection'] = {'rules': ['refund'], 'scenarios': [THREE], 'mutations': ['skip-check', 'old-mutant']}
        self.put('previous.json', old)

        result = self.impact('--baseline', 'previous.json')
        found = {(item['kind'], item.get('section'), item['id']): item['change'] for item in result['changes']}
        self.assertEqual(found['rule', None, 'refund'], 'changed')
        self.assertEqual(found['rule', None, 'refund/lost-reply'], 'inherited')
        self.assertEqual(found['rule', None, 'legacy'], 'removed')
        self.assertEqual(found['protection', 'scenarios', THREE], 'removed')
        self.assertEqual(found['mutation', None, 'old-mutant'], 'removed')
        self.assertEqual(result['rules']['legacy']['state'], 'removed')
        self.assertEqual(result['rules']['legacy']['former_checks']['design'], ['legacy/model'])
        self.assertEqual(result['rules']['refund']['former_checks']['design'], ['orders/old', 'pay/model'])
        self.assertEqual(result['checks']['orders/old']['state'], 'removed')
        self.assertEqual(result['checks']['orders/old']['former_rules'], ['refund'])
        self.assertEqual(result['checks']['pay/model']['rules'], ['charge'])
        self.assertEqual(result['checks']['pay/model']['former_rules'], ['refund'])
        self.assertEqual(result['scenarios']['orders.md:SCN-9']['state'], 'former')
        self.assertEqual(self.gaps(result, 'unadopted_scenario'), ['orders.md:SCN-9'])
        self.assertEqual(result['protection']['scenarios'], {THREE: 'removed'})
        self.assertEqual(result['protection']['mutations']['old-mutant'], 'removed')

        # A former link is reachable by its old ID, and an unchanged catalog selects nothing explicitly.
        self.assertIn('legacy', self.impact('--rule', 'legacy', '--baseline', 'previous.json')['rules'])
        same = self.impact('--baseline', 'formal-coverage.json')
        self.assertEqual((same['changes'], same['rules'], same['checks']), ([], {}, {}))

    def test_maintenance_recreates_only_the_selected_axes_and_never_lists_outputs_as_sources(self):
        design = self.impact('--check', 'pay/model')['maintenance']
        self.assertEqual([(row['refresh'], row['paths']) for row in design['generated']], [
            ('just formal', ['.work/reports/formal/formal.json', '.work/reports/formal/verify-payments/last.json']),
            ('just formal-coverage --current', ['.work/reports/formal-coverage/summary.json'])])
        self.assertEqual(design['review'], {'catalog': ['formal-coverage.json'], 'specs': ['docs/specs/orders.md'],
                                            'code_maps': [], 'inputs': ['src/shared.py']})
        self.assertEqual(design['manifests'], {
            f'{PAYMENTS}/manifest.json': f'just formal-manifest {PAYMENTS}/manifest.json --check'})

        # The same check runs in the basic and extended suites; their manifests are not ordinary inputs.
        result = self.impact('--path', 'tests/properties/orders/corpus')
        plan = result['maintenance']
        self.assertEqual({row['scope']: row['paths'][1:] for row in plan['generated']}, {
            'properties': ['.work/reports/formal/properties/orders/last.json'],
            'properties-extended': ['.work/reports/formal/properties-extended/orders/last.json'],
            'coverage': []})
        self.assertEqual(set(plan['manifests']), {MAIN, EXTRA})
        self.assertEqual(plan['review']['inputs'], [
            'src/orders.py', 'tests/properties/orders/corpus', 'tests/properties/orders/test_refund.py'])

        # A previous catalog that a manifest happens to read is still not something to edit.
        self.put('previous.json', dict(CATALOG, revision='r1', minimums={'orders/model': {'depth_limit': 1}}))
        self.manifest(f'{PAYMENTS}/manifest.json', ['src/shared.py', 'previous.json'], {'pay/model': ['pay']})
        # The manifest schema forbids .work inputs, but an old code map may still reference generated logs.
        outputs = ['.work/reports/formal/formal.json', '.work/reports/formal/verify-orders/1.log']
        self.put(f'{ORDERS}/coverage.json', {'covers': [{'path': name} for name in outputs]})
        previous = str(Path('previous.json').resolve())
        result = self.impact('--baseline', previous, '--check', 'pay/model')
        self.assertEqual([item['path'] for item in result['implementation_locations']], outputs)
        changed = result['maintenance']['review']
        self.assertNotIn('previous.json', changed['inputs'])
        self.assertFalse(any(name.startswith('.work/reports/') for name in changed['inputs']))
        self.assertEqual(changed['code_maps'], [f'{ORDERS}/coverage.json'])

        for args in (('--baseline', 'formal-coverage.json'), ('--path', 'README.md')):
            with self.subTest(args=args):
                empty = self.impact(*args)['maintenance']
                self.assertEqual(empty, {'review': {'catalog': [], 'specs': [], 'code_maps': [], 'inputs': []},
                                         'manifests': {}, 'generated': []})
                self.assertIn('검토·재생성 대상이 없습니다', self.run_query(*args))

    def test_review_only_change_keeps_the_protected_rule_and_its_checks_visible(self):
        self.put('previous.json', CATALOG)
        self.put('formal-coverage.json', dict(CATALOG, rule_reviews={'refund': {
            'change_hash': '1' * 64, 'design': {'orders/model': '재시도 전이 대조'},
            'properties': {'orders/prop': '중복 요청 사례 대조'}}}))
        result = self.impact('--baseline', 'previous.json')
        self.assertEqual(result['changes'], [{'kind': 'review', 'id': 'refund', 'change': 'added'}])
        self.assertEqual(set(result['rules']), {'refund', 'refund/lost-reply'})
        self.assertEqual(set(result['checks']), {'orders/model', 'orders/prop'})
        self.assertEqual(result['maintenance']['review']['catalog'], ['formal-coverage.json'])

    def test_scenario_review_changes_select_linked_rules_and_their_checks(self):
        old = deepcopy(CATALOG)
        old['protection']['scenarios'] = [THREE]
        self.put('previous.json', old)
        self.put('formal-coverage.json', dict(old, scenario_reviews={THREE: {
            'change_hash': '1' * 64, 'tests': {'approve': '결제 시각 대조'}}}))
        result = self.impact('--baseline', 'previous.json')
        self.assertEqual(result['changes'], [{'kind': 'scenario_review', 'id': THREE, 'change': 'added'}])
        self.assertEqual(set(result['rules']), {'charge'})
        self.assertEqual(set(result['checks']), {'pay/model'})

    def test_independent_and_skill_owned_models_share_stable_group_ids(self):
        shutil.move(ORDERS, INDEPENDENT)
        # A guidance-only skill beside an independent model is not a second asset.
        self.put(f'{ORDERS}/SKILL.md', 'guidance')
        result = self.impact('--path', 'src/shared.py')
        self.assertEqual(set(result['manifests']), {f'{INDEPENDENT}/manifest.json', f'{PAYMENTS}/manifest.json'})
        self.assertEqual({row['skill'] for row in result['implementation_locations']}, {'verify-orders'})
        self.assertEqual(self.gaps(result, 'no_coverage_record'), ['verify-payments'])
        plan = result['maintenance']
        self.assertEqual(plan['review']['code_maps'], [f'{INDEPENDENT}/coverage.json'])
        self.assertEqual(plan['manifests'][f'{INDEPENDENT}/manifest.json'],
                         f'just formal-manifest {INDEPENDENT}/manifest.json --check')
        self.assertEqual(plan['generated'][0]['paths'], [
            '.work/reports/formal/formal.json', '.work/reports/formal/verify-orders/last.json',
            '.work/reports/formal/verify-payments/last.json'])

        # Model files are inputs without being declared, and an unlinked check is still a design check.
        model = self.impact('--path', f'{INDEPENDENT}/check.tla')
        self.assertEqual(set(model['checks']), {'orders/model', 'orders/stale'})
        self.assertEqual(model['checks']['orders/stale']['axis'], 'design')
        # The other location is not an alias for this one.
        self.run_query('--path', f'{ORDERS}/check.tla', expected=2)

    def test_since_keeps_moved_and_removed_model_files_with_their_group(self):
        self.put(f'{ORDERS}/helper.tla', 'helper')
        subprocess.run(['git', 'add', '.'], check=True)
        before = ci_checkout(Path.cwd(), os.environ.copy())['commit']
        Path(INDEPENDENT).parent.mkdir(parents=True)
        subprocess.run(['git', 'mv', ORDERS, INDEPENDENT], check=True)
        subprocess.run(['git', 'rm', '-q', '-f', f'{INDEPENDENT}/helper.tla'], check=True)
        result = self.impact('--since', before)
        self.assertEqual(self.gaps(result, 'unowned_path'), [])
        self.assertNotIn('pay/model', result['checks'])
        paths = result['review_candidates']['orders/model']['paths']
        self.assertLessEqual({f'{ORDERS}/check.tla', f'{INDEPENDENT}/check.tla', f'{ORDERS}/helper.tla'},
                             set(paths))

    def test_since_does_not_search_callers_of_model_code(self):
        shutil.move(ORDERS, INDEPENDENT)
        self.put(f'{INDEPENDENT}/model.py', 'def transition_order():\n    return 1\n')
        self.put('src/other.py', 'from model import transition_order\ntransition_order()\n')
        subprocess.run(['git', 'add', '.'], check=True)
        before = ci_checkout(Path.cwd(), os.environ.copy())['commit']
        self.put(f'{INDEPENDENT}/model.py', 'def transition_order():\n    return 2\n')
        result = self.impact('--since', before)
        self.assertEqual(result['caller_candidates'], [])
        self.assertIn('orders/model', result['checks'])

    def test_missing_ownership_stays_visible(self):
        unowned = self.impact('--path', 'README.md')
        self.assertEqual(self.gaps(unowned, 'unowned_path'), ['README.md'])
        self.assertEqual(unowned['checks'], {})

        Path('src/shared.py').unlink()
        deleted = self.impact('--path', 'src/shared.py')
        self.assertIn('pay/model', deleted['checks'])
        self.assertIn(f'{PAYMENTS}/manifest.json: src/shared.py', self.gaps(deleted, 'missing_input'))
        self.assertEqual(self.gaps(deleted, 'missing_cover_path'), ['verify-orders: src/shared.py'])

        shutil.rmtree(PAYMENTS)
        orphan = self.impact('--rule', 'charge')
        self.assertEqual(self.gaps(orphan, 'no_manifest'), ['pay/model'])
        self.assertEqual(orphan['checks']['pay/model']['manifests'], [])

    def test_execution_output_cannot_become_a_manifest_input(self):
        self.manifest(MAIN, ['.work/reports/formal/properties.json'], {'orders/prop': ['unit']})
        self.assertIn('실행 명세 v1 규격 위반', self.run_query('--rule', 'refund', expected=2))

    def test_invalid_selection_or_catalog_is_an_error_and_nothing_is_written(self):
        before = self.files()
        self.run_query('--rule', 'refund', '--path', 'docs/specs/orders.md')
        for args in ((), ('--rule', 'nope'), ('--scenario', 'orders.md:SCN-99'), ('--check', 'nope'),
                     ('--path', '../outside'), ('--path', 'src/typo.py'), ('--baseline', 'absent.json'),
                     ('--rule', 'refund', '--check', 'nope')):
            with self.subTest(args=args):
                self.assertIn('formal-impact:', self.run_query(*args, expected=2))
        self.assertEqual(self.files(), before)

        broken = deepcopy(CATALOG)
        broken['rules'][1]['scenarios'] = ['orders.md:SCN-99']
        self.put('formal-coverage.json', broken)
        self.assertIn('SCN-99', self.run_query('--rule', 'refund', expected=2))
        self.put('formal-coverage.json', CATALOG)
        self.put(f'{ORDERS}/coverage.json', {'covers': [{'path': '../outside.py'}]})
        self.assertIn('coverage.json', self.run_query('--rule', 'refund', expected=2))


if __name__ == '__main__':
    unittest.main()
