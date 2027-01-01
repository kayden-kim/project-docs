# /// script
# requires-python = ">=3.11"
# ///
"""Record real commands with formal_ci.py and read the records back."""

import json
import os
from pathlib import Path
import shutil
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

    def git(self, *args):
        subprocess.run(['git', '-c', 'user.name=ci', '-c', 'user.email=ci@example.invalid',
                        '-c', 'commit.gpgsign=false', *args],
                       cwd=self.root, env=self.env, check=True, capture_output=True, timeout=60)

    def repository(self):
        """A clean commit: runs of an unknown or changed tree are never joined."""
        self.git('init', '-q')
        (self.root / 'source').write_text('1\n', encoding='utf-8')
        self.git('add', 'source')
        self.git('commit', '-qm', 'init')

    def measure(self, name, kind, cache, *options, code='pass'):
        self.record(name, '--kind', kind, '--cache', cache, '--tools', 'git', *options, code=code)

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

    def test_tool_version_is_not_a_banner_rule(self):
        windows = os.name == 'nt'
        tool = self.root / ('builder.bat' if windows else 'builder')
        tool.write_text(('@echo off\necho.\necho -----\necho Builder 8.5\n' if windows
                         else "#!/bin/sh\necho\necho -----\necho 'Builder 8.5'\n"), encoding='utf-8')
        tool.chmod(0o755)
        _, record = self.record('build', '--kind', 'release', '--tools', str(tool))
        self.assertEqual(record['tools'], {str(tool): 'Builder 8.5'})

    def test_secrets_are_not_recorded(self):
        secret = 'abc123-very-secret'
        proc = self.cli('run', 'release', '--kind', 'release', '--', sys.executable, '-c', 'pass',
                        f'--password={secret}', DEPLOY_TOKEN=secret)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        text = (self.root / '.work/reports/ci/release.json').read_text(encoding='utf-8')
        self.assertNotIn(secret, text)
        self.assertIn('--password=***', text)

    def test_language_belongs_to_builds_and_language_checks(self):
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
        self.assertEqual(leg['languages']['java'], {'full_build': 'missing', 'verification': 'missing'})
        examples = leg['example_projects']
        self.assertEqual(examples['java'], {'fixture_commands': 'missing', 'adapter_regressions': 'missing'})
        # Example projects are template cost: they never stand in for a product build or check.
        self.assertEqual(leg['languages']['go'], {'full_build': 'missing', 'verification': 'missing'})
        self.assertEqual(examples['go']['fixture_commands'], {'count': 1, 'duration_ms': 5.0, 'complete': True})
        self.assertEqual(examples['go']['adapter_regressions'], {'count': 1, 'duration_ms': 7.5, 'complete': True})
        build, = leg['languages']['rust']['full_build']
        self.assertEqual((build['status'], build['cache']), ('failed', 'cold'))

    def test_legs_stay_apart_and_damage_is_reported(self):
        self.record('release', '--kind', 'release', code=FIXTURE + 'raise SystemExit(1)')
        self.record('extended', '--kind', 'verification', FORMAL_CI_LEG='leg-b', FORMAL_CI_JOB_ID='job-2')
        with open(self.root / '.work/reports/ci/release.fixtures.jsonl', 'a', encoding='utf-8') as stream:
            stream.write('{"test": "cut')
        (self.root / '.work/reports/ci/old.json').write_text('{"schema": "verification-ci/1"}', encoding='utf-8')
        result = self.report()
        legs = {leg['leg']: leg for leg in result['legs']}
        self.assertEqual(sorted(legs), ['leg-a', 'leg-b'])
        self.assertFalse(legs['leg-a']['example_projects']['go']['fixture_commands']['complete'])
        self.assertEqual(legs['leg-b']['example_projects']['go']['fixture_commands'], 'missing')
        self.assertEqual([Path(path).name for path in result['unreadable']], ['old.json', 'release.fixtures.jsonl'])

    def test_full_build_links_to_its_language_and_cold_pairs_with_warm(self):
        self.repository()
        build, check = "print('build')", "print('check')"
        self.measure('build-cold', 'full-build', 'cold', '--language', 'rust', code=build)
        self.measure('check-cold', 'verification', 'cold', '--language', 'rust', code=check)
        self.measure('build-warm', 'full-build', 'warm', '--language', 'rust', code=build)
        # Another part of the product: its build is not the one that the check above belongs to.
        self.measure('build-cli', 'full-build', 'cold', '--language', 'rust', '--scope', 'cli', code=build)
        result = self.report()

        links = {(link['scope'], link['cache']): link for link in result['links']}
        self.assertEqual({key: link['status'] for key, link in links.items()},
                         {(None, 'cold'): 'linked', (None, 'warm'): 'missing', ('cli', 'cold'): 'missing'})
        linked = links[None, 'cold']
        self.assertEqual(([run['name'] for run in linked['full_build']], [run['name'] for run in linked['verification']]),
                         (['build-cold'], ['check-cold']))

        pairs = {(pair['kind'], pair['scope']): pair for pair in result['cache_comparisons']}
        paired = pairs['full-build', None]
        self.assertEqual(paired['status'], 'paired')
        self.assertAlmostEqual(paired['cold_minus_warm_ms'],
                               paired['cold'][0]['duration_ms'] - paired['warm'][0]['duration_ms'], places=2)
        for key in (('verification', None), ('full-build', 'cli')):
            self.assertEqual((pairs[key]['status'], pairs[key]['warm'], pairs[key]['cold_minus_warm_ms']),
                             ('missing', 'missing', 'missing'))

    def test_uncertain_runs_are_not_compared(self):
        self.repository()
        for name, cache, code in (('twice-a', 'cold', 'pass'), ('twice-b', 'cold', 'pass'), ('twice-w', 'warm', 'pass'),
                                  ('broken-c', 'cold', 'raise SystemExit(1)'),
                                  ('broken-w', 'warm', 'raise SystemExit(1)')):
            self.measure(name, 'verification', cache, code=code)
        # No tool versions: nothing shows that both runs used the same tools.
        for cache in ('cold', 'warm'):
            self.record(f'untooled-{cache}', '--kind', 'verification', '--cache', cache, code='print()')
        (self.root / 'source').write_text('2\n', encoding='utf-8')
        for cache in ('cold', 'warm'):
            self.measure(f'dirty-{cache}', 'verification', cache, code='print(2)')
        comparisons = self.report()['cache_comparisons']
        self.assertEqual({pair['cold'][0]['name'].split('-')[0]: (pair['status'], pair['cold_minus_warm_ms'])
                          for pair in comparisons},
                         {'twice': ('ambiguous', 'missing'), 'broken': ('not_passed', 'missing'),
                          'untooled': ('unverified', 'missing'), 'dirty': ('unverified', 'missing')})

    def test_copies_count_once_and_differing_copies_not_at_all(self):
        self.record('check', '--kind', 'verification', '--language', 'go', code=FIXTURE)
        reports = self.root / '.work/reports'
        shutil.copytree(reports / 'ci', reports / 'downloaded')
        result = self.report()
        leg, = result['legs']
        self.assertEqual((len(leg['runs']), len(leg['languages']['go']['verification']),
                          leg['example_projects']['go']['fixture_commands']['count'], result['conflicts']),
                         (1, 1, 1, []))
        copy = reports / 'downloaded/check.json'
        copy.write_text(json.dumps(json.loads(copy.read_text(encoding='utf-8')) | {'duration_ms': 1}),
                        encoding='utf-8')
        result = self.report()
        self.assertEqual((result['legs'], result['links']), ([], []))
        self.assertEqual([Path(path).parent.name for path in result['conflicts'][0]['files']], ['ci', 'downloaded'])


if __name__ == '__main__':
    unittest.main()
