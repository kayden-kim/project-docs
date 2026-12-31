# /// script
# requires-python = ">=3.11"
# dependencies = ["jsonschema==4.25.1", "z3-solver==5.5.0.0"]
# ///
"""Deploy the runner with the Z3 proof example into a fresh project and run the real solver.

Needs git. A missing solver fails; nothing is skipped.
"""

import json
import os
from pathlib import Path
import runpy
import sys
import unittest

from test_formal_tools import DeploymentCase, NATIVE


PROOF = 'tests/native/idempotency_proof.py'
RULE = 'ops.choose(ops.member(key, seen), total, total + amount)'


class Z3Proof(DeploymentCase):
    def assert_counts(self, item, *, executed, proofs):
        self.assertEqual((item['collected'], item['executed'], item['run']['workload']['proofs']),
                         (3, executed, proofs))

    def refuted(self, item):
        """The claims the solver refuted, each confirmed by running the deployed rule on its model."""
        rule = runpy.run_path(str(self.root / PROOF))
        violations = json.loads(item['replay'])
        for name, values in violations.items():
            values = dict(values, seen=set(values['seen']))
            self.assertFalse(rule['claims'](**values, ops=rule['PYTHON'])[name], (name, values))
        return set(violations)

    def test_z3_proof(self):
        self.copy(NATIVE / 'idempotency_proof.py', PROOF)
        # `python` on PATH is the environment that holds the pinned solver.
        self.env['PATH'] = os.pathsep.join((str(Path(sys.executable).parent), self.env['PATH']))
        claims = ['FirstRequestCounts', 'RecordedKeyIsIgnored', 'RecordedKeyStaysRecorded']
        self.register('formal', ['python', PROOF], [PROOF], {'kind': 'proof', 'required_predicates': claims})
        item, _ = self.verify('passed')
        self.assert_counts(item, executed=3, proofs=3)
        self.assertCountEqual(item['run']['workload']['checked_predicates'], claims)

        undo = self.mutate(PROOF, "'RecordedKeyIsIgnored':", "'OtherGoal':")
        item, _ = self.verify('not_run')
        self.assert_counts(item, executed=3, proofs=3)
        self.assertIn('RecordedKeyIsIgnored', item['reason'])
        undo()

        # A retry is added again, or no request is ever added: each breaks its own claim.
        for defect, claim in (('total + amount', 'RecordedKeyIsIgnored'), ('total', 'FirstRequestCounts')):
            undo = self.mutate(PROOF, RULE, defect)
            item, _ = self.verify('failed')
            self.assert_counts(item, executed=3, proofs=2)
            self.assertEqual(self.refuted(item), {claim})
            undo()

        manifest = '.agents/skills/verify-example/manifest.json'
        command = f'"python", "{PROOF}"'
        undo = self.mutate(manifest, command, f'{command}, "--rlimit", "1"')
        item, _ = self.verify('not_run')
        self.assert_counts(item, executed=0, proofs=0)
        self.assertRegex(item['reason'], 'solver unknown: .*(canceled|resource limit)')
        self.assertNotIn('replay', item)
        undo()

        # -S leaves site-packages out, as on a machine without the solver.
        self.mutate(manifest, command, f'"python", "-S", "{PROOF}"')
        item, _ = self.verify('not_run')
        self.assertIn('z3-solver==5.5.0.0 누락', item['reason'])


if __name__ == '__main__':
    unittest.main()
