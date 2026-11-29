import pytest

from yt_retry import is_http_403, run_with_one_403_retry


class Status403(Exception):
    status = 403


class Code403(Exception):
    code = 403


def plain403():
    return Exception('ERROR: unable to download video data: HTTP Error 403: Forbidden')


def wrapped403():
    try:
        try:
            raise Status403('inner')
        except Status403 as inner:
            raise RuntimeError('outer wrapper') from inner
    except RuntimeError as e:
        return e


def make_attempt(outcomes):
    calls = []

    def attempt():
        calls.append(1)
        o = outcomes[len(calls) - 1]
        if isinstance(o, BaseException):
            raise o
        return o

    attempt.calls = calls
    return attempt


@pytest.mark.parametrize('make', [lambda: Status403('x'), lambda: Code403('x'), plain403, wrapped403])
def test_is_http_403_positive(make):
    assert is_http_403(make()) is True


@pytest.mark.parametrize('msg', ['HTTP Error 404: Not Found', 'HTTP Error 429: Too Many Requests', 'HTTP Error 4030: x', 'boom'])
def test_is_http_403_negative(msg):
    assert is_http_403(Exception(msg)) is False
    assert is_http_403(ValueError(msg)) is False


def test_cause_loop_guard():
    a, b = Exception('a'), Exception('b')
    a.__cause__ = b
    b.__cause__ = a
    assert is_http_403(a) is False


@pytest.mark.parametrize('make', [plain403, lambda: Status403('x'), wrapped403])
def test_403_then_success(make):
    attempt = make_attempt([make(), 'ok'])
    seen = []
    assert run_with_one_403_retry(attempt, on_retry=seen.append) == 'ok'
    assert len(attempt.calls) == 2
    assert len(seen) == 1


def test_403_without_on_retry():
    attempt = make_attempt([plain403(), 'ok'])
    assert run_with_one_403_retry(attempt) == 'ok'
    assert len(attempt.calls) == 2


def test_403_twice_raises_second():
    second = Exception('second HTTP Error 403: Forbidden')
    attempt = make_attempt([plain403(), second, 'never'])
    seen = []
    with pytest.raises(Exception) as ei:
        run_with_one_403_retry(attempt, on_retry=seen.append)
    assert ei.value is second
    assert len(attempt.calls) == 2
    assert len(seen) == 1


@pytest.mark.parametrize('err', [Exception('HTTP Error 404: Not Found'), ValueError('bad')])
def test_non_403_no_retry(err):
    attempt = make_attempt([err, 'never'])
    seen = []
    with pytest.raises(type(err)):
        run_with_one_403_retry(attempt, on_retry=seen.append)
    assert len(attempt.calls) == 1
    assert seen == []


def test_success_first_time():
    attempt = make_attempt(['ok'])
    seen = []
    assert run_with_one_403_retry(attempt, on_retry=seen.append) == 'ok'
    assert len(attempt.calls) == 1
    assert seen == []
