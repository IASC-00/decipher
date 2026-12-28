"""Shared test setup. Runs before any test module imports the app.

The app reads its settings when it is imported, so they are set here:
- HOME points at a throwaway folder, because the SQLite file lives under
  ~/.decipher and the tests register players and finish games. They must not
  write into a real database.
- TRUST_PROXY=1 mirrors the live setup (the app sits behind Caddy), so tests can
  play different visitors through X-Forwarded-For. The default, with the switch
  unset, is covered separately in test_proxy_default.py.
"""

import atexit
import os
import shutil
import tempfile
from pathlib import Path

_home = tempfile.mkdtemp(prefix="decipher-tests-")
atexit.register(shutil.rmtree, _home, ignore_errors=True)

os.environ["HOME"] = _home
os.environ["USERPROFILE"] = _home  # where Windows keeps the home folder
if Path.home() != Path(_home):
    raise RuntimeError("tests would write to the real home folder; refusing to run")
os.environ["TRUST_PROXY"] = "1"
os.environ.setdefault("SECRET_KEY", "test-secret")
os.environ.pop("DATABASE_URL", None)
