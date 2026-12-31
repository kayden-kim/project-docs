# /// script
# requires-python = ">=3.11"
# dependencies = ["jsonschema==4.25.1"]
# ///
"""Deploy the runner with the Go example into a fresh project and run the real `go test -json`.

Needs git and Go 1.25+. The example has no module dependencies, so nothing is downloaded.
A missing tool fails; nothing is skipped.
"""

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


class GoTest(DeploymentCase):
    def setUp(self):
        super().setUp()
        cache = subprocess.run([tool('go'), 'env', 'GOCACHE'], capture_output=True, text=True, check=True)
        # GOENV is unreachable for the runner; pass the cache and keep this machine's flags out.
        self.env.update(GOCACHE=cache.stdout.strip(), GOFLAGS='', GOTOOLCHAIN='local')
        self.copy(SCRIPTS / 'formal_native.py', 'scripts/formal_native.py')
        names = ('go.mod', 'ledger.go', 'ledger_test.go', 'metering_test.go')
        for name in names:
            self.copy(NATIVE / 'go' / name, name)
        self.register(
            'properties', COMMAND, ['scripts/formal_native.py', 'scripts/formal_contract.py', *names],
            {'kind': 'generated', 'test_ids': [TEST],
             'required_test_classes': {TEST: {'duplicate': 10, 'retry': 5}}},
            env=['GOCACHE', 'GOFLAGS', 'GOTOOLCHAIN'], tools=['go'], minimums={'cases': 50})

    def not_run(self, reason):
        item, log = self.verify('not_run')
        self.assertIn(reason, item['reason'])
        return item, log

    def test_property_verdicts(self):
        self.command([tool('go'), 'test', '-count=1', './...'])
        item, _ = self.verify('passed')
        self.assertEqual(self.judged(item, TEST, limit=8)['cases'], 100)

        # The key is never remembered, so a repeated request is accepted again.
        undo = self.mutate('ledger.go', 'l.keys[key] = true', 'l.keys[key] = false')
        item, _ = self.verify('failed')
        self.assertRegex(item['replay'], TEST + r': seed=41 minimal=\[(\d) \1\]')
        self.assertGreaterEqual(item['run']['workload']['cases'], 1)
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

        undo = self.mutate('ledger_test.go', 'random := ', 't.Skip("later")\n\trandom := ')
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


if __name__ == '__main__':
    unittest.main()
