# /// script
# requires-python = ">=3.11"
# dependencies = ["jsonschema==4.25.1"]
# ///
"""Type-check an isolated ESM project, then exercise the actual TypeScript sources with node:test."""

import unittest

from test_formal_tools import DeploymentCase, NATIVE, SCRIPTS, tool


class TypeScriptTest(DeploymentCase):
    def test_node_typescript(self):
        node = tool('node')
        self.copy(SCRIPTS / 'formal_native.py', 'scripts/formal_native.py')
        for name in ('ledger.ts', 'ledger.test.ts'):
            self.copy(NATIVE / 'typescript' / name, name)
        self.write('.gitignore', 'node_modules/\n')
        self.write('package.json', '{"private":true,"type":"module"}')
        self.command([tool('npm'), 'install', '--prefix', str(self.root), '--save-exact', '--ignore-scripts',
                      '--no-audit', '--no-fund', 'typescript@5.9.3', '@types/node@22.19.1'])
        # Node strips types at runtime. It cannot replace a type check.
        self.command([node, 'node_modules/typescript/bin/tsc', '--noEmit', '--module', 'nodenext',
                      '--allowImportingTsExtensions', '--strict', 'ledger.test.ts'])
        self.register('properties', ['python', 'scripts/formal_native.py', 'node', '--',
                                     'node', '--test', 'ledger.test.ts'],
                      ['scripts/formal_native.py', 'scripts/formal_contract.py', 'package.json',
                       'package-lock.json', 'ledger.ts', 'ledger.test.ts'],
                      {'kind': 'generated', 'test_ids': ['ledger.test.ts::accepts each key once'],
                       'required_classes': {'duplicate': 10}}, tools=['node'], minimums={'cases': 50})
        item, _ = self.verify('passed')
        stats = self.judged(item, limit=4)
        self.assertEqual((stats['cases'], stats['class_hits']['duplicate']), (340, 276))

        undo = self.mutate('ledger.ts', 'this.recorded.add(key);', '')
        item, _ = self.verify('failed')
        self.assertIn('keys=[0,0]', item['replay'])
        undo()

        undo = self.mutate('ledger.ts', 'return true;', "throw new Error('store unavailable');")
        item, log = self.verify('not_run')
        self.assertIn('store unavailable', log)
        self.assertEqual(item['executed'], 0)
        undo()

        self.mutate('ledger.test.ts', 'const limit = 4;', 'const limit = 1;')
        item, _ = self.verify('not_run')
        self.assertEqual(item['run']['workload']['class_hits']['duplicate'], 0)
        self.assertIn('class_hits.duplicate', item['reason'])


if __name__ == '__main__':
    unittest.main()
