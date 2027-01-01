# /// script
# requires-python = ">=3.11"
# ///
"""Record real commands with formal_ci.py and read the records back."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().with_name('formal_ci.py')
# Stands in for a deployment test: it appends one row where the wrapped command is told to.
FIXTURE = '''import json, os
steps = [{'step': 'fixture', 'command': ['go', 'test'], 'duration_ms': 5.0, 'exit_code': 0},
         {'step': 'adapter-regression', 'duration_ms': 7.5}]
with open(os.environ['FORMAL_CI_FIXTURES'], 'a', encoding='utf-8') as stream:
    stream.write(json.dumps({'test': 'x', 'language': 'go', 'steps': steps}) + '\\n')
'''


class CiRecordTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith(('GIT_', 'GITHUB_', 'FORMAL_CI_'))}
        self.env.update(PYTHONUTF8='1', FORMAL_CI_JOB_ID='job-1', FORMAL_CI_LEG='leg-a')

    def cli(self, *args, **env):
        return subprocess.run([sys.executable, '-B', str(SCRIPT), *args], cwd=self.root, env=self.env | env,
                              capture_output=True, encoding='utf-8', errors='replace', timeout=120)

    def record(self, name, *options, code='pass', **env):
        proc = self.cli('run', name, *options, '--', sys.executable, '-c', code, **env)
        return proc, json.loads((self.root / f'.work/reports/ci/{name}.json').read_text(encoding='utf-8'))

    def report(self, *args):
        proc = self.cli('report', '.work/reports', *args)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout)

    def test_command_runs_once_and_keeps_its_exit_code(self):
        code = "open('count', 'a').write('x'); print('out'); raise SystemExit(3)"
        proc, record = self.record('release', '--kind', 'release', code=code)
        self.assertEqual((proc.returncode, proc.stdout.strip()), (3, 'out'), proc.stderr)
        self.assertEqual((self.root / 'count').read_text(), 'x')
        self.assertEqual((record['status'], record['exit_code'], record['ci']['job_id'], record['ci']['leg']),
                         ('failed', 3, 'job-1', 'leg-a'))
        self.assertGreater(record['duration_ms'], 0)

    def test_missing_command_is_not_run(self):
        proc = self.cli('run', 'build', '--kind', 'release', '--', 'no-such-build-tool')
        record = json.loads((self.root / '.work/reports/ci/build.json').read_text(encoding='utf-8'))
        self.assertEqual((proc.returncode, record['status']), (2, 'not_run'))

    def test_secrets_are_not_recorded(self):
        secret = 'abc123-very-secret'
        proc = self.cli('run', 'release', '--kind', 'release', '--', sys.executable, '-c', 'pass',
                        f'--password={secret}', DEPLOY_TOKEN=secret)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        text = (self.root / '.work/reports/ci/release.json').read_text(encoding='utf-8')
        self.assertNotIn(secret, text)
        self.assertIn('--password=***', text)

    def test_language_is_required_exactly_for_full_builds(self):
        for options in (('--kind', 'full-build'), ('--kind', 'release', '--language', 'go')):
            self.assertEqual(self.cli('run', 'x', *options, '--', sys.executable, '-c', 'pass').returncode, 2)
        self.assertFalse((self.root / '.work').exists())

    def test_report_separates_builds_fixtures_and_missing_measurements(self):
        self.record('release', '--kind', 'release', code=FIXTURE)
        # A second attempt of the same name replaces the rows instead of adding them again.
        self.record('release', '--kind', 'release', code=FIXTURE)
        self.record('rust', '--kind', 'full-build', '--language', 'rust', '--cache', 'cold',
                    code='raise SystemExit(1)')
        (self.root / '.work/reports/other.json').write_text('{"receipt": true}', encoding='utf-8')
        leg, = self.report('--languages', 'java')['legs']
        self.assertEqual(sorted(run['kind'] for run in leg['runs']), ['full-build', 'release'])
        languages = leg['languages']
        self.assertEqual(languages['java'], {'full_build': 'missing', 'fixture_commands': 'missing',
                                             'adapter_regressions': 'missing'})
        self.assertEqual(languages['go']['full_build'], 'missing')
        self.assertEqual(languages['go']['fixture_commands'], {'count': 1, 'duration_ms': 5.0, 'complete': True})
        self.assertEqual(languages['go']['adapter_regressions'],
                         {'count': 1, 'duration_ms': 7.5, 'complete': True})
        build, = languages['rust']['full_build']
        self.assertEqual((build['status'], build['cache']), ('failed', 'cold'))

    def test_legs_stay_apart_and_damage_is_reported(self):
        self.record('release', '--kind', 'release', code=FIXTURE + 'raise SystemExit(1)')
        self.record('extended', '--kind', 'verification', FORMAL_CI_LEG='leg-b', FORMAL_CI_JOB_ID='job-2')
        with open(self.root / '.work/reports/ci/release.fixtures.jsonl', 'a', encoding='utf-8') as stream:
            stream.write('{"test": "cut')
        result = self.report()
        legs = {leg['leg']: leg for leg in result['legs']}
        self.assertEqual(sorted(legs), ['leg-a', 'leg-b'])
        self.assertFalse(legs['leg-a']['languages']['go']['fixture_commands']['complete'])
        self.assertEqual(legs['leg-b']['languages']['go']['fixture_commands'], 'missing')
        self.assertEqual([Path(path).name for path in result['unreadable']], ['release.fixtures.jsonl'])


if __name__ == '__main__':
    unittest.main()
