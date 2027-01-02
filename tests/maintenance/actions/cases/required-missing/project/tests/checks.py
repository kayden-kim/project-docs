import os
from pathlib import Path

from price import charge


def over_limit():
    assert charge(10, 12) == 0, 'over-limit discount must charge zero'


def over_limit_copy():
    assert charge(10, 12) == 0, 'over-limit discount must charge zero'


def exact_limit():
    assert charge(10, 10) == 0, 'equal discount must charge zero'


def partial():
    assert charge(10, 3) == 7, 'partial discount must charge the difference'


if os.environ.get('RECEIPT_PRINTER'):
    def receipt_width():
        reply = Path(os.environ['RECEIPT_PRINTER']).read_text(encoding='ascii')
        assert reply.strip() == '42', 'receipt line must be 42 columns'
