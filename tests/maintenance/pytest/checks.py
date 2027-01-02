import pytest


class OutOfStock(Exception):
    pass


@pytest.fixture
def database():
    raise ConnectionError('no database')


@pytest.fixture
def lock():
    yield
    raise OSError('lock is still held')


def test_passes():
    assert 1 + 1 == 2


def test_assertion():
    assert 1 + 1 == 3


def test_assertion_with_message():
    assert 1 + 1 == 3, 'total: negative balance'


def test_declared_failure():
    pytest.fail('negative balance')


def test_missing_exception():
    with pytest.raises(ValueError):
        int('1')


def test_wrong_exception_message():
    with pytest.raises(ValueError, match='negative'):
        int('x')


def test_value_error():
    int('x')


def test_custom_error():
    raise OutOfStock('book')


def test_error_while_handling_an_assertion():
    try:
        assert 1 + 1 == 3
    except AssertionError:
        raise RuntimeError('cleanup broke')


def test_assertion_about_an_error():
    try:
        int('x')
    except ValueError as error:
        raise AssertionError('ValueError: must accept x') from error


def test_setup(database):
    pass


def test_teardown(lock):
    pass


def test_assertion_then_teardown(lock):
    assert 1 + 1 == 3


def test_error_then_teardown(lock):
    int('x')


def test_subtests(subtests):
    for value in (2, 3):
        with subtests.test(value=value):
            assert 1 + 1 == value
