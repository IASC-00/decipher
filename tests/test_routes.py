"""Basic smoke tests for Decipher routes.

Uses SQLite (no DATABASE_URL set) so no Postgres dependency in CI.
"""

import os
import pytest

os.environ.setdefault("SECRET_KEY", "test-secret")

from app import app


@pytest.fixture
def client():
    app.config["TESTING"] = True
    app.config["SECRET_KEY"] = "test-secret"  # noqa: S105 - test fixture, not a credential
    with app.test_client() as c:
        yield c


def test_ping(client):
    r = client.get("/ping")
    assert r.status_code == 200
    assert r.data == b"ok"


def test_index_loads(client):
    r = client.get("/")
    assert r.status_code == 200


def test_login_page_loads(client):
    r = client.get("/login")
    assert r.status_code == 200


def test_register_page_loads(client):
    r = client.get("/register")
    assert r.status_code == 200


def test_leaderboard_loads(client):
    r = client.get("/leaderboard")
    assert r.status_code == 200


def test_play_requires_auth(client):
    r = client.get("/play", follow_redirects=False)
    assert r.status_code in (302, 401)
