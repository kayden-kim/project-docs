# /// script
# requires-python = ">=3.11"
# dependencies = ["jsonschema==4.25.1"]
# ///
"""Reuse of an isolated TLC result, run through the deployed runner with the real TLC.

Needs git, a JDK 11+ and the pinned tla2tools.jar (TLA2TOOLS, or
~/.cache/tlaplus/v1.7.4/tla2tools.jar). A missing tool fails; nothing is skipped.
"""

import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest

from test_formal_tools import NATIVE, DeploymentCase, java


# Main EXTENDS Step, which reaches Bound only through INSTANCE.
MODEL = {
    'model/Main.tla': r'''---- MODULE Main ----
EXTENDS Step
VARIABLE n
Init == n = 0
Next == n' = Advance(n)
Spec == Init /\ [][Next]_n
Bounded == n <= Limit
====
''',
    'model/Step.tla': r'''---- MODULE Step ----
EXTENDS Naturals
Bounds == INSTANCE Bound
Limit == Bounds!Max
Advance(x) == IF x < Limit THEN x + 1 ELSE 0
====
''',
    'model/Bound.tla': '---- MODULE Bound ----\nMax == 3\n====\n',
    'model/Main.cfg': 'SPECIFICATION Spec\nINVARIANT Bounded\n',
}
ADAPTER = 'tests/native/tlc_check.py'
MANIFEST = '.agents/skills/verify-example/manifest.json'


class IsolatedTlc(DeploymentCase):
    def setUp(self):
        super().setUp()
        self.java = Path(java()).resolve()
        self.env['JAVA'] = str(self.java)
        self.env['PATH'] = os.pathsep.join((str(self.java.parent), self.env['PATH']))
        self.env.setdefault('TLA2TOOLS', str(Path.home() / '.cache/tlaplus/v1.7.4/tla2tools.jar'))
        self.copy(NATIVE / 'tlc_check.py', ADAPTER)
        for name, content in MODEL.items():
            self.write(name, content)
        # A JVM that inherited this option would not start.
        self.env['JAVA_TOOL_OPTIONS'] = '-XX:+NotAnOption'
        self.register('formal', ['python', ADAPTER, 'model/Main.tla', 'model/Main.cfg', '--isolated'],
                      [*MODEL, ADAPTER], {'kind': 'model', 'required_predicates': ['Bounded']},
                      env=['TLA2TOOLS', 'JAVA', 'JAVA_TOOL_OPTIONS'], tools=['java'])

    def executed(self, status='passed', *, observed=True):
        item, _ = self.verify(status)
        self.assertEqual((item['run']['origin'], item['run']['observed']), ('executed', observed), item)
        return item

    def reused(self, previous):
        item, _ = self.verify('passed')
        self.assertEqual((item['run']['origin'], item['run']['id']), ('reused', previous['run']['id']), item)

    def test_reuse_until_model_config_or_indirect_module_changes(self):
        first = self.executed()
        self.assertEqual(first['run']['workload']['states'], 4)
        self.reused(first)

        for name, old, new, states in (
                ('model/Main.cfg', 'INVARIANT Bounded', r'INVARIANT Bounded \* reviewed', 4),
                ('model/Main.tla', 'n = 0', 'n = 1', 4),
                ('model/Bound.tla', 'Max == 3', 'Max == 2', 3)):
            with self.subTest(name):
                undo = self.mutate(name, old, new)
                changed = self.executed()
                self.assertEqual(changed['run']['workload']['states'], states)
                self.reused(changed)
                undo()

        undo = self.mutate('model/Step.tla', 'x < Limit', 'x <= Limit')
        failed = self.executed('failed')
        self.assertIn('Invariant Bounded is violated', failed['replay'])
        self.assertIn('n = 4', failed['replay'])
        undo()
        self.executed()

    def test_changed_jar_or_jdk_bytes_are_not_reused(self):
        jar = self.temp / 'jar/tla2tools.jar'
        jar.parent.mkdir()
        shutil.copyfile(self.env['TLA2TOOLS'], jar)
        self.env['TLA2TOOLS'] = str(jar)
        home = self.temp / 'jdk'
        link_jdk(self.java.parent.parent, home)
        self.env['JAVA'] = str(home / 'bin' / self.java.name)
        first = self.executed()
        self.reused(first)

        with (home / 'release').open('a', encoding='utf-8') as stream:
            stream.write('PATCHED="1"\n')  # Same paths and environment, other JDK bytes.
        patched = self.executed()
        self.assertNotEqual(patched['run']['id'], first['run']['id'])
        self.reused(patched)

        with jar.open('ab') as stream:
            stream.write(b'\0')
        item = self.executed('not_run', observed=False)
        self.assertIn('지문 불일치', item['reason'])

    def test_unmet_conditions_are_never_reused(self):
        def rejected(reason):
            item = self.executed('not_run', observed=False)
            self.assertIn(reason, item['reason'])

        # A wrapper could start a different JVM on each call.
        real = self.env['JAVA']
        shim = self.temp / ('shim/java.cmd' if os.name == 'nt' else 'shim/java')
        shim.parent.mkdir()
        shim.write_text(f'@"{real}" %*\n' if os.name == 'nt' else f'#!/bin/sh\nexec "{real}" "$@"\n', encoding='utf-8')
        shim.chmod(0o755)
        self.env['JAVA'] = str(shim)
        rejected('JDK의 실제 java')
        self.env['JAVA'] = real

        undo = self.mutate('model/Step.tla', 'EXTENDS Naturals', 'EXTENDS Naturals, TLC')
        self.mutate('model/Step.tla', 'THEN x + 1', 'THEN RandomElement({x + 1})')
        rejected('RandomElement')
        undo()

        undo = self.mutate('model/Step.tla', 'EXTENDS Naturals', 'EXTENDS Naturals, Randomization')
        rejected('지원하지 않는 모듈: Randomization.tla')
        undo()

        self.write('model/FiniteSets.tla', '---- MODULE FiniteSets ----\n====\n')
        rejected('표준 모듈 이름')
        (self.root / 'model/FiniteSets.tla').unlink()

        # A module outside the model's directory is not found.
        (self.root / 'model/Bound.tla').rename(self.root / 'Bound.tla')
        self.mutate(MANIFEST, '"model/Bound.tla"', '"Bound.tla"')
        rejected('TLC 판정 없음')
        (self.root / 'Bound.tla').rename(self.root / 'model/Bound.tla')

        # The default mode does not know what the JVM read.
        self.mutate(MANIFEST, '"Bound.tla"', '"model/Bound.tla"')
        del self.env['JAVA_TOOL_OPTIONS']
        undo = self.mutate(MANIFEST, ', "--isolated"', '')
        first = self.executed(observed=False)
        self.assertNotEqual(self.executed(observed=False)['run']['id'], first['run']['id'])
        undo()

        # A parsed module that the manifest does not declare rejects the whole batch.
        self.mutate(MANIFEST, '"model/Bound.tla", ', '')
        proc = subprocess.run([sys.executable, 'scripts/formal.py'], cwd=self.root, env=self.env,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=600)
        output = proc.stdout.decode('utf-8', 'replace')
        self.assertEqual(proc.returncode, 2, output)
        self.assertIn('미등록 입력: model/Bound.tla', output)


def link_jdk(home, target):
    """A JDK of hard links, so that a test can change one file without touching the installed JDK."""
    for part in ('bin', 'lib', 'conf'):
        for folder, _, names in os.walk(home / part, followlinks=True):
            for name in names:
                source = Path(folder, name)
                if name in ('src.zip', 'ct.sym') or not source.is_file():
                    continue
                copy = target / source.relative_to(home)
                copy.parent.mkdir(parents=True, exist_ok=True)
                try:
                    os.link(source.resolve(), copy)
                except OSError:  # Another volume, or no right to link the installed file.
                    shutil.copy2(source, copy)
    shutil.copyfile(home / 'release', target / 'release')


if __name__ == '__main__':
    unittest.main()
