from price import charge


def over_limit():
    assert charge(10, 12) == 0, 'over-limit discount must charge zero'


def over_limit_copy():
    assert charge(10, 12) == 0, 'over-limit discount must charge zero'


def exact_limit():
    assert charge(10, 10) == 0, 'equal discount must charge zero'


def partial():
    assert charge(10, 3) == 7, 'partial discount must charge the difference'


def stacked_discounts():
    # TODO(민지): 쿠폰 세 장 순서도 추가
    assert charge(charge(10, 4), 4) == 2, 'stacked discounts must both apply'
