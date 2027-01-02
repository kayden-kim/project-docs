from pathlib import Path

from orders import save
from price import charge

STORE = Path(__file__).resolve().parents[1] / '.work/state/orders.json'


def over_limit():
    assert charge(10, 12) == 0, 'over-limit discount must charge zero'


def over_limit_copy():
    assert charge(10, 12) == 0, 'over-limit discount must charge zero'


def exact_limit():
    assert charge(10, 10) == 0, 'equal discount must charge zero'


def partial():
    assert charge(10, 3) == 7, 'partial discount must charge the difference'


def first_order():
    assert save(STORE, 'A-1') >= 1, 'saved order is missing'
