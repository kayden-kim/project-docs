from price import charge


def over_limit():
    assert charge(10, 12) == 0, 'over-limit discount must charge zero'


def over_limit_copy():
    assert charge(10, 12) == 0, 'over-limit discount must charge zero'


def exact_limit():
    assert charge(10, 10) == 0, 'equal discount must charge zero'


def partial():
    assert charge(10, 3) == 7, 'partial discount must charge the difference'
