"""Run a single-process Python check and report the repository files it read."""

from importlib.util import source_from_cache
import json
import os
from pathlib import Path
import runpy
import sys


def main():
    root = Path.cwd().resolve()
    trace = Path(os.environ.pop('FORMAL_READS'))
    files = set()
    complete = True

    def observe(event, args):
        nonlocal complete
        if event in ('subprocess.Popen', 'os.system', 'os.spawn', 'os.exec', 'os.fork'):
            complete = False
        if event != 'open' or not isinstance(args[0], (str, bytes)) or args[2] & os.O_WRONLY:
            return
        path = Path(os.fsdecode(args[0])).resolve()
        if not path.is_relative_to(root) or path.is_relative_to(root / '.work'):
            return
        if path.suffix == '.pyc' and path.parent.name == '__pycache__':
            path = Path(source_from_cache(str(path)))
        if path.is_file():
            files.add(path.relative_to(root).as_posix())

    sys.argv = sys.argv[1:]
    sys.path[:1] = [str(Path(sys.argv[0]).resolve().parent), str(root)]
    sys.addaudithook(observe)
    try:
        runpy.run_path(sys.argv[0], run_name='__main__')
    except SystemExit as result:
        code = result.code
    else:
        code = 0
    trace.write_text(json.dumps({'files': sorted(files), 'complete': complete}), encoding='utf-8')
    return code


if __name__ == '__main__':
    sys.exit(main())
