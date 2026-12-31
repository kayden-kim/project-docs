# /// script
# requires-python = ">=3.11"
# dependencies = ["jsonschema==4.25.1"]
# ///
"""Type-check an isolated ESM project, then exercise the actual TypeScript sources with node:test."""

import unittest

from test_formal_tools import DeploymentCase, SCRIPTS, tool


class TypeScriptTest(DeploymentCase):
    def test_node_typescript(self):
        node = tool('node')
        self.copy(SCRIPTS / 'formal_native.py', 'scripts/formal_native.py')
        # The TypeScript test shares the JavaScript helper, so the folders keep their layout.
        product, spec = 'tests/native/typescript/ledger.ts', 'tests/native/typescript/ledger.test.ts'
        files = [product, spec, 'tests/native/metering.mjs', 'tests/native/metering.d.mts']
        for name in files:
            self.copy(SCRIPTS.parent / name, name)
        self.write('.gitignore', 'node_modules/\n')
        self.write('package.json', '{"private":true,"type":"module"}')
        self.command([tool('npm'), 'install', '--prefix', str(self.root), '--save-exact', '--ignore-scripts',
                      '--no-audit', '--no-fund', 'typescript@5.9.3', '@types/node@22.19.1'])
        # Node strips types at runtime. It cannot replace a type check.
        self.command([node, 'node_modules/typescript/bin/tsc', '--noEmit', '--module', 'nodenext',
                      '--allowImportingTsExtensions', '--strict', spec])
        self.command([node, '--test', spec])
        test = f'{spec}::accepts each key once'
        self.register('properties', ['python', 'scripts/formal_native.py', 'node', '--', 'node', '--test', spec],
                      ['scripts/formal_native.py', 'scripts/formal_contract.py', 'package.json',
                       'package-lock.json', *files],
                      {'kind': 'generated', 'test_ids': [test],
                       'required_test_classes': {test: {'duplicate': 10, 'retry': 5}}},
                      tools=['node'], minimums={'cases': 50})
        item, _ = self.verify('passed')
        stats = self.judged(item, test, limit=4)
        self.assertEqual((stats['cases'], stats['class_hits']), (340, {'duplicate': 276, 'retry': 180}))

        undo = self.mutate(product, 'this.recorded.add(key);', '')
        item, _ = self.verify('failed')
        self.assertIn('keys=[0,0]', item['replay'])
        undo()

        undo = self.mutate(product, 'return true;', "throw new Error('store unavailable');")
        item, log = self.verify('not_run')
        self.assertIn('store unavailable', log)
        self.assertEqual(item['executed'], 0)
        undo()

        self.mutate(spec, 'const limit = 4;', 'const limit = 1;')
        item, _ = self.verify('not_run')
        self.assertEqual(item['run']['workload']['class_hits']['duplicate'], 0)
        self.assertIn(f'test_class_hits.{test}.duplicate', item['reason'])


if __name__ == '__main__':
    unittest.main()
