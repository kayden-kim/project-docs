"""Run `mvn test` for one project in a fresh build directory and join its Surefire XML into one report.

usage: python scripts/formal_native.py junit -- python tests/native/jvm/maven_junit.py <pom.xml> {report}

Needs JDK 17+ (JAVA_HOME) and Apache Maven 3.9 (MAVEN_HOME). MAVEN_REPO overrides the download cache
(default .work/maven-repository). Maven is started with java because mvn.cmd would go through a shell.
User and installation settings are replaced by empty ones. The pom must build into ${formal.build};
each module of a reactor needs its own folder below it, such as ${formal.build}/${project.artifactId}.
Exit code is Maven's. No report is written when no test ran, for example after a compile error.
"""

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from xml.etree import ElementTree


def home(name):
    path = os.environ.get(name)
    if not path or not Path(path).is_dir():
        raise SystemExit(f'maven_junit: {name} 디렉터리가 필요합니다')
    return Path(path).resolve()


def main(pom, report):
    pom = Path(pom).resolve(strict=True)
    maven = home('MAVEN_HOME')
    java = shutil.which('java', path=str(home('JAVA_HOME') / 'bin'))
    launcher = next(maven.glob('boot/plexus-classworlds-*.jar'), None)
    if not java or not launcher:
        raise SystemExit('maven_junit: JAVA_HOME의 java 또는 MAVEN_HOME의 Maven 런처가 없습니다')
    repository = Path(os.environ.get('MAVEN_REPO') or '.work/maven-repository').resolve()
    # A new build directory per run: earlier reports and classes of deleted tests cannot be read.
    with tempfile.TemporaryDirectory(prefix='maven-', ignore_cleanup_errors=True) as directory:
        build = Path(directory).resolve()
        settings = build / 'settings.xml'
        settings.write_text('<settings/>', encoding='utf-8')
        code = subprocess.run([
            java, f'-Dclassworlds.conf={maven / "bin/m2.conf"}', f'-Dmaven.home={maven}',
            f'-Dmaven.multiModuleProjectDirectory={pom.parent}', '-classpath', str(launcher),
            'org.codehaus.plexus.classworlds.launcher.Launcher', '-B', '-ntp', '-s', str(settings),
            '-gs', str(settings), f'-Dmaven.repo.local={repository}', f'-Dformal.build={build}',
            '-f', str(pom), 'test']).returncode
        suites = ElementTree.Element('testsuites')
        for path in sorted(build.glob('**/surefire-reports/TEST-*.xml')):
            suites.append(ElementTree.parse(path).getroot())
        if len(suites):
            ElementTree.ElementTree(suites).write(report, encoding='utf-8', xml_declaration=True)
    return code


if __name__ == '__main__':
    if len(sys.argv) != 3:
        print(__doc__, file=sys.stderr)
        sys.exit(2)
    sys.exit(main(*sys.argv[1:]))
