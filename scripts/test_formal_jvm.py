# /// script
# requires-python = ">=3.11"
# dependencies = ["jsonschema==4.25.1"]
# ///
"""Deploy the Java, jqwik and Kotlin examples into fresh projects and judge real Maven and JUnit runs.

Needs git, JDK 17+ (JAVA_HOME, or the java found on PATH) and Apache Maven 3.9 (MAVEN_HOME). The first
run downloads pinned plugins and libraries from Maven Central into MAVEN_REPO, by default
.work/downloads/verification-p3/repository. A missing tool fails; nothing is skipped.
"""

import os
from pathlib import Path
import re
import sys
import unittest

from test_formal_tools import DeploymentCase, NATIVE, SCRIPTS, java


CHECK_TEST = 'example.LedgerTest.acceptsEachKeyOnce'
# Surefire reports a jqwik test by the simple class name.
JQWIK_TEST = 'LedgerPropertyTest.acceptsEachKeyOnce'
JQWIK_PROPERTY = ('@Property(seed = SEED, tries = 1000, generation = GenerationMode.RANDOMIZED,\n'
                  '            afterFailure = AfterFailureMode.RANDOM_SEED)')
# An earlier passing report where a plain `mvn test` leaves it.
STALE = ('<testsuite tests="1" errors="0" failures="0" skipped="0">'
         '<testcase classname="{}" name="{}"/></testsuite>')
JAVA_PRODUCT = 'java/src/main/java/example/Ledger.java'
JAVA_METER = 'java/src/test/java/example/Meter.java'


class JvmDeployment(DeploymentCase):
    def test_java_junit(self):
        test = 'java/src/test/java/example/LedgerTest.java'
        stats = self.judge_language(
            'java/pom.xml', JAVA_PRODUCT, test, JAVA_METER,
            accept='return keys.add(key);',
            defect='keys.add(key);\n        return true;',
            error='throw new IllegalStateException("store unavailable");',
            broken='return absent;',
            # Every sequence of 1..4 keys out of 4, shortest first.
            cases=340, class_hits={'duplicate': 276, 'retry': 180}, replay='keys=[0, 0]')
        # The test enumerates the inputs itself, so it measures their generation.
        self.assertGreater(stats['generation_ns'], 0)

        # A slow generator is charged to generation_ns only: 340 waits of at least half a millisecond.
        self.mutate(f'tests/native/jvm/{test}', 'meter.generated();',
                    'java.util.concurrent.locks.LockSupport.parkNanos(1_000_000);\n'
                    '                meter.generated();')
        item, _ = self.verify('passed')
        slow = self.judged(item, CHECK_TEST, limit=4)
        self.assertGreaterEqual(slow['generation_ns'], 340 * 500_000)
        self.assertLess(slow['setup_ns'], 340 * 500_000)

    def test_java_jqwik(self):
        stats = self.judge_language(
            'jqwik/pom.xml', JAVA_PRODUCT, 'jqwik/src/test/java/example/LedgerPropertyTest.java', JAVA_METER,
            check=JQWIK_TEST, annotation=JQWIK_PROPERTY,
            accept='return keys.add(key);',
            defect='keys.add(key);\n        return true;',
            error='throw new IllegalStateException("store unavailable");',
            broken='return absent;',
            # The sequences that jqwik generates from the fixed seed with the pinned versions.
            cases=1000, class_hits={'duplicate': 402, 'retry': 255}, replay='keys=[0, 0] seed=20270101',
            shrunk=(r'Original Sample\s+-+\s+keys: \[0, 3, 0\]', r'tries = (\d+)'))
        self.assertNotIn('generation_ns', stats)  # jqwik generates inside the library.

    def test_kotlin_junit(self):
        stats = self.judge_language(
            'kotlin/pom.xml', 'kotlin/src/main/kotlin/example/Ledger.kt',
            'kotlin/src/test/kotlin/example/LedgerTest.kt', 'kotlin/src/test/kotlin/example/Meter.kt',
            accept='= keys.add(key)',
            defect='= keys.add(key) || true',
            error='= throw IllegalStateException("store unavailable")',
            broken='= absent',
            # The sequences that Kotest Property generates from the fixed seed with the pinned versions.
            cases=1000, class_hits={'duplicate': 440, 'retry': 314}, replay='keys=[1, 1] seed=20270101',
            shrunk=(r'\(shrunk from \[1, 1, 0\]\)', r'Property failed after (\d+) attempts'))
        self.assertNotIn('generation_ns', stats)  # Kotest generates inside the library.

    def test_maven_modules(self):
        """The product defect sits in the core module; only the test of the service module can see it."""
        folder = 'tests/native/jvm/modules'
        core = f'{folder}/core/src/main/java/example/Ledger.java'
        test = 'example.RefundsTest.refundsEachOrderOnce'
        own = [f'{folder}/{name}' for name in (
            'pom.xml', 'core/pom.xml', 'service/pom.xml', 'service/src/main/java/example/Refunds.java',
            'service/src/test/java/example/RefundsTest.java')]
        for name in own:
            self.copy(SCRIPTS.parent / name, name)
        meter = f'{folder}/service/src/test/java/example/Meter.java'
        self.copy(NATIVE / 'jvm/java/src/main/java/example/Ledger.java', core)
        self.copy(NATIVE / 'jvm/java/src/test/java/example/Meter.java', meter)
        self.deploy_maven(folder, [*own, core, meter], test)

        item, _ = self.verify('passed')
        self.assertEqual((item['test_ids'], item['collected'], item['executed']), ([test], 1, 1))
        stats = self.judged(item, test, limit=4)
        self.assertEqual((stats['cases'], stats['class_hits']), (340, {'duplicate': 276, 'retry': 180}))
        self.assertGreater(stats['generation_ns'], 0)

        undo = self.mutate(core, 'return keys.add(key);', 'keys.add(key);\n        return true;')
        item, _ = self.verify('failed')
        self.assertIn('orders=[0, 0]', item['replay'])
        undo()

        undo = self.mutate(core, 'return keys.add(key);', 'throw new IllegalStateException("store unavailable");')
        item, _ = self.verify('not_run')
        self.assertIn('도구 오류 1건', item['reason'])
        self.assertEqual((item['collected'], item['executed']), (1, 0))
        undo()

        # The dependency fails to compile, so Maven never reaches the module that holds the test.
        undo = self.mutate(core, 'return keys.add(key);', 'return absent;')
        item, log = self.verify('not_run')
        self.assertIn('JUnit 보고서가 생성되지 않았습니다', item['reason'])
        self.assertRegex(log, r'ledger-service \.+ SKIPPED')
        undo()

        # Maven still succeeds when a module drops out of the reactor; that is no evidence.
        self.mutate(f'{folder}/pom.xml', '<module>service</module>', '')
        item, log = self.verify('not_run')
        self.assertIn('BUILD SUCCESS', log)
        self.assertIn('JUnit 보고서가 생성되지 않았습니다 (종료 코드 0)', item['reason'])

    def deploy_maven(self, folder, files, test):
        """Install the Maven wrapper, run the project in `folder` directly, then register its one generated test."""
        self.env['JAVA_HOME'] = os.environ.get('JAVA_HOME') or str(Path(java()).parent.parent)
        self.env.setdefault('MAVEN_REPO', str(SCRIPTS.parent / '.work/downloads/verification-p3/repository'))
        self.copy(NATIVE / 'jvm/maven_junit.py', 'tests/native/jvm/maven_junit.py')
        self.copy(SCRIPTS / 'formal_native.py', 'scripts/formal_native.py')
        self.command([sys.executable, 'tests/native/jvm/maven_junit.py', f'{folder}/pom.xml',
                      str(self.temp / 'direct.xml')])
        self.register(
            'properties',
            ['python', 'scripts/formal_native.py', 'junit', '--',
             'python', 'tests/native/jvm/maven_junit.py', f'{folder}/pom.xml', '{report}'],
            ['scripts/formal_native.py', 'scripts/formal_contract.py', 'tests/native/jvm/maven_junit.py', *files],
            {'kind': 'generated', 'test_ids': [test],
             'required_test_classes': {test: {'duplicate': 10, 'retry': 5}}},
            env=['MAVEN_HOME', 'MAVEN_REPO', 'JAVA_HOME'], minimums={'cases': 50})

    def judge_language(self, pom, product, test, meter, *, accept, defect, error, broken,
                       cases, class_hits, replay, shrunk=None, check=CHECK_TEST, annotation='    @Test\n'):
        """Judge one example below tests/native/jvm and return the statistics of its passing run."""
        files = [f'tests/native/jvm/{name}' for name in (pom, product, test, meter)]
        for name in files:
            self.copy(SCRIPTS.parent / name, name)
        pom, product, test = files[:3]
        folder = pom.rpartition('/')[0]
        self.deploy_maven(folder, files, check)
        # The database of jqwik would change what a later run tries.
        self.assertFalse((self.root / folder / '.jqwik-database').exists())

        item, _ = self.verify('passed')
        self.assertEqual((item['test_ids'], item['collected'], item['executed']), ([check], 1, 1))
        passed = self.judged(item, check, limit=4)
        self.assertEqual((passed['cases'], passed['class_hits']), (cases, class_hits))

        undo = self.mutate(product, accept, defect)
        item, log = self.verify('failed')
        self.assertIn(replay, item['replay'])
        self.assertIn('acceptsEachKeyOnce', log)
        self.assertEqual((item['collected'], item['executed']), (1, 1))
        if shrunk:
            # The record counts generated cases up to the failing one, not the shrink candidates run after it.
            original, tried = shrunk
            self.assertRegex(log, original)  # The library generated a longer sequence and reduced it.
            attempts = int(re.search(tried, log)[1])
            self.assertEqual(item['run']['workload']['cases'], attempts)
            again, _ = self.verify('failed')
            self.assertEqual(again['run']['origin'], 'executed')
            self.assertEqual((again['replay'], again['run']['workload']['cases']), (item['replay'], attempts))
        undo()

        # The test ran, but an exception other than an assertion is not a verdict.
        undo = self.mutate(product, accept, error)
        item, log = self.verify('not_run')
        self.assertIn('도구 오류 1건', item['reason'])
        self.assertIn('store unavailable', log)
        self.assertEqual((item['collected'], item['executed']), (1, 0))
        undo()

        stale_class, _, stale_name = check.rpartition('.')
        self.write(f'{folder}/target/surefire-reports/TEST-{stale_class}.xml', STALE.format(stale_class, stale_name))
        undo = self.mutate(product, accept, broken)
        item, log = self.verify('not_run')
        self.assertIn('JUnit 보고서가 생성되지 않았습니다', item['reason'])
        self.assertIn('BUILD FAILURE', log)
        self.assertIn('absent', log)
        self.assertEqual(item['collected'], 0)
        undo()

        undo = self.mutate(test, 'acceptsEachKeyOnce', 'acceptsKeys')
        item, _ = self.verify('not_run')
        self.assertIn('시험 ID 불일치', item['reason'])
        undo()

        undo = self.mutate(test, annotation, '')
        item, _ = self.verify('not_run')
        self.assertEqual(item['collected'], 0)
        undo()
        return passed


if __name__ == '__main__':
    unittest.main()
