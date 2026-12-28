"""Sign-in is limited per account as well as per visitor address.

Two things have to hold together:

1. Guessing. Failed sign-ins used to be counted per address only, so one
   account's four-digit PIN could be tried from many addresses with nothing
   counting the tries against the account. All addresses that have never signed
   in to an account now share one allowance for it.

2. Lockout. A shared allowance alone would let anyone shut a named player out
   by failing on purpose. So an address the player has signed in from before
   is counted by itself: strangers' failures never close the door on it.
"""

import pytest

import app as decipher
from app import app, limiter

WINDOW_SECONDS = 15 * 60
ALLOWED_FAILURES = 10
KNOWN_ADDRESS_SECONDS = 30 * 24 * 3600
REFUSED = [429]


@pytest.fixture
def client():
    app.config["TESTING"] = True
    limiter.reset()
    with app.test_client() as c:
        yield c
    limiter.reset()


_address = iter(range(1, 100_000))


def _fresh_address():
    """A different visitor address every call, so the per-address limit never trips."""
    n = next(_address)
    return f"198.51.{n // 250}.{n % 250 + 1}"


def _register(client, username, pin, address=None):
    r = client.post(
        "/register",
        data={"username": username, "pin": pin},
        headers={"X-Forwarded-For": address or _fresh_address()},
    )
    assert r.status_code == 302, r.data[:200]
    client.get("/logout")


def _login(client, username, pin, address=None):
    return client.post(
        "/login",
        data={"username": username, "pin": pin},
        headers={"X-Forwarded-For": address or _fresh_address()},
    ).status_code


def _strangers_use_up_the_allowance(client, username, tries=ALLOWED_FAILURES + 5):
    return [_login(client, username, "0000") for _ in range(tries)]


# ── 1. Guessing from many addresses ───────────────────────────────────────────


def test_guessing_from_many_addresses_is_capped(client):
    _register(client, "limit_target", "1234")
    codes = [_login(client, "limit_target", "0000") for _ in range(40)]
    # Forty tries from forty addresses: ten are looked at, thirty are refused.
    assert codes == [200] * ALLOWED_FAILURES + REFUSED * 30
    # A stranger with the right PIN does not get through either, or the cap
    # would only stop the wrong guesses.
    assert _login(client, "limit_target", "1234") == 429


def test_other_accounts_are_not_affected(client):
    _register(client, "limit_victim", "1234")
    _register(client, "limit_bystander", "4321")
    _strangers_use_up_the_allowance(client, "limit_victim")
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
    _strangers_use_up_the_allowance(client, "limit_patient")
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
    assert real == ghost == [200] * ALLOWED_FAILURES + REFUSED * 2


def test_address_limit_still_applies_alongside(client):
    """One address trying many different names is still stopped by the address limit."""
    codes = [
        _login(client, f"limit_spray_{i}", "0000", address="203.0.113.50")
        for i in range(6)
    ]
    assert codes == [200] * 5 + REFUSED


# ── 2. Strangers cannot lock a player out ─────────────────────────────────────


def test_strangers_cannot_lock_the_owner_out(client):
    home = _fresh_address()
    _register(client, "limit_owner", "1234", address=home)
    codes = _strangers_use_up_the_allowance(client, "limit_owner")
    assert codes[-1] == 429
    # Strangers are shut out, with or without the right PIN...
    assert _login(client, "limit_owner", "1234") == 429
    # ...the player, from the address they signed up at, is not.
    assert _login(client, "limit_owner", "1234", address=home) == 302


def test_an_address_becomes_known_by_signing_in_not_only_by_signing_up(client):
    _register(client, "limit_mover", "1234")
    school = _fresh_address()
    assert _login(client, "limit_mover", "1234", address=school) == 302
    _strangers_use_up_the_allowance(client, "limit_mover")
    assert _login(client, "limit_mover", "1234") == 429
    assert _login(client, "limit_mover", "1234", address=school) == 302


def test_failing_does_not_make_an_address_known(client):
    _register(client, "limit_prey", "1234")
    attacker = _fresh_address()
    for _ in range(3):
        assert _login(client, "limit_prey", "0000", address=attacker) == 200
    _strangers_use_up_the_allowance(client, "limit_prey")
    assert _login(client, "limit_prey", "1234", address=attacker) == 429


def test_known_for_one_account_is_not_known_for_another(client):
    shared = _fresh_address()
    _register(client, "limit_mine", "1234", address=shared)
    _register(client, "limit_yours", "4321")
    _strangers_use_up_the_allowance(client, "limit_yours")
    assert _login(client, "limit_yours", "4321", address=shared) == 429
    assert _login(client, "limit_mine", "1234", address=shared) == 302


def test_a_known_address_still_has_its_own_limit(client, monkeypatch):
    """Being known is not a free pass to guess: the address gets the same
    allowance, counted by itself."""
    import time

    home = _fresh_address()
    _register(client, "limit_home", "1234", address=home)
    real_time = time.time
    codes = []
    for i in range(ALLOWED_FAILURES + 1):
        # the per-address limit is five tries in ten seconds: let time pass
        monkeypatch.setattr(time, "time", lambda i=i: real_time() + 11 * (i // 5))
        codes.append(_login(client, "limit_home", "0000", address=home))
    assert codes == [200] * ALLOWED_FAILURES + REFUSED
    monkeypatch.setattr(time, "time", lambda: real_time() + 40)
    assert _login(client, "limit_home", "1234", address=home) == 429
    # what happened at that address did not use up the strangers' allowance
    assert _login(client, "limit_home", "1234") == 302


def test_a_claimed_address_in_front_of_the_real_one_is_ignored(client):
    """The proxy adds the real address last; whatever the visitor wrote before
    it must not make them look like the player."""
    home = _fresh_address()
    _register(client, "limit_claim", "1234", address=home)
    _strangers_use_up_the_allowance(client, "limit_claim")
    forged = f"{home}, {_fresh_address()}"
    assert _login(client, "limit_claim", "1234", address=forged) == 429


def test_an_address_is_forgotten_after_thirty_days(client, monkeypatch):
    import time

    home = _fresh_address()
    _register(client, "limit_away", "1234", address=home)
    real_time = time.time

    monkeypatch.setattr(
        time, "time", lambda: real_time() + KNOWN_ADDRESS_SECONDS - 3600
    )
    _strangers_use_up_the_allowance(client, "limit_away")
    assert _login(client, "limit_away", "1234", address=home) == 302

    monkeypatch.setattr(time, "time", lambda: real_time() + 2 * KNOWN_ADDRESS_SECONDS)
    _strangers_use_up_the_allowance(client, "limit_away")
    assert _login(client, "limit_away", "1234", address=home) == 429


# ── One spelling of a name for the lookup and for the count ───────────────────


def test_every_spelling_reaches_the_same_account_and_the_same_count(client):
    _register(client, "Limit_Case", "1234")
    spellings = (
        "LIMIT_CASE",
        "Limit_Case",
        "  limit_case  ",
        "limit_case",
        "\tlimit_CASE\n",
    )
    for name in spellings:
        assert _login(client, name, "1234") == 302  # same account
    for i in range(ALLOWED_FAILURES):
        assert _login(client, spellings[i % len(spellings)], "0000") == 200
    for name in spellings:
        assert _login(client, name, "1234") == 429  # same count


IMPOSSIBLE_NAMES = [
    "ab",  # too short
    "x" * 21,  # too long
    "x" * 5000,
    "bad name",
    "bad-name",
    "limit_nul\x00",
    "limit_é",
    "ｌｉｍｉｔ_wide",
    "limit_K\u212a",  # Kelvin sign, lower-cases to a plain k
    "İstanbul_1",
    "limit'--",
]


def test_impossible_names_are_refused_without_a_lookup(client, monkeypatch):
    """Names sign-up would never accept cannot belong to an account, so
    sign-in answers without asking the database and without keeping them."""
    client.get("/")
    asked = []
    real_db_exec = decipher.db_exec

    def spy(conn, sql, params=()):
        if "FROM users" in sql:
            asked.append(params)
        return real_db_exec(conn, sql, params)

    monkeypatch.setattr(decipher, "db_exec", spy)
    for name in IMPOSSIBLE_NAMES:
        r = client.post(
            "/login",
            data={"username": name, "pin": "0000"},
            headers={"X-Forwarded-For": _fresh_address()},
        )
        assert r.status_code == 200 and b"Unknown callsign." in r.data, name
    assert asked == []
    kept = " ".join(str(k) for k in limiter.storage.storage)
    assert "account:" not in kept and "known-address" not in kept

    # a possible name does reach the database, so the spy is really watching
    _login(client, "limit_possible", "0000")
    assert asked == [("limit_possible",)]


def test_impossible_names_get_no_account_count(client):
    for name in ("bad name", "x" * 5000):
        codes = [_login(client, name, "0000") for _ in range(ALLOWED_FAILURES + 3)]
        assert codes == [200] * (ALLOWED_FAILURES + 3)


@pytest.mark.parametrize(
    "name",
    ["abc", "A_1", "x" * 20, "under_score_", "0digits0", *IMPOSSIBLE_NAMES],
)
def test_sign_in_accepts_exactly_the_names_sign_up_does(client, name):
    limiter.reset()
    r = client.post(
        "/register",
        data={"username": name, "pin": "1234"},
        headers={"X-Forwarded-For": _fresh_address()},
    )
    client.get("/logout")
    signed_up = r.status_code == 302
    assert signed_up == bool(decipher.CALLSIGN.fullmatch(name.strip()))
    assert _login(client, name, "1234") == (302 if signed_up else 200)


def test_a_name_in_the_address_does_not_move_the_count(client):
    """The count follows the name in the form, the one the sign-in itself uses."""
    _register(client, "limit_form", "1234")
    _strangers_use_up_the_allowance(client, "limit_form")
    r = client.post(
        "/login?username=someone_else",
        data={"username": "limit_form", "pin": "1234"},
        headers={"X-Forwarded-For": _fresh_address()},
    )
    assert r.status_code == 429
