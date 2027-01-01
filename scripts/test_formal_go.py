# /// script
# requires-python = ">=3.11"
# dependencies = ["jsonschema==4.25.1"]
# ///
"""Deploy the runner with the Go examples, one module and a workspace of two, into fresh projects and
run the real `go test -json`.

Needs git and Go 1.25+. The examples pin pgregory.net/rapid in go.mod and go.sum; Go downloads it into the
module cache if absent. A missing tool fails; nothing is skipped.
"""

import re
import subprocess
import unittest

from test_formal_tools import DeploymentCase, NATIVE, SCRIPTS, tool


COMMAND = ['python', 'scripts/formal_native.py', 'go', '--', 'go', 'test', './...']
MANIFEST = 'tests/properties/manifest.json'
TEST = 'example/ledger::TestAcceptsEachKeyOnce'
# A proven violation in a subtest next to an unrelated panic in the same package.
MIXED = '''package ledger

import "testing"

func TestNested(t *testing.T) {
	t.Run("sub", func(t *testing.T) {
		t.Attr("formal.violation", "nested=1")
		t.Error("violation")
	})
}

func TestPanics(t *testing.T) { panic("broken fixture") }
'''


class GoDeployment(DeploymentCase):
    def setUp(self):
        super().setUp()
        caches = subprocess.run([tool('go'), 'env', 'GOCACHE', 'GOMODCACHE'], capture_output=True, text=True,
                                check=True).stdout.splitlines()
        # GOENV is unreachable for the runner; pass the caches and keep this machine's flags out.
        self.env.update(GOCACHE=caches[0], GOMODCACHE=caches[1], GOFLAGS='', GOTOOLCHAIN='local', GOWORK='')
        self.copy(SCRIPTS / 'formal_native.py', 'scripts/formal_native.py')


class GoTest(GoDeployment):
    def setUp(self):
        super().setUp()
        names = ('go.mod', 'go.sum', 'ledger.go', 'ledger_test.go', 'metering_test.go')
        for name in names:
            self.copy(NATIVE / 'go' / name, name)
        self.register(
            'properties', COMMAND, ['scripts/formal_native.py', 'scripts/formal_contract.py', *names],
            {'kind': 'generated', 'test_ids': [TEST],
             'required_test_classes': {TEST: {'duplicate': 10, 'retry': 5}}},
            env=['GOCACHE', 'GOMODCACHE', 'GOFLAGS', 'GOTOOLCHAIN'], tools=['go'], minimums={'cases': 50})

    def not_run(self, reason):
        item, log = self.verify('not_run')
        self.assertIn(reason, item['reason'])
        return item, log

    def test_property_verdicts(self):
        self.command([tool('go'), 'test', '-count=1', './...'])
        item, _ = self.verify('passed')
        stats = self.judged(item, TEST, limit=8)
        self.assertEqual(stats['cases'], 100)
        self.assertIn('generation_ns', stats)  # rapid draws inside the case; coarse clocks may read 0.

        # The key is never remembered, so a repeated request is accepted again.
        undo = self.mutate('ledger.go', 'l.keys[key] = true', 'l.keys[key] = false')
        item, log = self.verify('failed')
        self.assertRegex(item['replay'], TEST + r': seed=41 minimal=\[(\d) \1\]')
        # Shrinking and replay run the property again, but only the original cases count.
        passed = int(re.search(r'\[rapid\] failed after (\d+) tests', log)[1])
        self.assertEqual(item['run']['workload']['cases'], passed + 1)
        self.assertFalse((self.root / 'testdata').exists(), 'rapid wrote a fail file into the product tree')
        undo()

    def test_errors_are_not_counterexamples(self):
        undo = self.mutate('ledger.go', 'return &Ledger{keys: map[int]bool{}}', 'return &Ledger{}')
        item, log = self.not_run('단언 위반으로 확인할 수 없는 실패 1개')
        self.assertIn('assignment to entry in nil map', log)
        undo()

        undo = self.mutate('ledger.go', 'return true', 'return maybe')
        _, log = self.not_run('빌드 실패: example/ledger')
        self.assertIn('undefined: maybe', log)
        undo()

        # A recorded violation must fail its test; otherwise the two records contradict each other.
        # The file sorts after ledger_test.go, so the property runs before these tests.
        self.write('zz_test.go', 'package ledger\n\nimport "testing"\n\n'
                                 'func TestSilent(t *testing.T) { t.Attr("formal.violation", "x") }\n')
        self.not_run('위반 근거와 실패 판정이 일치하지 않는 테스트: example/ledger::TestSilent')

        self.write('zz_test.go', 'package ledger\n\nimport "testing"\n\n'
                                 'func TestEmpty(t *testing.T) { t.Attr("formal.violation", ""); t.Fail() }\n')
        self.not_run('위반 근거와 실패 판정이 일치하지 않는 테스트: example/ledger::TestEmpty')

        # An error elsewhere keeps the proven violation, and the parent of the subtest adds no error.
        self.write('zz_test.go', MIXED)
        item, _ = self.verify('failed')
        self.assertIn('테스트 1개 실패; 단언 위반으로 확인할 수 없는 실패 1개', item['reason'])
        self.assertIn('example/ledger::TestNested/sub: nested=1', item['replay'])

    def test_missing_checks(self):
        undo = self.mutate('ledger_test.go', 'runs  = 100', 'runs  = 0')
        item, _ = self.not_run('실제 판정 0건')
        self.assertEqual(item['run']['workload']['cases'], 0)
        undo()

        # go test passes, but no sequence is long enough to repeat a key.
        undo = self.mutate('ledger_test.go', 'limit = 8', 'limit = 1')
        self.not_run(f'test_class_hits.{TEST}.duplicate')
        undo()

        undo = self.mutate('ledger_test.go', 'meter := ', 't.Skip("later")\n\tmeter := ')
        self.not_run('건너뛰거나 제외된 테스트 1개')
        undo()

        undo = self.mutate('ledger_test.go', 'func TestAcceptsEachKeyOnce(', 'func TestRenamed(')
        self.verify('not_run')
        undo()

        undo = self.mutate(MANIFEST, '"./..."', '"-run=TestNone", "./..."')
        self.not_run('go 모드에서 쓸 수 없는 옵션: run')
        undo()

        undo = self.mutate(MANIFEST, '"./..."', '"./...", "-args", "-test.list=."')
        self.not_run('go 모드에서 쓸 수 없는 옵션: args')
        undo()

        # A filter from the environment cannot remove tests: the adapter's own flags override it.
        self.env['GOFLAGS'] = '-run=TestNone'
        item, _ = self.verify('passed')
        self.assertEqual(item['run']['workload']['cases'], 100)


class GoWorkspaceTest(GoDeployment):
    """`go test work` over two modules; the service module imports the ledger module."""

    def test_modules_share_one_verdict(self):
        workspace = NATIVE / 'go-workspace'
        own = ('go.work', 'service/go.mod', 'service/go.sum', 'service/refund.go', 'service/refund_test.go')
        for name in own:
            self.copy(workspace / name, name)
        shared = ('go.mod', 'go.sum', 'ledger.go', 'ledger_test.go', 'metering_test.go')
        for name in shared:
            self.copy(NATIVE / 'go' / name, f'ledger/{name}')
        meter = (NATIVE / 'go/metering_test.go').read_text(encoding='utf-8')
        self.write('service/metering_test.go', meter.replace('package ledger\n', 'package service\n'))
        tests = [TEST, 'example/service::TestRefundsEachOrderOnce']
        self.register(
            'properties', ['python', 'scripts/formal_native.py', 'go', '--', 'go', 'test', 'work'],
            ['scripts/formal_native.py', 'scripts/formal_contract.py', *own, 'service/metering_test.go',
             *(f'ledger/{name}' for name in shared)],
            {'kind': 'generated', 'test_ids': tests,
             'required_test_classes': {test: {'duplicate': 10, 'retry': 5} for test in tests}},
            env=['GOCACHE', 'GOMODCACHE', 'GOFLAGS', 'GOTOOLCHAIN'], tools=['go'], minimums={'cases': 50})
        self.command([tool('go'), 'test', '-count=1', 'work'])

        item, _ = self.verify('passed')
        workload = item['run']['workload']
        self.assertEqual(sorted(item['test_ids']), tests)
        self.assertEqual(workload['test_cases'], dict.fromkeys(tests, 100))
        self.assertIn('generation_ns', workload)  # Both workers measured their draws.

        # A defect in the dependency is a counterexample of the module that imports it.
        undo = self.mutate('ledger/ledger.go', 'l.keys[key] = true', 'l.keys[key] = false')
        item, _ = self.verify('failed')
        self.assertRegex(item['replay'], tests[1] + r': seed=41 minimal=\[(\d) \1\]')
        self.assertEqual([path.as_posix() for path in self.root.rglob('*')
                          if path.name in ('testdata', 'go.work.sum')], [])
        undo()

        undo = self.mutate('ledger/ledger.go', 'return &Ledger{keys: map[int]bool{}}', 'return &Ledger{}')
        item, log = self.verify('not_run')
        self.assertIn('단언 위반으로 확인할 수 없는 실패 2개', item['reason'])
        self.assertIn('assignment to entry in nil map', log)
        undo()

        undo = self.mutate('ledger/ledger.go', 'return true', 'return maybe')
        item, log = self.verify('not_run')
        self.assertIn('빌드 실패: example/ledger', item['reason'])
        self.assertIn('빌드 실패: example/service', item['reason'])
        self.assertIn('undefined: maybe', log)
        undo()

        # go test succeeds without the dropped module, but its test is missing from the evidence.
        self.mutate('go.work', '\t./service\n', '')
        item, _ = self.verify('not_run')
        self.assertIn('시험 ID 불일치', item['reason'])
        self.assertEqual(item['collected'], 1)


if __name__ == '__main__':
    unittest.main()
