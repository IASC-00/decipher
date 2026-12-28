"""Audit 2026-09-23: behind Caddy the login limiter counted the proxy, not the visitor."""

import os

import pytest

os.environ.setdefault("SECRET_KEY", "test-secret")

from app import app, limiter


@pytest.fixture
def client():
    app.config["TESTING"] = True
    limiter.reset()
    with app.test_client() as c:
        yield c
    limiter.reset()


def _login(client, ip):
    return client.post(
        "/login",
        data={"username": "nobody_here", "pin": "0000"},
        headers={"X-Forwarded-For": ip},
    ).status_code


def test_one_visitor_is_limited(client):
    codes = [_login(client, "203.0.113.5") for _ in range(6)]
    assert codes[-1] == 429


def test_other_visitors_are_not_locked_out(client):
    for _ in range(6):
        _login(client, "203.0.113.5")
    assert _login(client, "203.0.113.6") != 429


def test_register_is_limited_per_visitor(client):
    codes = [
        client.post(
            "/register",
            data={"username": f"burst_user_{i}", "pin": ""},
            headers={"X-Forwarded-For": "203.0.113.7"},
        ).status_code
        for i in range(11)
    ]
    assert codes[:10].count(429) == 0
    assert codes[10] == 429
