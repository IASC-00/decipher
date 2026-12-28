"""Trusting X-Forwarded-For is opt-in.

The header is only safe to believe when a proxy we run puts it there. With the
switch unset the app must ignore it, or anyone who can reach the app directly
could pick their own address and walk around the per-address limits.

The switch is read when the app is imported, so each case runs in its own
interpreter with its own environment.
"""

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

PROBE = """
from werkzeug.middleware.proxy_fix import ProxyFix
from app import app
app.config["TESTING"] = True
codes = []
with app.test_client() as c:
    for i in range(6):
        codes.append(c.post(
            "/login",
            data={"username": f"proxy_probe_{i}", "pin": "0000"},
            headers={"X-Forwarded-For": f"203.0.113.{i + 1}"},
        ).status_code)
print(isinstance(app.wsgi_app, ProxyFix), codes)
"""


def _probe(tmp_path, trust_proxy):
    env = {
        k: v for k, v in os.environ.items() if k not in ("TRUST_PROXY", "DATABASE_URL")
    }
    env["HOME"] = str(tmp_path)
    env["SECRET_KEY"] = "test-secret"  # noqa: S105 - test fixture, not a credential
    if trust_proxy is not None:
        env["TRUST_PROXY"] = trust_proxy
    out = subprocess.run(  # noqa: S603 - fixed arguments, our own interpreter
        [sys.executable, "-c", PROBE],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=True,
    )
    return out.stdout.strip().splitlines()[-1], out.stderr


WARNING = "X-Forwarded-For"


def test_forwarded_address_is_ignored_by_default(tmp_path):
    # Six tries, each claiming a different address. Unset, the claim is ignored,
    # all six count against the one real peer, and the sixth is refused.
    result, log = _probe(tmp_path, None)
    assert result == "False [200, 200, 200, 200, 200, 429]"
    # A proxy in front that nobody told the app about would look just like
    # this, so the log says so, once.
    assert log.count(WARNING) == 1 and "TRUST_PROXY" in log, log


def test_forwarded_address_is_ignored_for_any_value_but_1(tmp_path):
    result, log = _probe(tmp_path, "true")
    assert result == "False [200, 200, 200, 200, 200, 429]"
    assert log.count(WARNING) == 1


def test_forwarded_address_is_used_when_switched_on(tmp_path):
    result, log = _probe(tmp_path, "1")
    assert result == "True [200, 200, 200, 200, 200, 200]"
    assert WARNING not in log
