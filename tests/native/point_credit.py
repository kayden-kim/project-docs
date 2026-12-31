"""Example product code for the rule in PointCredit.tla: each request adds one point, once.

As in the model, a worker reads the balance and writes it in a later transaction. The balance
condition of ADD_POINT is what keeps another worker's write from being lost.
"""

import sqlite3


ADD_POINT = 'UPDATE balance SET points = ?1 + 1 WHERE points = ?1'
SCHEMA = '''
CREATE TABLE IF NOT EXISTS balance (points INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS applied (request TEXT PRIMARY KEY);
INSERT INTO balance SELECT 0 WHERE NOT EXISTS (SELECT 1 FROM balance);
'''


class Worker:
    """One connection. A restart loses what it has read; the database stays."""

    def __init__(self, path):
        # No busy wait: a locked database is an error, never a sleep.
        self.db = sqlite3.connect(path, timeout=0, isolation_level=None)
        self.db.executescript(SCHEMA)

    def read(self, request):
        """The balance to write from, or None when the request is already stored."""
        points, stored = self.db.execute(
            'SELECT points, EXISTS (SELECT 1 FROM applied WHERE request = ?) FROM balance', (request,)).fetchone()
        return None if stored else points

    def write(self, request, seen):
        """Store the point and the request together. False: the balance changed, read again."""
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            if not self.db.execute(ADD_POINT, (seen,)).rowcount:
                return False
            self.db.execute('INSERT INTO applied VALUES (?)', (request,))
        return True

    def close(self):
        self.db.close()
