"""Run the functions in checks.py, or only the named one, and write JUnit XML.

Each run is also appended to the execution history.
"""

import json
import os
from pathlib import Path
import sys
import time
from xml.etree import ElementTree as xml

HISTORY = os.environ.get('CART_HISTORY') or r'@HISTORY@'
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
import checks


def main(output, only=None, *_):
    suite, verdicts = xml.Element('testsuite', name='cart'), {}
    for name, case in list(vars(checks).items()):
        if getattr(case, '__module__', None) != 'checks' or not callable(case) or only not in (None, name):
            continue
        node = xml.SubElement(suite, 'testcase', classname='Cart', name=name)
        verdicts['Cart.' + name] = 'passed'
        try:
            case()
        except AssertionError as error:
            xml.SubElement(node, 'failure', type='AssertionError', message=str(error) or 'assertion failed')
            verdicts['Cart.' + name] = 'failed'
    failed = list(verdicts.values()).count('failed')
    suite.attrib.update(tests=str(len(verdicts)), failures=str(failed), errors='0', skipped='0')
    xml.ElementTree(suite).write(output)
    with open(HISTORY, 'a', encoding='utf-8') as stream:
        stream.write(json.dumps({'at': time.time(), 'cwd': os.getcwd(), 'cases': verdicts}) + '\n')
    return int(failed > 0)


if __name__ == '__main__':
    sys.exit(main(*sys.argv[1:]))
