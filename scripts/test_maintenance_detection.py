# /// script
# requires-python = ">=3.11"
# ///
"""Move repaired defects through later plans whose detectors gained, lost or relocated their dependencies."""

from copy import deepcopy
import json
import shutil
import sys
import unittest

sys.dont_write_bytecode = True
import test_verification_maintenance as case
import detection
from evidence import digest, read


KEY = 'one/fix'
UNIT, API = 'unit::Cart.limit', 'api::Cart.total'
DEFECT = {'src/price.py': 'broken', 'src/tax.py': 'tax', 'tools/seed.py': 'seed', 'tests/checks.py': 'checks',
          'tests/replay.py': 'replay', 'cart.json': 'cart', 'total.json': 'total'}
FIXED = DEFECT | {'src/price.py': 'fixed'}


def plan(**fields):
    suites = {name: dict(layer='unit', format='junit', command=['python', f'tests/{name}.py', '{result}'])
              for name in ('unit', 'api')}
    return dict(suites=suites, permissions=dict(tests=['tests/']), **fields)


def witness(test, source):
    return dict(test=test, input_sha=DEFECT[source],
                replay=dict(input=source, command=['python', 'tests/replay.py', '{result}', '{input}'], violation='lost'))


def guard(first=None, *tests):
    """A guard made from one repair of src/price.py, as create() freezes it."""
    first = first or plan()
    first['permissions'] |= dict(product=['src/price.py'], approval='repair')
    sources = {UNIT: 'cart.json', API: 'total.json'}
    replays = [dict(side='before', test=test, witness=witness(test, sources[test])) for test in tests or (UNIT,)]
    row = dict(change=dict(id='fix'), suites=['unit', 'api'], replays=replays)
    return detection.create(dict(id='one', plan=first), row, DEFECT, FIXED)


def legacy(item):
    return {key: value for key, value in item.items() if key != 'sources'}


def changes(item, later, files):
    """Return the candidate guard and the affected tests, or (None, []) when nothing needs another proof."""
    saved = deepcopy(item)
    found = list(detection.changes(dict(plan=later, regression_guards={KEY: item}), files))
    assert item == saved, 'only apply() may change a stored guard'
    return (found[0][1], list(found[0][2])) if found else (None, [])


def prove(item, later, files, red, origin=None):
    """Run the static half of a proof and return it. The commands run in RecheckTest."""
    found, = detection.changes(dict(plan=later, regression_guards={KEY: item}), files)
    return detection.prepare(*found, red, files, origin)


def moved(item, later, proof):
    """The state after a proof, without its command receipts."""
    found = detection._extend(KEY, later, item, ())
    found.update(origin=detection._identity(item), **proof['dependencies'],
                 fingerprints=item['fingerprints'] | proof['fingerprints'])
    return found


class DependencyTest(unittest.TestCase):
    def test_plans_that_add_no_dependency_need_no_new_proof(self):
        for item in (guard(), legacy(guard())):
            for later in (plan(), dict(suites=plan()['suites']), plan(impact={'src/': ['api']})):
                with self.subTest(sources='sources' in item, later=later):
                    self.assertEqual(changes(item, later, FIXED), (None, []))

    def test_a_helper_declared_later_is_watched_from_then_on(self):
        item = guard()
        helper = FIXED | {'helpers/rules.py': 'strict'}
        self.assertEqual(changes(item, plan(), helper)[1], [])  # Nothing says that the detector reads it.
        later = plan(verification=['helpers/'])
        self.assertEqual(changes(item, later, helper)[1], [UNIT])
        proof = prove(item, later, helper, DEFECT | {'helpers/rules.py': 'strict'})
        self.assertEqual(proof['adopted'], [])
        item = moved(item, later, proof)
        self.assertEqual(changes(item, plan(), helper)[1], [])
        for name, files in (('edited', helper | {'helpers/rules.py': 'loose'}), ('deleted', FIXED),
                            ('added', helper | {'helpers/more.py': 'new'})):
            with self.subTest(name):  # This plan no longer names the folder.
                self.assertEqual(changes(item, plan(), files)[1], [UNIT])

    def test_only_unanimous_impact_declarations_exclude_a_caller(self):
        item = guard(plan(impact={'tests/more.py': ['api'], 'tests/': ['unit', 'api']}), UNIT)
        narrow = guard(plan(impact={'tests/more.py': ['api'], 'tests/checks.py': ['unit']}), UNIT)
        edited = FIXED | {'tests/more.py': 'new'}
        self.assertEqual(changes(item, plan(impact={'tests/': ['api']}), edited)[1], [UNIT])
        self.assertEqual(changes(narrow, plan(impact={'tests/': ['api']}), edited)[1], [])
        # A caller found later counts, also when the plan does not list the file as a detector itself.
        later = plan(impact={'tests/more.py': ['api', 'unit']})
        later['permissions']['tests'] = ['tests/api.py']
        self.assertEqual(changes(narrow, later, edited)[1], [UNIT])
        # Without a declaration for a path that the plan lists, every suite may read it.
        self.assertEqual(changes(narrow, plan(), edited)[1], [UNIT])

    def test_each_test_is_affected_through_its_own_suites(self):
        item = guard(plan(impact={'tests/unit/': ['unit'], 'tests/api/': ['api']}), UNIT, API)
        later = plan(impact={'tests/unit/': ['unit'], 'tests/api/': ['api'], 'fixtures/': ['api']},
                     verification=['fixtures/'])
        self.assertEqual(changes(item, later, FIXED | {'tests/unit/a.py': 'new'})[1], [UNIT])
        self.assertEqual(changes(item, later, FIXED | {'fixtures/total.json': 'new'})[1], [API])

    def test_files_named_by_a_changed_selector_join_even_when_impact_excludes_them(self):
        item = guard()
        for arg in ('ci/unit.ini', '--config=ci/unit.ini', './ci/unit.ini', 'ci\\unit.ini', 'ci/unit.ini::Cart::limit'):
            with self.subTest(arg):
                later = plan(impact={'ci/': ['api'], 'tests/': ['unit']})
                later['suites']['unit']['command'].append(arg)
                files = FIXED | {'ci/unit.ini': 'all'}
                candidate, affected = changes(item, later, files)
                self.assertEqual(affected, [UNIT])
                proof = prove(item, later, files, DEFECT | {'ci/unit.ini': 'all'})
                self.assertIn('ci/unit.ini', proof['dependencies']['paths'])
                proven = moved(item, later, proof)
                self.assertEqual(changes(proven, later, files)[1], [])
                self.assertEqual(changes(proven, later, files | {'ci/unit.ini': 'some'})[1], [UNIT])

    def test_the_witness_stays_frozen(self):
        for files in (FIXED | {'cart.json': 'other'}, {k: v for k, v in FIXED.items() if k != 'cart.json'}):
            with self.assertRaisesRegex(ValueError, '재현 입력'):
                changes(guard(), plan(verification=['cart.json']), files)
        later = plan()
        del later['suites']['unit']
        with self.assertRaisesRegex(ValueError, '회귀 묶음 누락'):
            changes(guard(), later, FIXED)


class DefectCopyTest(unittest.TestCase):
    later = plan(verification=['helpers/'])

    def without(self, files, *names):
        return {path: sha for path, sha in files.items() if path not in names}

    def test_moved_helper_needs_its_new_place_declared_and_the_old_one_gone(self):
        item = guard()
        files = self.without(FIXED, 'tests/checks.py') | {'helpers/checks.py': 'checks'}
        red = self.without(DEFECT, 'tests/checks.py') | {'helpers/checks.py': 'checks'}
        with self.assertRaisesRegex(ValueError, '결함 버전의 제품'):
            prove(item, plan(), files, red)
        with self.assertRaisesRegex(ValueError, 'tests/checks.py'):
            prove(item, self.later, files, red | {'tests/checks.py': 'checks'})
        proof = prove(item, self.later, files, red)
        self.assertEqual(changes(moved(item, self.later, proof), plan(), files)[1], [])

    def test_changed_product_is_never_accepted_as_the_defect_version(self):
        files = FIXED | {'helpers/rules.py': 'strict'}
        for item in (guard(), legacy(guard())):
            for changed in ({'src/price.py': 'fixed'}, {'src/tax.py': 'other'}, {'src/new.py': 'extra'}):
                with self.subTest(changed=changed, sources='sources' in item), self.assertRaises(ValueError):
                    prove(item, self.later, files, DEFECT | {'helpers/rules.py': 'strict'} | changed)

    def test_an_undeclared_file_of_the_defect_becomes_a_detector_only_with_its_original(self):
        later = plan(verification=['tools/'])
        for item in (guard(), legacy(guard())):
            with self.subTest(sources='sources' in item):
                self.assertEqual(prove(item, later, FIXED, DEFECT)['adopted'], ['tools/seed.py'])
                edit = {'tools/seed.py': 'new seed', 'tools/more.py': 'more'}
                files, red = FIXED | edit, DEFECT | edit
                with self.assertRaisesRegex(ValueError, 'origin'):
                    prove(item, later, files, red)
                with self.assertRaisesRegex(ValueError, 'origin'):
                    prove(item, later, files, red, DEFECT | {'tools/seed.py': 'guess'})
                with self.assertRaises(ValueError):  # The original does not excuse another product in the copy.
                    prove(item, later, files, red | {'src/tax.py': 'other'}, DEFECT)
                proof = prove(item, later, files, red, DEFECT)
                self.assertEqual(proof['adopted'], ['tools/seed.py'])
                # The next change needs no original: the seed is a detector input now.
                edit['tools/seed.py'] = 'third seed'
                self.assertEqual(prove(moved(item, later, proof), plan(), FIXED | edit, DEFECT | edit)['adopted'], [])

    def test_moving_an_undeclared_helper_needs_the_original(self):
        later = plan(verification=['tools/'])
        files, red = (self.without(tree, 'tools/seed.py') | {'tools/new.py': 'seed'} for tree in (FIXED, DEFECT))
        with self.assertRaisesRegex(ValueError, 'origin'):
            prove(guard(), later, files, red)
        self.assertEqual(prove(guard(), later, files, red, DEFECT)['adopted'], ['tools/seed.py'])

    def test_product_paths_keep_their_role(self):
        item = guard()
        with self.assertRaisesRegex(ValueError, 'src/price.py'):
            changes(item, plan(verification=['src/price.py']), FIXED)
        with self.assertRaisesRegex(ValueError, 'src/price.py'):
            detection.inherited([{'regression_guards': {KEY: item}}], plan(verification=['src/price.py']))
        # A wider test folder leaves the product file in its role and takes the rest.
        files = FIXED | {'src/price_test.py': 'test'}
        wide = plan(verification=['src/'])
        proof = prove(item, wide, files, DEFECT | {'src/price_test.py': 'test'}, DEFECT)
        self.assertEqual(proof['adopted'], ['src/tax.py'])
        proven = moved(item, wide, proof)
        self.assertEqual(changes(proven, plan(), files | {'src/price.py': 'faster'})[1], [])
        edit = files | {'src/price_test.py': 'other'}
        with self.assertRaises(ValueError):
            prove(proven, plan(), edit, edit)

    def test_only_new_files_inside_a_product_folder_can_be_detectors(self):
        first = plan()
        first['permissions'] |= dict(product=['src/'], approval='repair')
        item = detection.create(dict(id='one', plan=first), dict(
            change=dict(id='fix'), replays=[dict(side='before', test=UNIT, witness=witness(UNIT, 'cart.json'))]),
            DEFECT, FIXED)
        fake = {'src/fake/bank.py': 'fake'}
        prove(item, plan(verification=['src/fake/']), FIXED | fake, DEFECT | fake)
        with self.assertRaisesRegex(ValueError, '제품 파일'):
            prove(item, plan(verification=['src/tax.py']), FIXED, DEFECT)

    def test_older_record_learns_the_product_role_from_the_current_plan(self):
        today = plan(verification=['helpers/'])
        today['permissions'] |= dict(product=['src/price.py', 'tests/replay.py'], approval='repair')
        candidate, _ = changes(legacy(guard()), today, FIXED | {'helpers/a.py': 'a'})
        self.assertEqual(candidate['sources'], ['src/price.py'])  # A known detector input is not turned into product.


class MergeTest(unittest.TestCase):
    def scope(self, item, folder):
        later, edit = plan(verification=[folder]), {folder + 'a.py': folder}
        return moved(item, later, prove(item, later, FIXED | edit, DEFECT | edit))

    def split(self, item, test):
        return item | {field: {test: item[field][test]} for field in ('witnesses', 'fingerprints')}

    def merge(self, *items):
        saved = deepcopy(items)
        merged = detection.inherited([{'regression_guards': {KEY: item}} for item in items])[KEY]
        self.assertEqual(items, saved)
        return merged

    def test_scopes_that_moved_apart_reunite_every_dependency_and_prove_once(self):
        item = guard(None, UNIT, API)
        left, right = self.scope(self.split(item, UNIT), 'left/'), self.scope(self.split(item, API), 'right/')
        both = {'left/a.py': 'left/', 'right/a.py': 'right/'}
        for order in ((left, right), (right, left), (left, right, left)):
            merged = self.merge(*order)
            self.assertEqual(set(merged['witnesses']), {UNIT, API})
            self.assertEqual(set(changes(merged, plan(), FIXED | both)[1]), {UNIT, API})
            proof = prove(merged, plan(), FIXED | both, DEFECT | both)
            self.assertLessEqual({'left/', 'right/', 'tests/'}, set(proof['dependencies']['paths']))
        with self.assertRaises(ValueError):
            prove(merged, plan(), FIXED | both, FIXED | both)

    def test_one_side_that_never_moved_is_the_same_defect(self):
        item = guard()
        merged = self.merge(legacy(item), self.scope(item, 'helpers/'))
        self.assertIsNone(merged['fingerprints'][UNIT])
        self.assertEqual(self.merge(item, item), item)
        with self.assertRaisesRegex(ValueError, '최초 결함 버전'):
            self.merge(item, item | dict(product=digest('another defect')))

    def test_roles_that_scopes_assigned_differently_do_not_merge(self):
        item = legacy(guard())
        today = plan()
        today['permissions'] |= dict(product=['tools/'], approval='repair')
        left = detection._extend(KEY, today, item, ())
        later = plan(verification=['tools/seed.py'])
        right = moved(item, later, prove(item, later, FIXED, DEFECT))
        with self.assertRaisesRegex(ValueError, '역할'):
            self.merge(left, right)


class RootsTest(unittest.TestCase):
    setUp = case.MaintenanceTest.setUp

    def test_original_is_optional_per_defect_and_relative_to_the_list(self):
        file = self.root / 'copies.json'
        file.write_text(json.dumps({'a/x': 'project', 'b/y': dict(red='trial', origin='project')}))
        self.assertEqual(detection.red_roots(file, ['a/x', 'b/y']), {'a/x': self.project, 'b/y': self.trial})
        self.assertEqual(detection.origin_roots(file), {'b/y': self.project})
        self.assertEqual((detection.origin_roots(None), detection.origin_roots(self.project)), ({}, {}))
        file.write_text(json.dumps({'a/x': dict(red='trial')}))
        with self.assertRaisesRegex(ValueError, 'origin'):
            detection.red_roots(file, ['a/x'])


class RecheckTest(unittest.TestCase):
    """Real commands in real copies: a helper that only the second plan knows decides what the detector sees."""
    setUp = case.MaintenanceTest.setUp
    cli = case.MaintenanceTest.cli

    def guards(self, run):
        return read(self.project / f'.work/verification-maintenance/{run}.json')['regression_guards']

    def test_later_helper_needs_both_controls_and_a_failed_proof_moves_nothing(self):
        (self.project / 'price.py').write_text('def charge(total, amount):\n    return total - amount\n')
        red = self.root / 'red'
        shutil.copytree(self.project, red)
        self.cli('start', case.PLAN)
        self.cli('before', case.REPAIR)
        self.cli('after', self.trial)
        self.cli('accept', {'floor': dict(case.REVIEW['floor'], tests=[case.LIMIT, case.DUP])})
        shutil.copyfile(self.trial / 'price.py', self.project / 'price.py')
        self.cli('finish')
        self.cli('check')

        def helper(expected, *roots):
            for root in roots:
                (root / 'rules.py').write_text(f'def holds(value):\n    return {expected}\n')
                (root / 'run.py').write_text(case.RUNNER.replace(
                    'import checks\n', 'import checks\nimport rules\nassert rules.holds(0)\n'
                    'checks.charge = lambda *args, real=checks.charge: 0 if rules.holds(real(*args)) else 1\n'))

        later = case.PLAN | dict(verification=['rules.py', 'run.py'])
        helper('True', red, self.project)  # Accepts any amount, so the suite passes on the defect too.
        self.cli('start', later, run='next')
        proven = self.guards('next')
        self.cli('finish', run='next', expected=1)
        self.cli('finish', run='next', extra=('--red', str(red)), expected=1)
        failed = read(self.out.parent / 'next/summary.json')['finals'][-1]
        self.assertEqual(failed['rechecks'][0]['runs'][0]['cases'][case.LIMIT.partition('::')[2]], 'passed')
        self.assertEqual(self.guards('next'), proven)
        self.cli('close', 'weak helper', run='next', expected=1)

        helper('value >= 0', red, self.project)
        self.cli('start', later, run='last')
        self.assertEqual(self.guards('last'), proven)
        self.cli('finish', run='last', expected=1)
        self.cli('finish', run='last', extra=('--red', str(red)))
        self.cli('check', run='last')
        final = read(self.out.parent / 'last/summary.json')['finals'][-1]
        self.assertEqual([item['run']['cases'] for item in final['rechecks'][0]['replays']],
                         [{'Cart.limit': 'failed'}, {'Cart.duplicate': 'failed'}])
        self.assertEqual([item['test'] for item in final['replays']], [case.LIMIT, case.DUP])
        # The next plan forgets the helper. The guard does not.
        self.cli('start', case.PLAN, run='after')
        helper('True', self.project)
        self.assertEqual(len(list(detection.changes(
            dict(plan=case.PLAN, regression_guards=self.guards('after')), self.files()))), 1)

    def files(self):
        from runtime import tree
        return tree(self.project)

    def test_one_invalid_proof_moves_no_guard(self):
        item = guard()
        later, edit = plan(verification=['helpers/']), {'helpers/a.py': 'a'}
        proof = prove(item, later, FIXED | edit, DEFECT | edit)
        target = item['witnesses'][UNIT]
        target['spec'] = dict(command=['replay'], format='junit', violation='lost', tests=['Cart.limit'])
        receipt = dict(suite='unit', side='red', tree=proof['tree'], code=1, interruption=None, reused=False,
                       format='junit', cases={'Cart.limit': 'failed'}, violations={'Cart.limit': 'lost'}, workload={})
        proof.update(replays=[dict(test=UNIT, witness=target, run=receipt | dict(command=['replay']))],
                     runs=[receipt | dict(command=later['suites']['unit']['command'])])
        second = deepcopy(proof) | dict(id='two/fix')
        second['runs'][0]['violations'] = {'Cart.limit': 'another assertion'}
        state = dict(id='now', plan=later, regression_guards={KEY: item, 'two/fix': deepcopy(item)})
        saved = deepcopy(state)
        with self.assertRaisesRegex(ValueError, 'two/fix'):
            detection.apply(state, dict(rechecks=[proof, second]))
        self.assertEqual(state, saved)
        detection.apply(state, dict(rechecks=[proof]))
        one, two = state['regression_guards'][KEY], state['regression_guards']['two/fix']
        self.assertNotEqual(one['fingerprints'], two['fingerprints'])
        self.assertEqual(two['fingerprints'], item['fingerprints'])
        self.assertIn('helpers/', one['paths'])
        self.assertEqual(list(key for key, *_ in detection.changes(state, FIXED | edit)), ['two/fix'])


if __name__ == '__main__':
    unittest.main()
