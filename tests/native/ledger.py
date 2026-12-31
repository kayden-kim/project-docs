"""Example product code for the Hypothesis property."""


class Ledger:
    """Accept each request key once."""

    def __init__(self):
        self._keys = set()

    def accept(self, key):
        if key in self._keys:
            return False
        self._keys.add(key)
        return True
