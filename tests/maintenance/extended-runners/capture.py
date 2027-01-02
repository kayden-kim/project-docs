# /// script
# requires-python = ">=3.11"
# dependencies = ["jsonschema==4.25.1", "hypothesis==6.179.0", "pytest==9.2.0"]
# ///
"""Run the cases beside this file with the real tools, and replace the reports and captures.json.

usage: uv run --script tests/maintenance/extended-runners/capture.py

Needs git, node, npm, JDK 11+ as `java` or JAVA, and the pinned jar of tests/native/tlc_check.py. npm takes the
packages below from its cache or registry. Everything runs in a new temporary project, and nothing is installed
outside it. This is not part of any check: test_maintenance_extended_runners.py only reads what it wrote.
"""

from contextlib import suppress
from datetime import date
import json
import os
from pathlib import Path
import platform
import re
import shutil
import socket
import subprocess
import sys
import tempfile


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
CASES = HERE.relative_to(ROOT).as_posix()
PACKAGES = ('fast-check@5.0.1', '@playwright/test@1.66.1')
COPIED = ('scripts/formal.py', 'scripts/formal_workspace.py', 'scripts/formal_contract.py', 'scripts/formal_python.py',
          'scripts/formal_native.py', 'docs/templates/formal-manifest.v1.schema.json', 'tests/native/metering.py',
          'tests/native/metering.mjs', 'tests/native/tlc_check.py')
RUNS = ('shrinks', 'replays', 'discards', 'exhausts')
MODEL = 'tests/formal/charge'
EDITS = [
    'The project folder became /work, and those of the JDK, Node.js, Python and temporary files /java, /node, /python '
    'and /tmp.',
    'These paths, and the paths below them, got forward slashes.',
    'The host name became host.',
    'Only the first two frames and the last one of a longer JavaScript stack trace were kept.',
    'Line endings became LF, and trailing spaces were removed from logs. Nothing else was changed.',
    'log_hash in a receipt is that of the log before these edits.',
]


def checks():
    """Every check of the temporary project: its command and what the runner requires of it."""
    properties, models = {}, {}
    for run in RUNS:
        file = f'{CASES}/hypothesis/checks.py'
        properties[f'hypothesis/{run}'] = (['python', 'scripts/formal_python.py', file, f'test_{run}'],
                                           {'kind': 'generated', 'test_ids': [f'WalletTest.test_{run}']})
        file = f'{CASES}/fast-check/{run}.test.mjs'
        properties[f'fast-check/{run}'] = (['python', 'scripts/formal_native.py', 'node', '--', 'node', '--test', file],
                                           {'kind': 'generated', 'test_ids': [f'{file}::{run}']})
    for name, config in (('AtMostOnce', 'Safety'), ('Completes', 'Progress')):
        command = ['python', 'tests/native/tlc_check.py', f'{MODEL}/Charge.tla', f'{MODEL}/{config}.cfg']
        models[f'charge/{name}'] = (command + (['--temporal', name] if config == 'Progress' else []),
                                    {'kind': 'model'})
    return properties, models


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8', newline='\n')


def write_json(path, data):
    write(path, json.dumps(data, ensure_ascii=False, indent=2) + '\n')


class Capture:
    def __init__(self, folder):
        self.project = folder / 'project'
        java = Path(shutil.which(os.environ.get('JAVA', 'java'))).resolve()
        self.env = dict(os.environ, JAVA=str(java), PYTHONUTF8='1', PYTHONDONTWRITEBYTECODE='1', NO_COLOR='1',
                        TEMP=str(folder), TMP=str(folder), TMPDIR=str(folder),
                        PATH=os.pathsep.join((str(Path(sys.executable).parent), os.environ['PATH'])))
        for name in ('FORCE_COLOR', 'CI', 'NODE_OPTIONS', 'JAVA_TOOL_OPTIONS'):
            self.env.pop(name, None)
        # The longest path first: the project lies in the temporary folder.
        self.names = [(self.project, '/work'), (folder, '/tmp'), (java.parent.parent, '/java'),
                      (Path(shutil.which('node')).resolve().parent, '/node'),
                      (Path(sys.prefix).resolve(), '/python'), (Path(sys.base_prefix).resolve(), '/python')]
        with suppress(ValueError):  # pytest prints a relative path when the environment is on the same drive.
            self.names.append((Path(os.path.relpath(sys.prefix, self.project)), '/python'))
        self.captures = []

    def run(self, argv, *, codes=(0,), **env):
        binary = shutil.which(argv[0], path=self.env['PATH'])
        proc = subprocess.run([binary, *argv[1:]], cwd=self.project, env={**self.env, **env}, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=300)
        output = proc.stdout.decode('utf-8', 'replace')
        if proc.returncode not in codes:
            sys.exit(f'{argv}: exit {proc.returncode}\n{output}')
        return output.strip()

    def clean(self, text):
        text = text.replace('\r\n', '\n')
        for folder, name in self.names:
            for form in {str(folder), folder.as_posix(), json.dumps(str(folder))[1:-1]}:
                # A path ends at a quote, a space or a position.
                text = re.sub(f'(?:file:///)?{re.escape(form)}' + r'''([^\s"'<>:,)]*)''',
                              lambda match: name + re.sub(r'\\+', '/', match[1]), text, flags=re.IGNORECASE)
        text = re.sub(re.escape(socket.gethostname()), 'host', text, flags=re.IGNORECASE)
        text = re.sub(r'((?:^ +at .*[^{\n]\n){2})(?:^ +at .*[^{\n]\n)+', r'\1', text, flags=re.M)
        for private in (r'(?<![A-Za-z])[A-Za-z]:\\', r'(?<![A-Za-z])[A-Za-z]:/(?!/)', re.escape(Path.home().name)):
            if found := re.search(f'.*{private}.*', text, re.IGNORECASE):
                sys.exit(f'private text is left: {found[0][:300]}')
        return text

    def keep(self, source, name):
        text = self.clean((self.project / source).read_text(encoding='utf-8'))
        if name.endswith('.log'):
            text = re.sub(r'[ \t]+$', '', text, flags=re.M)
        write(HERE / name, text.rstrip('\n') + '\n')

    def record(self, tool, commands, exit_codes, reports, **note):
        self.captures.append({'tool': tool, 'commands': commands, 'exit_codes': exit_codes, 'reports': reports, **note})


def deploy(capture):
    for name in COPIED:
        write(capture.project / name, (ROOT / name).read_text(encoding='utf-8'))
    for folder in ('hypothesis', 'fast-check', 'playwright'):
        for path in (HERE / folder).iterdir():
            if path.suffix in ('.py', '.mjs'):
                write(capture.project / CASES / folder / path.name, path.read_text(encoding='utf-8'))
    for path in (HERE / 'tlc').iterdir():
        if path.suffix in ('.tla', '.cfg'):
            write(capture.project / MODEL / path.name, path.read_text(encoding='utf-8'))
    write(capture.project / '.gitignore', 'node_modules/\n.work/\n')
    capture.run(['git', 'init', '-q'])
    capture.run(['npm', 'install', '--prefer-offline', '--save-exact', '--ignore-scripts', '--no-audit', '--no-fund',
                 *PACKAGES])
    properties, models = checks()
    linked = {'coverage': 'direct', 'checks': list(properties)}
    source = {'source': 'example', 'scenarios': ['example.md:SCN-1']}
    write_json(capture.project / 'formal-coverage.json', {
        'revision': 'extended-runners-v1',
        'rules': [{'id': 'balance', **source, 'description': 'A balance never becomes negative.', 'coverage': 'none',
                   'note': 'No design model.', 'properties': linked},
                  {'id': 'charge', **source, 'description': 'A job is charged once and completes.',
                   'coverage': 'direct', 'checks': list(models)}],
        'check_policy': {name: policy for name, (_, policy) in (properties | models).items()}, 'minimums': {}})
    inputs = ['package.json', 'package-lock.json', 'scripts', 'tests/native', f'{CASES}/hypothesis',
              f'{CASES}/fast-check']
    for folder, selected, inputs, env in (
            ('tests/properties', properties, inputs, []),
            (MODEL, models, ['tests/native/tlc_check.py'], ['JAVA', 'TLA2TOOLS'])):
        write_json(capture.project / folder / 'manifest.json', {
            'schema_version': 1, 'inputs': inputs, 'env': env, 'tools': [],
            'commands': {name: command for name, (command, _) in selected.items()}})


def receipts(capture):
    """Batches of the repository's own runner. It exits with 2 when a check has no verdict, and 1 for a violation."""
    python, node = platform.python_version(), capture.run(['node', '--version'])
    properties, models = checks()
    for scope, code, selected, tool in (
            ('properties', 2, properties, f'Hypothesis 6.179.0 on Python {python}, fast-check 5.0.1 on Node.js {node}'),
            ('formal', 1, models, 'TLC 1.7.4')):
        command = ['python', 'scripts/formal.py', '--scope', scope]
        output, receipt = capture.run(command, codes=(code,)), f'.work/reports/formal/{scope}.json'
        if not (capture.project / receipt).is_file():  # The runner also ends with 2 when it cannot start.
            sys.exit(output)
        capture.keep(receipt, f'{scope}.json')
        logs = []
        if scope == 'formal':  # The adapter is checked against the output that it read.
            data = json.loads((capture.project / receipt).read_text(encoding='utf-8'))
            for name, item in data['results'].items():
                logs.append(f'tlc/{name.partition("/")[2]}.log')
                capture.keep(item['evidence'], logs[-1])
        capture.record(tool, [' '.join(command)], [code], [f'{scope}.json', *logs],
                       checks={name: ' '.join(argv) for name, (argv, _) in selected.items()})


def junit(capture):
    capture.run(['python', '-m', 'pytest', '-p', 'no:cacheprovider', f'{CASES}/hypothesis/checks.py',
                 '--junitxml=report.xml'], codes=(1,))
    capture.keep('report.xml', 'hypothesis/report.xml')
    capture.record(f'pytest 9.2.0, Hypothesis 6.179.0 on Python {platform.python_version()}',
                   [f'python -m pytest -p no:cacheprovider {CASES}/hypothesis/checks.py --junitxml=report.xml'], [1],
                   ['hypothesis/report.xml'])
    files = [f'{CASES}/fast-check/{run}.test.mjs' for run in RUNS]
    command = ['node', '--test', '--test-reporter=junit', '--test-reporter-destination=report.xml', *files]
    capture.run(command, codes=(1,))
    capture.keep('report.xml', 'fast-check/report.xml')
    capture.record(f"node:test on Node.js {capture.run(['node', '--version'])}, fast-check 5.0.1", [' '.join(command)],
                   [1], ['fast-check/report.xml'])


def playwright(capture):
    cli = ['node', 'node_modules/@playwright/test/cli.js']
    config = f'--config={CASES}/playwright/playwright.config.mjs'
    (capture.project / 'blobs').mkdir()
    for shard, code in ((1, 0), (2, 1)):  # Only the second part holds tests that fail.
        capture.run([*cli, 'test', config, f'--shard={shard}/2'], codes=(code,),
                    PLAYWRIGHT_BLOB_OUTPUT_FILE=str(capture.project / f'blobs/{shard}.zip'),
                    PLAYWRIGHT_JSON_OUTPUT_FILE=str(capture.project / f'shard-{shard}.json'))
    capture.keep('shard-1.json', 'playwright/shard-1.json')
    capture.run([*cli, 'merge-reports', '--reporter=json', 'blobs'],
                PLAYWRIGHT_JSON_OUTPUT_FILE=str(capture.project / 'merged.json'))
    capture.keep('merged.json', 'playwright/merged.json')
    capture.record(
        f"Playwright 1.66.1 on Node.js {capture.run(['node', '--version'])}, no browser",
        [f'playwright test {config} --shard=1/2', f'playwright test {config} --shard=2/2',
         'playwright merge-reports --reporter=json blobs'], [0, 1, 0],
        ['playwright/shard-1.json', 'playwright/merged.json'],
        note='shard-1.json is the JSON report of the first command, which passed. '
             'PLAYWRIGHT_BLOB_OUTPUT_FILE and PLAYWRIGHT_JSON_OUTPUT_FILE named the files of each command.')


def main():
    with tempfile.TemporaryDirectory(prefix='runners-') as directory:
        capture = Capture(Path(directory).resolve())
        deploy(capture)
        receipts(capture)
        junit(capture)
        playwright(capture)
        java = re.search(r'"(.+?)"', capture.run([capture.env['JAVA'], '-version']))[1]
    write_json(HERE / 'captures.json', {
        'captured': date.today().isoformat(),
        'about': 'Reports that real runners wrote for the small cases beside them. capture.py made this file and every '
                 'report. Commands ran in a temporary copy of the project.',
        'environment': f'{platform.system()} {platform.release()}, JDK {java}',
        'edits': EDITS, 'captures': capture.captures})


if __name__ == '__main__':
    main()
