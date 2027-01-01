# /// script
# requires-python = ">=3.11"
# ///
"""formal_sync against real temporary Git projects."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().with_name('formal_sync.py')
WORK = SCRIPT.parent.parent / '.work' / 'tmp'
A = '.agents/skills/verify-a/coverage.json'


class SyncTest(unittest.TestCase):
    def setUp(self):
        WORK.mkdir(parents=True, exist_ok=True)
        directory = tempfile.TemporaryDirectory(dir=WORK, prefix='formal-sync-', ignore_cleanup_errors=True)
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.env = {**os.environ, 'GIT_CEILING_DIRECTORIES': str(self.root.parent),
                    'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1'}

    def git(self, *args):
        proc = subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@t', *args], cwd=self.root,
                              env=self.env, capture_output=True, encoding='utf-8')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return proc.stdout.strip()

    def put(self, name, value):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(value, bytes):
            path.write_bytes(value)
        else:
            text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
            path.write_text(text, encoding='utf-8', newline='\n')

    def commit(self):
        self.git('add', '-A')
        self.git('commit', '-qm', 'c')
        return self.git('rev-parse', 'HEAD')

    def start(self, files, covers):
        self.git('init', '-q')
        for name, value in files.items():
            self.put(name, value)
        sync = self.commit()
        self.put(A, {'sync_commit': sync, 'covers': covers})
        self.commit()
        return sync

    def run_cli(self, *args, code):
        proc = subprocess.run([sys.executable, '-B', str(SCRIPT), *args], cwd=self.root, env=self.env,
                              capture_output=True, encoding='utf-8')
        self.assertEqual(proc.returncode, code, proc.stdout + proc.stderr)
        return proc.stdout

    def report(self, code, *args):
        return json.loads(self.run_cli('--json', *args, code=code))

    def skill(self, code, *args):
        skill, = self.report(code, *args)['skills']
        return skill

    def test_unchanged_code_is_clean_and_nothing_is_written(self):
        self.start({'src/a.py': 'def cancel(): pass\n'}, [{'path': 'src/a.py', 'symbols': ['cancel']}])
        index = (self.root / '.git/index').read_bytes()
        marker = (self.root / A).read_bytes()
        objects = sorted((self.root / '.git/objects').rglob('*'))
        os.utime(self.root / 'src/a.py', (1, 1))  # stat-dirty only
        skill = self.skill(0)
        self.assertEqual((skill['status'], skill['mapped'], skill['unmapped']), ('clean', [], []))
        self.assertEqual((self.root / '.git/index').read_bytes(), index)
        self.assertEqual((self.root / A).read_bytes(), marker)
        self.put('src/a.py', 'def cancel(): return 1\n')
        self.skill(1)
        self.assertEqual(sorted((self.root / '.git/objects').rglob('*')), objects)

    def test_every_layer_of_change_and_unicode_paths(self):
        names = ['src/committed.py', 'src/staged.py', 'src/unstaged.py', 'src/reverted.py', '소스/주문 [취소].py']
        self.start({name: f'def f(): return {i}\n' for i, name in enumerate(names)},
                   [{'path': name, 'symbols': ['f'], 'checks': ['Once']} for name in names])
        self.put(names[0], 'def f(): return 10\n')
        self.commit()
        self.put(names[1], 'def f(): return 11\n')
        self.git('add', names[1])
        self.put(names[2], 'def f(): return 12\n')
        self.put(names[3], 'def f(): return 13\n')
        self.git('add', names[3])
        self.put(names[3], 'def f(): return 3\n')  # worktree equals sync, index does not
        self.put(names[4], 'def f(): return 14\n')
        self.put('src/새 호출자.py', 'f()\n')
        self.put('.work/out.txt', 'x')
        self.put('.gitignore', '.work/\n')
        skill = self.skill(1)
        layers = {item['path']: item['layers'] for item in skill['mapped']}
        self.assertEqual(layers, {names[0]: ['committed'], names[1]: ['staged'], names[2]: ['unstaged'],
                                  names[3]: ['staged', 'unstaged'], names[4]: ['unstaged']})
        self.assertEqual([(i['path'], i['change'], i['layers']) for i in skill['unmapped']],
                         [('.gitignore', 'added', ['untracked']), ('src/새 호출자.py', 'added', ['untracked'])])
        self.assertTrue(all(item['checks'] == ['Once'] and not item['stale'] for item in skill['mapped']))
        text = self.run_cli('--skill', 'verify-a', code=1)
        self.assertIn('소스/주문 [취소].py', text)
        self.assertIn('src/새 호출자.py', text)
        self.assertEqual(self.run_cli('--json', code=1), self.run_cli('--json', code=1))

    def test_kept_names_do_not_show_that_the_checked_behavior_is_kept(self):
        source = ('import sqlite3, threading\n'
                  'LOCK = threading.Lock()\n'
                  'STORE = "points.db"\n'
                  'def credit(request):\n'
                  '    with LOCK:\n'
                  '        db = sqlite3.connect(STORE)\n'
                  '        with db:\n'
                  '            db.execute("INSERT INTO applied VALUES (?)", (request,))\n'
                  '            db.execute("UPDATE balance SET points = points + 1")\n')
        names = ['credit', 'LOCK', 'STORE']
        self.start({'credit.py': source},
                   [{'path': 'credit.py', 'symbols': names, 'checks': ['NoLostUpdate']}])
        # Each edit can break a checked rule while every mapped name is still in the file.
        for case, old, new in (
                ('lock no longer taken', 'with LOCK:', 'if True:'),
                ('transaction split in two', '(request,))\n', '(request,))\n            db.commit()\n'),
                ('storage no longer durable', '"points.db"', '":memory:"')):
            with self.subTest(case):
                self.assertEqual(source.count(old), 1)
                self.put('credit.py', source.replace(old, new))
                item, = self.skill(1)['mapped']
                self.assertEqual((item['change'], item['stale'], item['checks']),
                                 ('modified', False, ['NoLostUpdate']))
                self.assertEqual(item['symbols'], [{'name': name, 'state': 'present'} for name in names])

    def test_moves_deletions_and_stale_symbols(self):
        body = ''.join(f'line_{i} = {i}\n' for i in range(20))
        self.start({'committed.py': 'class Order:\n  def cancel(self): pass\n' + body,
                    'moved.py': 'def refund(): pass\n', 'deleted.py': 'def gone(): pass\n',
                    'kept.py': 'def alive(): pass\n', 'edited.rs': 'fn old_name() {}\n'},
                   [{'path': 'committed.py', 'symbols': ['Order.cancel']},
                    {'path': 'moved.py', 'symbols': ['refund']},
                    {'path': 'deleted.py', 'symbols': ['gone']},
                    {'path': 'kept.py', 'symbols': ['alive', 'never', 'aliv']},
                    {'path': 'edited.rs', 'symbols': ['old_name']},
                    {'path': 'never_existed.py', 'symbols': ['x']}])
        self.git('mv', 'committed.py', 'renamed.py')
        self.put('renamed.py', 'class Order:\n  def cancel(self): return 1\n' + body)
        self.commit()
        (self.root / 'moved.py').rename(self.root / 'moved_to.py')  # git never saw this move
        (self.root / 'deleted.py').unlink()
        self.put('edited.rs', 'fn new_name() {}\n')
        skill = self.skill(1)
        found = {item['path']: (item['change'], item.get('new_path'), item['stale'],
                                [s['state'] for s in item['symbols']]) for item in skill['mapped']}
        self.assertEqual(found, {
            'committed.py': ('renamed', 'renamed.py', True, ['present']),
            'moved.py': ('renamed', 'moved_to.py', True, ['present']),
            'deleted.py': ('deleted', None, True, ['removed']),
            'kept.py': (None, None, True, ['present', 'not_found', 'not_found']),
            'edited.rs': ('modified', None, True, ['removed']),
            'never_existed.py': (None, None, True, ['not_found']),
        })
        self.assertEqual(skill['unmapped'], [])

    def test_undeterminable_mappings_are_errors_not_unchanged(self):
        self.start({'src/a.py': 'def f(): pass\n', 'data.bin': b'\0f', '.gitignore': 'ignored.py\n'},
                   [{'path': 'src'}, {'path': 'src/*.py'}, {'path': '../x'}, {'path': 'data.bin', 'symbols': ['f']},
                    {'path': 'ignored.py'}, {'symbols': ['f']}, {'path': 'src/a.py', 'symbols': 'f'}])
        self.put('ignored.py', 'x')
        skill = self.skill(2)
        self.assertEqual(skill['status'], 'error')
        self.assertEqual([item['path'] for item in skill['unsupported']],
                         ['../x', 'covers[5]', 'data.bin', 'ignored.py', 'src', 'src/*.py', 'src/a.py'])

    def test_unchanged_callers_and_observations_follow_only_the_affected_check(self):
        self.start({'policy.py': 'value = 1\n', 'handler.py': 'def cancel(): pass\n',
                    'ledger.py': 'def save(): pass\n', 'other.py': 'cost = 1\n'}, [
            {'path': 'ledger.py', 'role': 'observation', 'symbols': ['save'], 'checks': ['refund']},
            {'path': 'handler.py', 'role': 'caller', 'symbols': ['cancel'], 'checks': ['refund', 'charge']},
            {'path': 'policy.py', 'checks': ['refund']},
            {'path': 'other.py', 'role': 'caller', 'checks': ['charge']}])
        self.assertEqual(self.skill(0)['mapped'], [])
        self.put('policy.py', 'value = 2\n')
        rows = self.skill(1)['mapped']
        self.assertEqual([(row['path'], row.get('role'), row['change']) for row in rows],
                         [('handler.py', 'caller', None), ('ledger.py', 'observation', None),
                          ('policy.py', None, 'modified')])
        self.assertFalse(any(row['stale'] or row['layers'] for row in rows[:2]))
        text = self.run_cli('--skill', 'verify-a', code=1)
        self.assertIn('미변경 호출자 handler.py', text)
        self.assertIn('미변경 최종 관찰 지점 ledger.py', text)
        self.put('policy.py', 'value = 1\n')
        self.put('ledger.py', 'def write(): pass\n')
        caller, observation = self.skill(1)['mapped']
        self.assertEqual((caller['role'], observation['role'], observation['stale']), ('caller', 'observation', True))

    def test_invalid_observation_role_is_not_silently_dropped(self):
        self.start({'a.py': 'value = 1\n'}, [{'path': 'a.py', 'role': 'observaton'}])
        self.assertIn('role', self.skill(2)['unsupported'][0]['reason'])

    def test_bad_markers_do_not_hide_other_skills(self):
        # The manifest keeps verify-b an asset while its record is missing or broken.
        sync = self.start({'a.py': 'x = 1\n', '.agents/skills/verify-b/manifest.json': '{}'}, [{'path': 'a.py'}])
        other = '.agents/skills/verify-b/coverage.json'
        self.git('branch', 'abcdef0')
        for marker in ('0' * 40, 'HEAD', 'abcdef0', None, sync[:6]):
            with self.subTest(marker=marker):
                self.put(other, {'sync_commit': marker, 'covers': [{'path': 'a.py'}]})
                report = self.report(2)
                self.assertEqual([s['status'] for s in report['skills']], ['clean', 'error'])
                self.assertIn('sync_commit', report['skills'][1]['errors'][0])
        self.put(other, '{')
        self.assertEqual(self.report(2)['skills'][1]['status'], 'error')
        (self.root / other).unlink()
        self.assertIn('coverage.json', self.report(2)['skills'][1]['errors'][0])
        self.assertEqual(self.skill(0, '--skill', 'verify-a')['status'], 'clean')
        self.assertTrue(self.report(2, '--skill', 'verify-none')['errors'])
        self.put(other, {'sync_commit': sync})
        skill = self.skill(2, '--skill', 'verify-b')
        self.assertIn('covers', skill['unsupported'][0]['reason'])

    def test_project_models_need_no_skill_and_are_not_product_callers(self):
        record = 'tests/formal/orders/coverage.json'
        sibling = 'tests/formal/stock/model.py'
        self.git('init', '-q')
        uses = 'from app.orders import cancel_order\ncancel_order(1)\n'
        for name, value in {'app/orders.py': 'def cancel_order(key):\n    return key\n', 'app/api.py': uses,
                            'tests/formal/orders/model.py': uses, sibling: uses,
                            'tests/formal/stock/coverage.json': {}}.items():
            self.put(name, value)
        sync = self.commit()
        self.put(record, {'sync_commit': sync, 'covers': [{'path': 'app/orders.py'}]})
        self.put('tests/formal/stock/coverage.json', {'sync_commit': sync, 'covers': [{'path': sibling}]})
        self.commit()
        self.assertEqual(self.skill(0, '--subsystem', 'orders')['caller_candidates'], [])

        self.put('app/orders.py', 'def cancel_order(key):\n    return None\n')
        self.put(record, {'sync_commit': sync, 'covers': [{'path': 'app/orders.py'}], 'note': 'edited'})
        skill = self.skill(1, '--subsystem', 'orders')
        self.assertEqual(skill, self.skill(1, '--skill', 'verify-orders'))
        self.assertEqual((skill['skill'], [item['path'] for item in skill['mapped']], skill['unmapped']),
                         ('verify-orders', ['app/orders.py'], []))
        self.assertEqual([item['path'] for item in skill['caller_candidates']], ['app/api.py'])

        # Records are bookkeeping; another target's model is still a change to look at.
        self.put(sibling, uses + '# changed\n')
        self.assertEqual([item['path'] for item in self.skill(1, '--subsystem', 'orders')['unmapped']], [sibling])
        self.assertEqual([s['skill'] for s in self.report(1)['skills']], ['verify-orders', 'verify-stock'])
        self.assertIn('--subsystem orders', self.run_cli(code=1))

    def test_one_target_has_one_owner_and_guidance_alone_owns_nothing(self):
        self.git('init', '-q')
        self.put('a.py', 'x = 1\n')
        self.put('.agents/skills/verify-orders/SKILL.md', 'guidance\n')
        self.put('.agents/skills/verify-advice/SKILL.md', 'guidance\n')
        self.put('tests/formal/orders/manifest.json', {})
        sync = self.commit()
        # An asset without its record is not silently unchanged.
        skill = self.skill(2)
        self.assertEqual(skill['skill'], 'verify-orders')
        self.assertIn('tests/formal/orders/coverage.json', skill['errors'][0])

        self.put('tests/formal/orders/coverage.json', {'sync_commit': sync, 'covers': [{'path': 'a.py'}]})
        self.assertEqual(self.skill(0)['skill'], 'verify-orders')

        self.put('.agents/skills/verify-orders/coverage.json', {'sync_commit': sync, 'covers': [{'path': 'a.py'}]})
        for args in ((), ('--subsystem', 'orders')):
            with self.subTest(args=args):
                report = self.report(2, *args)
                self.assertEqual(report['skills'], [])
                self.assertTrue(report['errors'])

    def test_unresolved_merge_conflict_stays_a_review_candidate(self):
        self.git('init', '-q')
        self.put('a.py', 'x = 1\n')
        sync = self.commit()
        self.put('tests/formal/a/coverage.json', {'sync_commit': sync, 'covers': [{'path': 'a.py'}]})
        self.commit()
        self.git('checkout', '-qb', 'side')
        self.put('a.py', 'x = 2\n')
        self.commit()
        self.git('checkout', '-q', '-')
        self.put('a.py', 'x = 3\n')
        self.commit()
        merge = subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@t', 'merge', 'side'],
                               cwd=self.root, env=self.env, capture_output=True)
        self.assertEqual(merge.returncode, 1, merge.stderr)
        # Resolving the text back to the synced content in the work tree does not resolve the index.
        self.put('a.py', 'x = 1\n')
        item, = self.skill(1)['mapped']
        self.assertEqual((item['path'], item.get('conflict')), ('a.py', True))

    def test_running_from_the_reviewed_repository_writes_no_cache(self):
        scripts = {f'scripts/{name}': SCRIPT.with_name(name).read_bytes()
                   for name in ('formal_sync.py', 'formal_contract.py')}
        self.git('init', '-q')
        for name, value in {**scripts, 'a.py': 'x = 1\n'}.items():
            self.put(name, value)
        sync = self.commit()
        self.put('tests/formal/a/coverage.json', {'sync_commit': sync, 'covers': [{'path': 'a.py'}]})
        self.commit()
        env = {key: value for key, value in self.env.items()
               if key not in ('PYTHONDONTWRITEBYTECODE', 'PYTHONPYCACHEPREFIX')}
        proc = subprocess.run([sys.executable, 'scripts/formal_sync.py', '--json'], cwd=self.root, env=env,
                              capture_output=True, encoding='utf-8')
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(list(self.root.rglob('__pycache__')), [])

    def test_sync_commit_outside_current_history_is_flagged(self):
        self.start({'a.py': 'x = 1\n'}, [{'path': 'a.py'}])
        self.git('checkout', '-qb', 'side')
        self.put('a.py', 'x = 2\n')
        side = self.commit()
        self.git('checkout', '-q', '-')
        self.put(A, {'sync_commit': side, 'covers': [{'path': 'a.py'}]})
        skill = self.skill(1)
        self.assertEqual(skill['mapped'][0]['change'], 'modified')
        self.assertTrue(skill['warnings'])

    def test_outside_git_is_an_error(self):
        self.assertTrue(self.report(2)['errors'])

    MARKET = ('class DatasetData:\n'
              '    """Paper market data."""\n'
              '\n'
              '    def close_date(\n'
              '        self, market,\n'
              '    ):\n'
              '        return self._window(market)\n'
              '\n'
              '    def session_hours(self):\n'
              '        return 1\n'
              '\n'
              '    def _window(self, market):\n'
              '        return market\n')

    def interface_project(self):
        """A consumer that knows only its own protocol, never the changed module."""
        return self.start({
            'app/market.py': self.MARKET,
            'app/broker.py': ('class Data(Protocol):\n'
                              '    def close_date(self, market): ...\n'
                              'class Broker:\n'
                              '    def holdings(self):\n'
                              "        return self._data.close_date('US')\n"),
            'app/batch.py': "def run(job):\n    return job.data.close_date ('KR')\n",
            # None of these calls the changed method.
            'app/view.py': 'def show(summary):\n    return summary.close_date\n',
            'app/note.py': '# data.close_date() moved\nLABEL = "close_date"\n',
            'app/hours.py': 'def hours(data):\n    return data.session_hours() + data._window(1)\n',
            '.agents/skills/verify-a/conformance.py': 'DatasetData().close_date(1)\n',
            '.gitignore': 'vendor/\n'},
            [{'path': 'app/market.py', 'symbols': ['DatasetData']},
             {'path': 'app/broker.py', 'symbols': ['holdings']}])

    def test_changed_method_lists_unchanged_callers_apart_from_declared_mappings(self):
        self.interface_project()
        self.assertEqual(self.skill(0)['caller_candidates'], [])
        self.put('app/market.py', self.MARKET.replace('return self._window(market)', 'return None'))
        self.put('vendor/copy.py', 'data.close_date(1)\n')
        skill = self.skill(1)
        reference = [{'name': 'close_date', 'source': 'app/market.py'}]
        self.assertEqual(skill['caller_candidates'], [
            {'path': 'app/batch.py', 'declared': False, 'references': reference},
            {'path': 'app/broker.py', 'declared': True, 'references': reference}])
        self.assertEqual([item['path'] for item in skill['mapped']], ['app/market.py'])
        self.assertEqual(skill['omitted_references'], [])
        text = self.run_cli(code=1)
        self.assertIn('app/broker.py [대응에 있음]: close_date (app/market.py)', text)
        self.assertIn('app/batch.py [대응에 없음]', text)

    def test_comments_docstrings_and_private_helpers_start_no_caller_search(self):
        self.interface_project()
        self.put('app/market.py', self.MARKET.replace('Paper market data.', 'Simulated data.')
                 .replace('        return self._window', '        # explained\n        return self._window')
                 .replace('        return market\n', '        return market.upper()\n'))
        skill = self.skill(1)
        self.assertEqual((skill['mapped'][0]['change'], skill['caller_candidates']), ('modified', []))

    def test_only_unreadable_new_private_state_leaves_the_class_users_out(self):
        source = ('class Broker:\n'
                  '    def __init__(self):\n'
                  '        self._limit = 1\n'
                  '    def _check(self):\n'
                  '        return self._limit\n'
                  '    @property\n'
                  '    def ready(self):\n'
                  '        return True\n')
        self.start({'broker.py': source, 'use.py': 'from broker import Broker\nBroker().submit()\n'},
                   [{'path': 'broker.py'}])

        def state(line):
            return source.replace('self._limit = 1\n', f'self._limit = 1\n        {line}\n')

        added = state('self._joined: dict[str, int | None] = {}  # filled by join')
        # The new public method's own callers are still searched for; nothing here calls it but use.py.
        for case, changed, listed in (
                ('state for a new method', added + '    def submit(self):\n        return self._joined\n',
                 [['submit']]),
                ('state alone', added, []),
                ('new private helper', added + '    def _join(self):\n        return self._joined\n', []),
                ('existing value changed', source.replace('= 1\n', '= 0\n'), [['Broker']]),
                ('existing state reset again', state('self._limit = None'), [['Broker']]),
                ('initializer runs code', state('self._joined = connect()'), [['Broker']]),
                ('public attribute', state('self.joined = None'), [['Broker']]),
                ('initializer signature', added.replace('(self):\n        self._limit', '(self, key):\n        self._limit'),
                 [['Broker']]),
                ('parent may read it', added.replace('class Broker:', 'class Broker(Base):'), [['Broker']]),
                ('private helper now reads it', added.replace('return self._limit\n', 'return self._joined\n'),
                 [['Broker']]),
                ('dunder hook added', added + '    def __bool__(self):\n        return False\n', [['Broker']]),
                ('property now reads it', added.replace('return True', 'return not self._joined'), [['Broker']])):
            with self.subTest(case):
                self.put('broker.py', changed)
                self.assertEqual([[reference['name'] for reference in item['references']]
                                  for item in self.skill(1)['caller_candidates']], listed)

    def test_removed_method_still_finds_its_remaining_callers(self):
        self.interface_project()
        start = self.MARKET.index('    def close_date')
        end = self.MARKET.index('    def session_hours')
        self.put('app/market.py', self.MARKET[:start] + self.MARKET[end:])
        self.assertEqual([item['path'] for item in self.skill(1)['caller_candidates']],
                         ['app/batch.py', 'app/broker.py'])

    def test_definitions_and_calls_are_read_per_language(self):
        sources = {
            'money.py': 'def round_price(value):\n    return value\n',
            'web/fees/index.ts': 'export function computeFee(value: number) {\n  return value\n}\n',
            'web/broker.ts': ('export class Broker {\n  async submitOrder(id: string): Promise<void> {\n'
                              '    await send(id)\n  }\n}\n'),
            'pay/ledger.go': ('package pay\nfunc postEntry(v int) int {\n\treturn v\n}\n'
                              'func (l *Ledger) Record(v int) int {\n\treturn v\n}\n'),
            'src/book.rs': 'impl Book {\n    pub fn record_sale(&self) -> u32 {\n        1\n    }\n}\n',
            'kt/Orders.kt': 'class Orders {\n    fun refundOrder(id: String) {\n        send(id)\n    }\n}\n'}
        callers = {
            'use_money.py': 'from money import round_price\nround_price(1)\n',
            'web/checkout.ts': "import { computeFee } from './fees'\ncomputeFee(1)\n",
            'web/page.ts': 'await this.broker.submitOrder(id)\n',
            'pay/api.go': 'package pay\nfunc Api(l *Ledger) int { return postEntry(1) }\n',
            'server/handler.go': 'package server\nfunc Handle() { ledger.Record(1) }\n',
            'src/shop.rs': 'fn sell(book: &Book) { book.record_sale(); }\n',
            'kt/Screen.kt': 'fun refund(orders: Orders) { orders.refundOrder("1") }\n'}
        strangers = {
            # The same names without the import, outside the package or in another language.
            'own_money.py': 'def round_price(value):\n    return 0\nround_price(2)\n',
            'web/own.ts': 'computeFee(2)\n',
            'other/api.go': 'package other\nfunc Api() int { return postEntry(1) }\n',
            'script.py': 'book.record_sale()\norders.refundOrder(1)\n'}
        self.start({**sources, **callers, **strangers}, [{'path': path} for path in sources])
        for path, source in sources.items():
            body = {'web/broker.ts': ('send(id)', 'send(id, true)'), 'kt/Orders.kt': ('send(id)', 'send(id, true)'),
                    'src/book.rs': ('        1\n', '        2\n')}.get(path)
            changed = source.replace(*body) if body else source.replace('return value', 'return value + 1').replace(
                'return v\n', 'return v + 1\n')
            self.assertNotEqual(changed, source, path)
            self.put(path, changed)
        self.assertEqual([item['path'] for item in self.skill(1)['caller_candidates']], sorted(callers))

    def test_names_used_everywhere_are_reported_as_omitted_instead_of_listed(self):
        users = {f'users/u{number}.py': 'item.refresh_all()\n' for number in range(21)}
        self.start({'cache.py': 'class Cache:\n    def refresh_all(self):\n        return 1\n', **users},
                   [{'path': 'cache.py'}])
        self.put('cache.py', 'class Cache:\n    def refresh_all(self):\n        return 2\n')
        skill = self.skill(1)
        self.assertEqual(skill['caller_candidates'], [])
        self.assertEqual(skill['omitted_references'], [{'source': 'cache.py', 'name': 'refresh_all', 'files': 21}])
        self.assertIn('refresh_all 사용 파일 21개', self.run_cli(code=1))

    def test_common_module_stem_keeps_package_qualified_imports_and_reports_other_hits(self):
        others = {f'tests/t{i}.py': 'from assets.app import create_app\ncreate_app()\n' for i in range(21)}
        self.start({'src/trader/app.py': 'def create_app():\n    return 1\n',
                    'server.py': 'from trader.app import create_app as start\nstart()\n',
                    'api.py': 'from trader.app import status, create_app\ncreate_app()\n',
                    'alias.py': 'from assets.app import make as create_app\ncreate_app()\n', **others},
                   [{'path': 'src/trader/app.py'}])
        self.put('src/trader/app.py', 'def create_app():\n    return 2\n')
        skill = self.skill(1)
        self.assertEqual([row['path'] for row in skill['caller_candidates']], ['api.py', 'server.py'])
        self.assertEqual(skill['omitted_references'], [
            {'source': 'src/trader/app.py', 'name': 'create_app', 'files': 22}])

    def test_evaluation_counts_discovered_callers_and_keeps_scoring_older_reports(self):
        before = self.interface_project()
        # The mapped baseline must be the commit under review, as a stored report records it.
        self.put(A, {'sync_commit': before, 'covers': [{'path': 'app/market.py'}]})
        self.put('app/market.py', self.MARKET.replace('return self._window(market)', 'return None'))
        after = self.commit()
        report = json.loads(self.run_cli('--json', code=1))
        self.put('.work/sync.json', report)
        for skill in report['skills']:
            del skill['caller_candidates']
        self.put('.work/older.json', report)
        self.put('.work/evidence.md', 'confirmed\n')
        self.put('.work/review.json', {'reviewer': 'r', 'findings': []})
        case = {'id': 'known', 'skill': 'verify-a', 'before': before, 'after': after, 'report': 'sync.json',
                'review': 'review.json', 'evidence': ['evidence.md'], 'verdicts': {},
                'mismatches': [{'id': 'm1', 'code': ['app/market.py', 'app/broker.py'],
                                'model': ['app/market.py']}]}
        found = self.evaluate(1, case)['summary']['candidates']
        self.assertEqual((found['mapped'], found['missed_files'], found['discovered_files'],
                          found['extra_files'], found['extra_discovered']),
                         (['known/m1'], [], ['known/m1:app/broker.py'], 1, 1))
        older = self.evaluate(1, {**case, 'report': 'older.json'})['summary']['candidates']
        self.assertEqual((older['missed_files'], older['discovered_files']), (['known/m1:app/broker.py'], []))

        # A changed file removed from mapped must not count as an unchanged candidate.
        skill, = report['skills']
        skill['mapped'].clear()
        skill['caller_candidates'] = [{'path': 'app/market.py', 'declared': True,
                                       'references': [{'name': 'close_date', 'source': 'app/market.py'}]}]
        self.put('.work/bad.json', report)
        self.assertIn('호출 후보', str(self.evaluate(2, {**case, 'report': 'bad.json'})['errors']))

    def known_change(self):
        """A reviewed change with a kept symbol, a new caller and an unchanged file; return its case."""
        before = self.start({'.gitignore': '.work/\n', 'src/a.py': 'def cancel(): pass\n',
                             'src/b.py': 'LIMIT = 1\n', 'model.py': 'STATE = 0\n'},
                            [{'path': 'src/a.py', 'symbols': ['cancel']}])
        self.put('src/a.py', 'def cancel(): return 1\n')
        self.put('src/caller.py', 'cancel()\n')
        after = self.commit()
        self.put('.work/sync.json', self.run_cli('--json', '--skill', 'verify-a', code=1))
        # Record paths are relative to the evaluation file, code and model paths to the repository.
        self.put('.work/evidence.md', 'confirmed\n')
        self.put('.work/review.json', {'reviewer': 'r', 'findings': [
            {'id': 'f1', 'code': ['src/a.py'], 'model': ['model.py'], 'claim': 'cancel now returns early'},
            {'id': 'f2', 'code': ['src/a.py'], 'model': [], 'claim': 'lock is no longer held'}]})
        mismatch = lambda name, *paths: {'id': name, 'code': list(paths), 'model': ['model.py']}
        return {'id': 'known', 'skill': 'verify-a', 'before': before, 'after': after,
                'report': 'sync.json', 'review': 'review.json', 'evidence': ['evidence.md'],
                'mismatches': [mismatch('m1', 'src/a.py'), mismatch('m2', 'src/a.py', 'src/b.py'),
                               mismatch('m3', 'src/caller.py')],
                'verdicts': {'f1': 'm1', 'f2': None}}

    def evaluate(self, code, *cases):
        self.put('.work/eval.json', {'version': 1, 'adjudicator': 'owner', 'cases': list(cases)})
        return json.loads(self.run_cli('--evaluate', '.work/eval.json', code=code))

    def test_evaluation_separates_listed_files_from_understood_meaning(self):
        known = self.known_change()
        self.put(A, {'sync_commit': known['after'], 'covers': [{'path': 'src/a.py', 'symbols': ['cancel']}]})
        self.put('src/a.py', 'def cancel(): return 1  # same behavior\n')
        after = self.commit()
        self.put('.work/control.json', self.run_cli('--json', code=1))
        self.put('.work/control-review.json', {'reviewer': 'r', 'findings': [
            {'id': 'f1', 'code': ['src/a.py'], 'model': [], 'claim': 'comment changes the rule'}]})
        control = {**known, 'id': 'control', 'before': known['after'], 'after': after,
                   'report': 'control.json', 'review': 'control-review.json',
                   'mismatches': [], 'verdicts': {'f1': None}}
        index = (self.root / '.git/index').read_bytes()
        result = self.evaluate(1, known, control)
        self.assertEqual(result['status'], 'review')
        summary = result['summary']
        self.assertEqual((summary['cases'], summary['controls'], summary['mismatches']), (2, 1, 3))
        self.assertEqual(summary['candidates'],
                         {'mapped': ['known/m1', 'known/m2'], 'unmapped_only': ['known/m3'],
                          'missed_files': ['known/m2:src/b.py'], 'discovered_files': [],
                          'extra_files': 1, 'extra_discovered': 0})
        self.assertEqual(summary['meaning'],
                         {'found': 1, 'missed': ['known/m2', 'known/m3'], 'findings': 3,
                          'false_positives': ['control/f1', 'known/f2'],
                          'control_false_positives': ['control/f1'],
                          'same_symbol_false_positives': ['control/f1', 'known/f2']})
        self.assertEqual(self.evaluate(1, control, known)['summary'], summary)
        self.assertEqual((self.root / '.git/index').read_bytes(), index)

    def test_evaluation_ignores_records_but_not_model_changes_in_project_models(self):
        model, record = 'tests/formal/a/model.py', 'tests/formal/a/coverage.json'
        self.git('init', '-q')
        self.put('.gitignore', '.work/\n')
        self.put('src/a.py', 'def cancel(): pass\n')
        self.put(model, 'STATE = 0\n')
        before = self.commit()
        # The record is first committed inside before..after, as when a model is adopted with the change.
        self.put(record, {'sync_commit': before, 'covers': [{'path': 'src/a.py', 'symbols': ['cancel']}]})
        self.put('src/a.py', 'def cancel(): return 1\n')
        self.put(model, 'STATE = 1\n')
        after = self.commit()
        report = json.loads(self.run_cli('--json', '--subsystem', 'a', code=1))
        self.put('.work/sync.json', report)
        # Older reports listed records outside skill folders as ordinary unmapped changes.
        older = json.loads(json.dumps(report))
        older['skills'][0]['unmapped'].append({'path': record, 'change': 'added', 'layers': ['committed']})
        self.put('.work/older.json', older)
        trimmed = json.loads(json.dumps(report))
        trimmed['skills'][0]['unmapped'] = []
        self.put('.work/trimmed.json', trimmed)
        self.put('.work/evidence.md', 'confirmed\n')
        self.put('.work/review.json', {'reviewer': 'r', 'findings': []})
        case = {'id': 'known', 'skill': 'verify-a', 'before': before, 'after': after, 'report': 'sync.json',
                'review': 'review.json', 'evidence': ['evidence.md'], 'verdicts': {},
                'mismatches': [{'id': 'm1', 'code': ['src/a.py'], 'model': [model]}]}
        for name in ('sync.json', 'older.json'):
            with self.subTest(name):
                candidates = self.evaluate(1, {**case, 'report': name})['summary']['candidates']
                self.assertEqual((candidates['mapped'], candidates['missed_files'], candidates['extra_files']),
                                 (['known/m1'], [], 1))
        error, = self.evaluate(2, {**case, 'report': 'trimmed.json'})['errors']
        self.assertIn(model, error)

    def test_evaluation_never_matches_meaning_without_a_verdict(self):
        known = self.known_change()
        # The findings cite the very files of the mismatch, yet were not judged to mean it.
        result = self.evaluate(1, {**known, 'verdicts': {'f1': None, 'f2': None}})
        self.assertEqual(result['summary']['meaning']['missed'], ['known/m1', 'known/m2', 'known/m3'])

    def test_evaluation_reads_preserved_records_outside_the_repository(self):
        known = self.known_change()
        outside = tempfile.TemporaryDirectory(dir=WORK, prefix='formal-sync-records-')
        self.addCleanup(outside.cleanup)
        folder = Path(outside.name)
        for name in ('sync.json', 'review.json', 'evidence.md'):
            (self.root / '.work' / name).rename(folder / name)
        case = {**known, 'mismatches': known['mismatches'][:1], 'verdicts': {'f1': 'm1', 'f2': 'm1'}}
        (folder / 'eval.json').write_text(
            json.dumps({'version': 1, 'adjudicator': 'owner', 'cases': [case]}), encoding='utf-8')
        result = json.loads(self.run_cli('--evaluate', str(folder / 'eval.json'), code=0))
        self.assertEqual((result['status'], result['summary']['meaning']['found']), ('clean', 1))

    def test_repeating_a_case_or_citing_its_findings_cannot_add_evidence(self):
        known = self.known_change()
        duplicate = self.evaluate(2, known, dict(known, id='other'))
        self.assertIn('한 사례', duplicate['errors'][0])
        self.assertIsNone(duplicate['summary'])
        cited = self.evaluate(2, dict(known, evidence=['review.json']))
        self.assertIn('별개', cited['errors'][0])
        self.assertIsNone(cited['summary'])

    def test_evaluation_rejects_answers_not_tied_to_the_recorded_change(self):
        known = self.known_change()
        report = json.loads((self.root / '.work/sync.json').read_text(encoding='utf-8'))
        trimmed = json.loads(json.dumps(report))
        trimmed['skills'][0]['unmapped'] = []
        dirty = json.loads(json.dumps(report))
        dirty['skills'][0]['mapped'][0]['layers'] = ['committed', 'unstaged']
        self.put('.work/trimmed.json', trimmed)
        self.put('.work/dirty.json', dirty)
        for message, change in (
                ('finding ID', {'verdicts': {'f1': 'm1'}}),
                ('mismatch ID', {'verdicts': {'f1': 'm9', 'f2': None}}),
                ('evidence', {'evidence': []}),
                ('파일이 아닙니다', {'evidence': ['none.md']}),
                ('head', {'after': known['before'], 'before': known['after']}),
                ('빠졌습니다', {'report': 'trimmed.json'}),
                ('커밋하지 않은', {'report': 'dirty.json'}),
                ('없는 경로', {'mismatches': [{'id': 'm1', 'code': ['src/typo.py'], 'model': ['model.py']}]}),
                # The model under review is the earlier one; a file added by the change is not it.
                ('없는 경로', {'mismatches': [{'id': 'm1', 'code': ['src/a.py'], 'model': ['src/caller.py']}]}),
                ('바뀐 파일', {'mismatches': [{'id': 'm1', 'code': ['src/b.py'], 'model': ['model.py']}]}),
        ):
            with self.subTest(message):
                result = self.evaluate(2, {**known, **change}, {**known, 'id': 'valid'})
                self.assertIsNone(result['summary'])
                error, = result['errors']
                self.assertIn('known:', error)
                self.assertIn(message, error)


if __name__ == '__main__':
    unittest.main()
