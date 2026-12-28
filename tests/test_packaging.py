"""The image is built from this folder: check what goes in and which versions."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _ignore_patterns():
    lines = (ROOT / ".dockerignore").read_text().splitlines()
    return [ln.strip() for ln in lines if ln.strip() and not ln.strip().startswith("#")]


def _pattern_regex(pattern):
    """Docker's rules: * and ? stay inside one path segment, ** spans folders."""
    out, i = "", 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out, i = out + "(?:.*/)?", i + 3
        elif pattern.startswith("**", i):
            out, i = out + ".*", i + 2
        elif pattern[i] == "*":
            out, i = out + "[^/]*", i + 1
        elif pattern[i] == "?":
            out, i = out + "[^/]", i + 1
        else:
            out, i = out + re.escape(pattern[i]), i + 1
    return re.compile(out)


def _ignored(path):
    """Docker's rules: a pattern applies if it matches the path or a folder above
    it, the last pattern that applies wins, and a leading ! lets a path back in."""
    parts = path.split("/")
    path_and_parents = ["/".join(parts[:n]) for n in range(1, len(parts) + 1)]
    ignored = False
    for pattern in _ignore_patterns():
        regex = _pattern_regex(pattern.lstrip("!").strip("/"))
        if any(regex.fullmatch(p) for p in path_and_parents):
            ignored = not pattern.startswith("!")
    return ignored


def test_secrets_and_junk_stay_out_of_the_image():
    for path in (
        ".git/config",
        ".env",
        ".env.local",
        ".env.production",
        ".envrc",
        "static/.env",
        "templates/.env.local",
        "decipher.db",
        "decipher.db.bak",
        "data/old.db",
        "templates/copy.db",
        "dump.sql",
        "secrets.json",
        "id_rsa",
        "server.pem",
        "docker-compose.yml",
        ".claude/settings.local.json",
        "__pycache__/app.cpython-312.pyc",
        "static/__pycache__/x.pyc",
        "templates/x.pyc",
        ".pytest_cache/v/cache",
        ".ruff_cache/0.1/x",
        "venv/bin/python",
        "tests/test_routes.py",
        "sub/tests/test_x.py",
        "HANDOFF.md",
        "HANDOFF_ANTIGRAVITY_DESIGN.md",
        "docs/HANDOFF.md",
        "SESSION_notes_2026-12-28.md",
        "sub/SESSION_y.txt",
        "NOTES.txt",
        "README.md",
        ".github/workflows/ci.yml",
    ):
        assert _ignored(path), f"{path} would be copied into the image"


def test_everything_the_app_needs_goes_into_the_image():
    # requirements.txt for the build, every module and schema file next to
    # app.py, and every template and static file.
    needed = ["requirements.txt"]
    needed += [p.name for p in ROOT.glob("*.py")] + [p.name for p in ROOT.glob("*.sql")]
    needed += [
        p.relative_to(ROOT).as_posix()
        for folder in ("templates", "static")
        for p in (ROOT / folder).rglob("*")
        if p.is_file() and "__pycache__" not in p.parts
    ]
    assert {"app.py", "seed.py", "schema.sql"} <= set(needed)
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
