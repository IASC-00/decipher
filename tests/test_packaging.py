"""The image is built from this folder: check what goes in and which versions."""

import re
from fnmatch import fnmatch
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _ignore_patterns():
    lines = (ROOT / ".dockerignore").read_text().splitlines()
    return [ln.strip() for ln in lines if ln.strip() and not ln.strip().startswith("#")]


def _ignored(path):
    """Close enough to Docker's matching for the flat patterns this file uses."""
    parts = path.split("/")
    for pattern in _ignore_patterns():
        p = pattern.rstrip("/")
        if p.startswith("**/"):
            if any(fnmatch(part, p[3:]) for part in parts):
                return True
        elif fnmatch(parts[0], p) or fnmatch(path, p):
            return True
    return False


def test_secrets_and_junk_stay_out_of_the_image():
    for path in (
        ".git/config",
        ".env",
        ".env.local",
        ".env.production",
        "decipher.db",
        "data/old.db",
        "__pycache__/app.cpython-312.pyc",
        "tests/__pycache__/x.pyc",
        ".pytest_cache/v/cache",
        ".ruff_cache/0.1/x",
        "tests/test_routes.py",
        "HANDOFF.md",
        "HANDOFF_ANTIGRAVITY_DESIGN.md",
        "SESSION_notes_2026-12-28.md",
        "NOTES.txt",
        ".github/workflows/ci.yml",
    ):
        assert _ignored(path), f"{path} would be copied into the image"


def test_everything_the_app_needs_goes_into_the_image():
    needed = ["requirements.txt", "app.py", "seed.py", "schema.sql"]
    needed += [
        str(p.relative_to(ROOT))
        for folder in ("templates", "static")
        for p in (ROOT / folder).rglob("*")
        if p.is_file()
    ]
    assert len(needed) > 20
    for path in needed:
        assert not _ignored(path), f"{path} is needed at runtime but excluded"


def test_every_requirement_is_pinned_to_one_version():
    lines = (ROOT / "requirements.txt").read_text().splitlines()
    reqs = [ln.strip() for ln in lines if ln.strip() and not ln.strip().startswith("#")]
    assert len(reqs) >= 5
    for req in reqs:
        assert re.fullmatch(r"[A-Za-z0-9_.\-]+==[0-9][A-Za-z0-9.]*", req), (
            f"not pinned: {req}"
        )
