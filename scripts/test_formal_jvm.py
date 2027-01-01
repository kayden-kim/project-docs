# /// script
# requires-python = ">=3.11"
# dependencies = ["jsonschema==4.25.1"]
# ///
"""Deploy the Java and Kotlin examples into fresh projects and judge real Maven and JUnit runs.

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
# An earlier passing report where a plain `mvn test` leaves it.
STALE = ('<testsuite tests="1" errors="0" failures="0" skipped="0">'
         '<testcase classname="example.LedgerTest" name="acceptsEachKeyOnce"/></testsuite>')


class JvmDeployment(DeploymentCase):
    def test_java_junit(self):
        self.judge_language(
            'java', 'src/main/java/example/Ledger.java', 'src/test/java/example/LedgerTest.java',
            'src/test/java/example/Meter.java',
            accept='return keys.add(key);',
            defect='keys.add(key);\n        return true;',
            error='throw new IllegalStateException("store unavailable");',
            broken='return absent;',
            # Every sequence of 1..4 keys out of 4, shortest first.
            cases=340, class_hits={'duplicate': 276, 'retry': 180}, replay='keys=[0, 0]')

    def test_kotlin_junit(self):
        self.judge_language(
            'kotlin', 'src/main/kotlin/example/Ledger.kt', 'src/test/kotlin/example/LedgerTest.kt',
            'src/test/kotlin/example/Meter.kt',
            accept='= keys.add(key)',
            defect='= keys.add(key) || true',
            error='= throw IllegalStateException("store unavailable")',
            broken='= absent',
            # The sequences that Kotest Property generates from the fixed seed with the pinned versions.
            cases=1000, class_hits={'duplicate': 440, 'retry': 314}, replay='keys=[1, 1] seed=20270101',
            shrunk_from='[1, 1, 0]')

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
        """Install the Maven wrapper, run the project directly, then register its one generated test."""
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

    def judge_language(self, language, product, test, meter, *, accept, defect, error, broken,
                       cases, class_hits, replay, shrunk_from=None):
        folder = f'tests/native/jvm/{language}'
        files = [f'{folder}/{name}' for name in ('pom.xml', product, test, meter)]
        for name in files:
            self.copy(SCRIPTS.parent / name, name)
        product, test = files[1:3]
        self.deploy_maven(folder, files, CHECK_TEST)

        item, _ = self.verify('passed')
        self.assertEqual((item['test_ids'], item['collected'], item['executed']), ([CHECK_TEST], 1, 1))
        stats = self.judged(item, CHECK_TEST, limit=4)
        self.assertEqual((stats['cases'], stats['class_hits']), (cases, class_hits))

        undo = self.mutate(product, accept, defect)
        item, log = self.verify('failed')
        self.assertIn(replay, item['replay'])
        self.assertIn('acceptsEachKeyOnce', log)
        self.assertEqual((item['collected'], item['executed']), (1, 1))
        if shrunk_from:
            # The record counts generated cases up to the failing one, not the shrink candidates run after it.
            self.assertIn(f'(shrunk from {shrunk_from})', log)
            attempts = int(re.search(r'Property failed after (\d+) attempts', log)[1])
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

        self.write(f'{folder}/target/surefire-reports/TEST-example.LedgerTest.xml', STALE)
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

        self.mutate(test, '    @Test\n', '')
        item, _ = self.verify('not_run')
        self.assertEqual(item['collected'], 0)


if __name__ == '__main__':
    unittest.main()
