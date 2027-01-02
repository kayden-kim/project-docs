# /// script
# requires-python = ">=3.11"
# ///
"""Check that a change edits only permitted files and cannot skip a suite that could notice it."""

from pathlib import Path
import sys
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / '.agents/skills/verification-maintenance/scripts'))
from scope import select_suites, validate_scope


GRANT = {'tests': ['tests/', 'src/cart_test.py'], 'product': ['src/cart.py', 'src/pay/'],
         'approval': '결함 수정 승인: 담당자', 'protected': ['tests/policy.py', 'tests/golden']}
SUITES = ['unit', 'integration', 'web']


def plan(**fields):
    return {'suites': {name: {} for name in SUITES}, 'permissions': GRANT, 'coverage': {
        'total': {'tests': ['unit::total']}, 'saved': {'tests': ['integration::saved']},
        'shown': {'tests': ['web::shown']}, 'gap': {'tests': []}}} | fields


def change(*files, goal='simplify', **fields):
    return {'goal': goal, 'files': list(files)} | fields


class PermissionTest(unittest.TestCase):
    def rejected(self, *files, goal='repair', **fields):
        with self.subTest(files=files, goal=goal, fields=fields), self.assertRaises(ValueError):
            select_suites(plan(**fields), change(*files, goal=goal))

    def test_a_plan_without_permissions_is_valid_but_cannot_change_a_file(self):
        observed = plan()
        del observed['permissions']
        validate_scope(observed)
        with self.assertRaises(ValueError):
            select_suites(observed, change('tests/a.py'))

    def test_tests_are_editable_for_every_goal_and_product_files_only_in_a_repair(self):
        validate_scope(plan())
        for goal in ('speed', 'simplify', 'coverage', 'repair'):
            self.assertEqual(select_suites(plan(), change('tests/unit/a.py', 'src/cart_test.py', goal=goal)), SUITES)
        repair = change('tests/a.py', 'src/cart.py', 'src/pay/card.py', goal='repair')
        self.assertEqual(select_suites(plan(), repair), SUITES)
        for goal in ('speed', 'simplify', 'coverage'):
            self.rejected('tests/a.py', 'src/cart.py', goal=goal)
        # A file entry is not a prefix, and a folder entry ends at its own name.
        for file in ('src/cart.py.bak', 'src/payment.py', 'src/other.py', 'tests2/a.py', 'justfile'):
            self.rejected('tests/a.py', file)

    def test_protected_paths_override_both_permissions_in_any_spelling(self):
        for file in ('tests/policy.py', 'tests/Policy.PY', 'tests/golden/a.json'):
            self.rejected('tests/a.py', file)
        self.assertEqual(select_suites(plan(), change('tests/policy_extra.py')), SUITES)
        self.rejected('src/cart.py', permissions=GRANT | {'protected': ['src/']})
        # The same letter as one code point and as a letter with a combining accent.
        self.rejected('tests/caf\u00e9.py', permissions={'tests': ['tests/'], 'protected': ['tests/cafe\u0301.py']})

    def test_ci_and_adopted_documents_stay_closed_inside_a_permitted_folder(self):
        with self.assertRaises(ValueError):
            validate_scope(plan(permissions={'tests': ['packages/', '.github/actions/']}))
        wide = {'tests': ['packages/', 'docs/']}
        validate_scope(plan(permissions=wide))
        for file in ('packages/api/.github/workflows/ci.yml', 'packages/api/AGENTS.md', 'packages/Jenkinsfile',
                     'packages/api/docs/specs/pay.md', 'docs/requirements/pay.md', 'DOCS/Decisions/1.md',
                     'docs/contracts/pay.yaml', 'packages/skills/verify-pay/SKILL.md'):
            self.rejected(file, permissions=wide)
        self.assertEqual(select_suites(plan(permissions=wide), change('packages/skills/verify-pay/Pay.tla')), SUITES)

    def test_paths_that_name_another_file_or_several_files_are_rejected(self):
        for file in ('../x.py', 'tests/../src/cart.py', './tests/a.py', 'tests//a.py', '/tests/a.py', 'C:/tests/a.py',
                     'tests\\a.py', 'tests/policy.py.', 'tests/golden /a.json', 'tests/policy.py::$DATA',
                     'tests/POLICY~1.PY', 'tests/*.py', 'tests/a?.py', 'tests/', '.', ''):
            self.rejected(file)
            for field in ('tests', 'protected'):
                if file != 'tests/':
                    with self.subTest(entry=file, field=field), self.assertRaises(ValueError):
                        validate_scope(plan(permissions={'tests': ['tests/ok/']} | {field: [file]}))
        self.rejected('tests/a.py', 'tests/A.py')
        self.rejected()
        # Brackets are ordinary names in route folders. Only a protected entry could be mistaken for a pattern.
        routes = {'tests': ['app/[id]/page.test.tsx']}
        self.assertEqual(select_suites(plan(permissions=routes), change('app/[id]/page.test.tsx')), SUITES)
        with self.assertRaises(ValueError):
            validate_scope(plan(permissions=GRANT | {'protected': ['tests/[ab].py']}))

    def test_ambiguous_or_unapproved_permissions_are_rejected_before_the_run(self):
        for permissions in (None, {}, [], {'protected': ['tests/']}, {'tests': 'tests/'},
                            {'tests': ['tests/', 'tests/']}, {'tests': ['tests/'], 'products': []}, {'product': ['src/']},
                            {'product': ['src/'], 'approval': ' '}, {'tests': ['tests/'], 'approval': '승인'},
                            {'tests': ['src/'], 'product': ['src/cart.py'], 'approval': '승인'},
                            {'tests': ['src/cart_test.py'], 'product': ['SRC/'], 'approval': '승인'},
                            {'tests': ['docs/specs/']}, {'tests': ['tests/policy.py'], 'protected': ['tests/']}):
            with self.subTest(permissions=permissions), self.assertRaises(ValueError):
                validate_scope(plan(permissions=permissions))


class SelectionTest(unittest.TestCase):
    IMPACT = {'tests/unit/': ['unit'], 'tests/shared/': ['unit', 'integration'], 'tests/shared/web.py': ['web'],
              'src/cart.py': ['unit', 'integration']}

    def select(self, item, **fields):
        fields = {'impact': self.IMPACT} | fields
        validate_scope(plan(**fields))
        return select_suites(plan(**fields), item)

    def rejected(self, item, **fields):
        with self.subTest(item=item, fields=fields), self.assertRaises(ValueError):
            self.select(item, **fields)

    def test_a_subset_needs_a_declared_impact_for_every_file(self):
        self.assertEqual(self.select(change('tests/unit/a.py', suites=['unit'])), ['unit'])
        self.assertEqual(self.select(change('src/cart.py', goal='repair', suites=['integration', 'unit'])),
                         ['unit', 'integration'])
        # Without a selection, or for an undeclared path, every suite runs.
        self.assertEqual(self.select(change('tests/unit/a.py')), SUITES)
        self.assertEqual(self.select(change('tests/new.py', suites=SUITES[::-1])), SUITES)
        self.rejected(change('tests/unit/a.py', 'tests/new.py', suites=['unit']))
        with self.assertRaises(ValueError):
            select_suites(plan(), change('tests/unit/a.py', suites=['unit']))

    def test_callers_declared_for_any_matching_path_cannot_be_left_out(self):
        self.rejected(change('src/cart.py', goal='repair', suites=['unit']))
        self.rejected(change('tests/unit/a.py', 'tests/shared/a.py', suites=['unit']))
        self.rejected(change('tests/shared/web.py', suites=['web']))
        self.assertEqual(self.select(change('tests/shared/a.py', suites=['unit', 'integration'])), SUITES[:2])

    def test_every_check_that_the_change_names_has_to_run(self):
        file = 'tests/unit/a.py'
        for fields in ({'goal': 'simplify', 'reductions': {'web::shown': {'to': 'unit::total', 'reason': '같은 계산'}}},
                       {'goal': 'simplify', 'reductions': {'unit::copy': {'to': 'web::shown', 'reason': '같은 계산'}}},
                       {'goal': 'coverage', 'add': {'gap': ['unit::new', 'web::new']}},
                       {'goal': 'coverage', 'add': {'shown': ['unit::new']}},
                       {'goal': 'repair', 'replays': {'web::shown': {}}},
                       {'goal': 'repair', 'replays': {'unit::total': {'regression': 'web::shown'}}}):
            self.rejected(change(file, suites=['unit'], **fields))
            self.assertEqual(self.select(change(file, suites=['web', 'unit'], **fields)), ['unit', 'web'])

    def test_an_observation_over_several_suites_is_not_split(self):
        coverage = {'paid': {'tests': ['unit::total', 'web::shown']}, 'saved': {'tests': ['integration::saved']}}
        self.rejected(change('tests/unit/a.py', suites=['unit']), coverage=coverage)
        both = change('tests/unit/a.py', suites=['unit', 'web'])
        self.assertEqual(self.select(both, coverage=coverage), ['unit', 'web'])

    def test_unknown_or_empty_selections_and_impacts_are_rejected(self):
        for suites in ([], ['unit', 'unit'], ['api'], [*SUITES, 'api'], 'unit'):
            self.rejected(change('tests/unit/a.py', suites=suites))
        for impact in (None, {}, [], {'tests/': []}, {'tests/': 'unit'}, {'tests/': ['api']}, {'tests/*': ['unit']},
                       {'tests/': ['unit'], 'Tests/': ['web']}, {'../tests/': ['unit']}):
            with self.subTest(impact=impact), self.assertRaises(ValueError):
                validate_scope(plan(impact=impact))


if __name__ == '__main__':
    unittest.main()
