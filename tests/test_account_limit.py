"""Sign-in is limited per account as well as per visitor address.

Before this, failed sign-ins were only counted per address, so one account's
four-digit PIN could be guessed at from many addresses with no limit at all.
"""

import pytest

import app as decipher
from app import app, limiter

WINDOW_SECONDS = 15 * 60
ALLOWED_FAILURES = 10


@pytest.fixture
def client():
    app.config["TESTING"] = True
    limiter.reset()
    with app.test_client() as c:
        yield c
    limiter.reset()


_address = iter(range(1, 10_000))


def _fresh_address():
    """A different visitor address every call, so the per-address limit never trips."""
    n = next(_address)
    return f"198.51.{n // 250}.{n % 250 + 1}"


def _register(client, username, pin):
    r = client.post(
        "/register",
        data={"username": username, "pin": pin},
        headers={"X-Forwarded-For": _fresh_address()},
    )
    assert r.status_code == 302, r.data[:200]
    client.get("/logout")


def _login(client, username, pin):
    return client.post(
        "/login",
        data={"username": username, "pin": pin},
        headers={"X-Forwarded-For": _fresh_address()},
    ).status_code


def test_account_is_limited_across_addresses(client):
    _register(client, "limit_target", "1234")
    codes = [_login(client, "limit_target", "0000") for _ in range(ALLOWED_FAILURES)]
    assert codes == [200] * ALLOWED_FAILURES
    # Every try came from a new address, and the account is still closed.
    assert _login(client, "limit_target", "0000") == 429
    # The right PIN does not get through either, or the limit would mean nothing.
    assert _login(client, "limit_target", "1234") == 429


def test_spelling_of_the_name_does_not_open_a_second_count(client):
    _register(client, "limit_case", "1234")
    for i in range(ALLOWED_FAILURES):
        name = ("LIMIT_CASE", "Limit_Case", "  limit_case  ", "limit_case")[i % 4]
        assert _login(client, name, "0000") == 200
    assert _login(client, "limit_CASE", "1234") == 429


def test_other_accounts_are_not_affected(client):
    _register(client, "limit_victim", "1234")
    _register(client, "limit_bystander", "4321")
    for _ in range(ALLOWED_FAILURES + 1):
        _login(client, "limit_victim", "0000")
    assert _login(client, "limit_victim", "1234") == 429
    assert _login(client, "limit_bystander", "4321") == 302


def test_successful_sign_ins_are_not_counted(client):
    _register(client, "limit_regular", "1234")
    codes = [
        _login(client, "limit_regular", "1234") for _ in range(ALLOWED_FAILURES + 5)
    ]
    assert codes == [302] * (ALLOWED_FAILURES + 5)


def test_a_few_typos_then_the_right_pin_still_gets_in(client):
    _register(client, "limit_typo", "1234")
    for _ in range(ALLOWED_FAILURES - 1):
        assert _login(client, "limit_typo", "0000") == 200
    assert _login(client, "limit_typo", "1234") == 302


def test_lockout_ends_when_the_window_does(client, monkeypatch):
    import time

    _register(client, "limit_patient", "1234")
    for _ in range(ALLOWED_FAILURES):
        _login(client, "limit_patient", "0000")
    assert _login(client, "limit_patient", "1234") == 429

    real_time = time.time
    monkeypatch.setattr(time, "time", lambda: real_time() + WINDOW_SECONDS - 60)
    assert _login(client, "limit_patient", "1234") == 429
    monkeypatch.setattr(time, "time", lambda: real_time() + WINDOW_SECONDS + 1)
    assert _login(client, "limit_patient", "1234") == 302


def test_unknown_names_are_limited_the_same_way(client):
    """A name with no account behaves exactly like a real one, so the limit
    cannot be used to find out which names exist."""
    _register(client, "limit_real", "1234")
    real = [_login(client, "limit_real", "0000") for _ in range(ALLOWED_FAILURES + 2)]
    ghost = [_login(client, "limit_ghost", "0000") for _ in range(ALLOWED_FAILURES + 2)]
    assert real == ghost == [200] * ALLOWED_FAILURES + [429, 429]


def test_blank_name_is_not_one_shared_account(client):
    for _ in range(ALLOWED_FAILURES + 2):
        assert _login(client, "", "0000") == 200


def test_very_long_names_are_still_limited(client):
    name = "x" * 5000
    codes = [_login(client, name, "0000") for _ in range(ALLOWED_FAILURES + 1)]
    assert codes == [200] * ALLOWED_FAILURES + [429]


def test_very_long_names_are_not_kept_whole(client):
    with app.test_request_context(
        "/login", method="POST", data={"username": "x" * 5000}
    ):
        assert len(decipher._login_account_key()) < 100


def test_a_name_in_the_address_does_not_move_the_count(client):
    """The count follows the name in the form, the one the sign-in itself uses."""
    _register(client, "limit_form", "1234")
    for _ in range(ALLOWED_FAILURES):
        _login(client, "limit_form", "0000")
    r = client.post(
        "/login?username=someone_else",
        data={"username": "limit_form", "pin": "1234"},
        headers={"X-Forwarded-For": _fresh_address()},
    )
    assert r.status_code == 429


def test_address_limit_still_applies_alongside(client):
    """One address trying many different names is still stopped by the address limit."""
    codes = [
        client.post(
            "/login",
            data={"username": f"limit_spray_{i}", "pin": "0000"},
            headers={"X-Forwarded-For": "203.0.113.50"},
        ).status_code
        for i in range(6)
    ]
    assert codes == [200] * 5 + [429]
