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
            broken='return absent;')

    def test_kotlin_junit(self):
        self.judge_language(
            'kotlin', 'src/main/kotlin/example/Ledger.kt', 'src/test/kotlin/example/LedgerTest.kt',
            'src/test/kotlin/example/Meter.kt',
            accept='= keys.add(key)',
            defect='= keys.add(key) || true',
            error='= throw IllegalStateException("store unavailable")',
            broken='= absent')

    def judge_language(self, language, product, test, meter, *, accept, defect, error, broken):
        self.env['JAVA_HOME'] = os.environ.get('JAVA_HOME') or str(Path(java()).parent.parent)
        self.env.setdefault('MAVEN_REPO', str(SCRIPTS.parent / '.work/downloads/verification-p3/repository'))
        folder = f'tests/native/jvm/{language}'
        files = [f'{folder}/{name}' for name in ('pom.xml', product, test, meter)]
        for name in files:
            self.copy(SCRIPTS.parent / name, name)
        self.copy(NATIVE / 'jvm/maven_junit.py', 'tests/native/jvm/maven_junit.py')
        self.copy(SCRIPTS / 'formal_native.py', 'scripts/formal_native.py')
        product, test = files[1:3]
        self.command([sys.executable, 'tests/native/jvm/maven_junit.py', f'{folder}/pom.xml',
                      str(self.temp / 'direct.xml')])
        self.register(
            'properties',
            ['python', 'scripts/formal_native.py', 'junit', '--',
             'python', 'tests/native/jvm/maven_junit.py', f'{folder}/pom.xml', '{report}'],
            ['scripts/formal_native.py', 'scripts/formal_contract.py', 'tests/native/jvm/maven_junit.py', *files],
            {'kind': 'generated', 'test_ids': [CHECK_TEST],
             'required_test_classes': {CHECK_TEST: {'duplicate': 10, 'retry': 5}}},
            env=['MAVEN_HOME', 'MAVEN_REPO', 'JAVA_HOME'], minimums={'cases': 50})

        item, _ = self.verify('passed')
        self.assertEqual((item['test_ids'], item['collected'], item['executed']), ([CHECK_TEST], 1, 1))
        # Every sequence of 1..4 keys out of 4.
        stats = self.judged(item, CHECK_TEST, limit=4)
        self.assertEqual((stats['cases'], stats['class_hits']), (340, {'duplicate': 276, 'retry': 180}))

        undo = self.mutate(product, accept, defect)
        item, log = self.verify('failed')
        self.assertIn('keys=[0, 0]', item['replay'])
        self.assertIn('acceptsEachKeyOnce', log)
        self.assertEqual((item['collected'], item['executed']), (1, 1))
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
