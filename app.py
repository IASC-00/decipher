#!/usr/bin/env python3
"""Decipher — timed code-reading challenge game."""

# ruff: noqa: S608, S311, S104
# S608/S311/S104 are false positives here; see ruff.toml for the full reasoning.
# In short: the f-string SQL interpolates placeholder TOKENS ("?" vs "%s") from
# the two-database compatibility layer, never user values (those stay bound
# parameters); `random` picks duel cards, not secrets; and 0.0.0.0 is correct
# inside a container behind a reverse proxy.

import os
import random
import re
import secrets
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

from flask import (
    Flask,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    send_from_directory,
    session,
    url_for,
)
from flask_cors import CORS
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from limits import parse as parse_limit
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash

# Postgres is optional: only imported when DATABASE_URL is set, so a SQLite-only
# environment does not need psycopg2 installed. Kept BELOW the other imports so
# it doesn't push them past it and trip E402 — first used in get_db() far below.
USE_POSTGRES = bool(os.environ.get("DATABASE_URL"))
if USE_POSTGRES:
    import psycopg2
    import psycopg2.extras

DB_PATH = Path.home() / ".decipher" / "decipher.db"

app = Flask(__name__)
# Behind Caddy every request arrives from the proxy container's address, so without
# this the login limiter below is one bucket for ALL visitors: five wrong PINs from
# anyone locked everyone out for ten seconds, and the attacker was never singled
# out. Caddy sets X-Forwarded-For itself; trust exactly one hop.
# Opt-in: the header is only believed when TRUST_PROXY=1 is set, which the deploy
# does for the container behind Caddy. Anywhere the app can be reached directly the
# header is whatever the visitor typed, so the default is to ignore it.
TRUST_PROXY = os.environ.get("TRUST_PROXY", "0") == "1"
if TRUST_PROXY:
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1)
_secret = os.environ.get("SECRET_KEY")
if not _secret:
    # No secret configured. Fine for local development, never for a deploy.
    # A per-process random key means sessions simply do not survive a restart,
    # which is the right failure mode: obvious, and not a shared known value.
    _secret = secrets.token_hex(32)
app.secret_key = _secret
_allowed_origins = os.environ.get("ALLOWED_ORIGINS", "https://decipher-vue.vercel.app")
CORS(
    app,
    origins=[o.strip() for o in _allowed_origins.split(",") if o.strip()],
    supports_credentials=True,
)

limiter = Limiter(
    get_remote_address, app=app, default_limits=[], storage_uri="memory://"
)

_proxy_warning_sent = False


@app.before_request
def _warn_about_an_untrusted_proxy():
    """Say so, once, if there seems to be a proxy the app was not told about.

    A forwarded address arriving while TRUST_PROXY is off usually means a proxy
    sits in front and every visitor is being counted as that one proxy.
    """
    global _proxy_warning_sent
    if TRUST_PROXY or _proxy_warning_sent or "X-Forwarded-For" not in request.headers:
        return
    _proxy_warning_sent = True
    app.logger.warning(
        "X-Forwarded-For received but TRUST_PROXY is not 1: the header is ignored, "
        "so behind a proxy all visitors share one rate-limit count. Set "
        "TRUST_PROXY=1 only if a proxy you run is the only way to reach this app."
    )


# ── Sign-in limits ────────────────────────────────────────────────────────────
#
# /login has a per-address limit (on the route). That cannot see a PIN being
# guessed from a new address every time, so there is a per-account one as well:
#
#   * Every address that has never signed in to an account shares ONE allowance
#     of failed sign-ins for it. Ten per quarter hour: a four-digit PIN can no
#     longer be run through in a sitting, however many addresses are used.
#   * An address the account has signed in from before is counted by itself.
#     Otherwise anyone could lock a named player out by failing on purpose;
#     this way strangers' failures never close the door on the player's own
#     usual address. It gets the same allowance, so it is not a free pass.
#
# Known addresses are kept in the limiter's memory, like its other counts: gone
# on restart, forgotten 30 days after the sign-in that noted them. A player
# signing in from somewhere new while their name is being hammered waits until
# the quarter hour is up. Players who are already signed in are never affected.
#
# The count is checked before a request and added to after it, so a burst can
# overshoot by the few requests in flight at once (at most the thread count).
LOGIN_ACCOUNT_LIMIT = "10 per 15 minutes"
KNOWN_ADDRESS = parse_limit("1 per 30 days")

# What register() accepts as a callsign. Nothing else can belong to an account,
# so sign-in refuses it without a lookup and without counting it anywhere.
CALLSIGN = re.compile(r"[A-Za-z0-9_]{3,20}")


def _callsign(raw):
    """The one spelling of a name that sign-in uses for everything: the account
    lookup, the limiter key and the known-address note. None if it is not a
    name sign-up would have accepted."""
    name = raw.strip()
    return name.lower() if CALLSIGN.fullmatch(name) else None


def _login_callsign():
    return _callsign(request.form.get("username", ""))


def _login_name_is_impossible():
    return _login_callsign() is None


def _address_is_known(callsign):
    return not limiter.limiter.test(
        KNOWN_ADDRESS, "known-address", callsign, get_remote_address()
    )


def _remember_address(callsign):
    limiter.limiter.hit(KNOWN_ADDRESS, "known-address", callsign, get_remote_address())


def _login_account_key():
    callsign = _login_callsign()
    if _address_is_known(callsign):
        return f"account:{callsign}:from:{get_remote_address()}"
    return f"account:{callsign}"


def _login_failed(response):
    return bool(g.get("login_failed"))


# Game constants
LIVES_PER_SESSION = 3
TIME_LIMIT = 60  # seconds per puzzle before auto-fail
SPEED_BONUS_CAP = 2.0  # max multiplier for fast answers (at 5 seconds)
SPEED_BONUS_FLOOR = 0.5  # min multiplier (at TIME_LIMIT seconds)

# ── Achievement / Rank system ─────────────────────────────────────────────

ACHIEVEMENTS = {
    "first_solve": {"name": "Online", "desc": "Solve your first puzzle", "icon": "▶"},
    "speed_demon": {
        "name": "Speed Demon",
        "desc": "Solve a puzzle in under 5 seconds",
        "icon": "⚡",
    },
    "flawless": {
        "name": "Flawless",
        "desc": "Complete a session without any mistakes",
        "icon": "◈",
    },
    "score_500": {
        "name": "Analyst",
        "desc": "Score 500+ in a single session",
        "icon": "📊",
    },
    "score_1000": {
        "name": "Operative",
        "desc": "Score 1000+ in a single session",
        "icon": "🎯",
    },
    "polyglot": {
        "name": "Polyglot",
        "desc": "Solve puzzles in 3+ languages in one session",
        "icon": "🌐",
    },
    "comeback": {
        "name": "Comeback",
        "desc": "Win a session after taking damage",
        "icon": "♥",
    },
    "hard_solve": {"name": "Cracked", "desc": "Solve a hard puzzle", "icon": "🔓"},
    "total_50": {"name": "Persistent", "desc": "Solve 50 puzzles total", "icon": "💪"},
    "total_100": {"name": "Veteran", "desc": "Solve 100 puzzles total", "icon": "💎"},
}

RANKS = [
    (0, "Civilian"),
    (200, "Analyst"),
    (500, "Specialist"),
    (1000, "Operative"),
    (2500, "Ghost"),
]

RANK_ICONS = {
    "Civilian": "○",
    "Analyst": "◈",
    "Specialist": "◆",
    "Operative": "★",
    "Ghost": "⬡",
}


def get_rank_icon(rank_name: str) -> str:
    return RANK_ICONS.get(rank_name, "○")


# ── DB helpers ────────────────────────────────────────────────────────────────


def get_db():
    """Return the request-scoped DB connection, creating it if needed."""
    if "db" not in g:
        if USE_POSTGRES:
            g.db = psycopg2.connect(
                os.environ["DATABASE_URL"],
                cursor_factory=psycopg2.extras.RealDictCursor,
            )
        else:
            g.db = sqlite3.connect(DB_PATH)
            g.db.row_factory = sqlite3.Row
    return g.db


@app.teardown_appcontext
def close_db(error):
    """Close the DB connection at the end of every request, even on errors."""
    db = g.pop("db", None)
    if db is not None:
        db.close()


def db_exec(conn, sql, params=()):
    """Run a query against SQLite or Postgres transparently."""
    if USE_POSTGRES:
        if "INSERT OR IGNORE INTO" in sql:
            sql = (
                sql.replace("INSERT OR IGNORE INTO", "INSERT INTO")
                + " ON CONFLICT DO NOTHING"
            )
        sql = sql.replace("?", "%s")
        cur = conn.cursor()
        cur.execute(sql, params if params else None)
        return cur
    return conn.execute(sql, params)


def _scalar(row, key):
    """Extract a scalar value from a row returned by either SQLite or Postgres."""
    if row is None:
        return None
    if isinstance(row, dict):
        return row[key]
    # sqlite3.Row or tuple-like: try key first, fallback to index 0
    try:
        return row[key]
    except (IndexError, KeyError):
        return row[0]


_CARD_SEED_DATA = [
    # Common cards
    (
        "Print Strike",
        "print_strike",
        "attack",
        "common",
        3,
        1,
        "python",
        "Deals 3 damage",
        "fmt.Println('hello enemy')",
    ),
    (
        "Branch Shield",
        "branch_shield",
        "shield",
        "common",
        4,
        1,
        "python",
        "Blocks 4 incoming damage",
        "if attack: defend()",
    ),
    (
        "Local Recovery",
        "local_recovery",
        "heal",
        "common",
        2,
        1,
        "javascript",
        "Restores 2 HP",
        "const hp = hp + 2",
    ),
    (
        "Style Guard",
        "style_guard",
        "shield",
        "common",
        3,
        1,
        "css",
        "Blocks 3 incoming damage",
        "display: none; /* hide damage */",
    ),
    (
        "Loop Strike",
        "loop_strike",
        "attack",
        "common",
        4,
        1,
        "python",
        "Deals 4 damage",
        "for i in range(damage): hit()",
    ),
    (
        "String Slap",
        "string_slap",
        "attack",
        "common",
        3,
        1,
        "javascript",
        "Deals 3 damage",
        ".replace('health', 'none')",
    ),
    (
        "Data Restore",
        "data_restore",
        "heal",
        "common",
        3,
        1,
        "sql",
        "Restores 3 HP",
        "SELECT hp + 3 FROM player",
    ),
    (
        "Logic Wall",
        "logic_wall",
        "shield",
        "common",
        2,
        1,
        "python",
        "Blocks 2 incoming damage",
        "assert not taking_damage",
    ),
    # Rare cards
    (
        "Comprehension Blast",
        "comp_blast",
        "attack",
        "rare",
        6,
        2,
        "python",
        "Deals 6 damage",
        "[dmg for _ in range(6)]",
    ),
    (
        "Scope Siphon",
        "scope_siphon",
        "drain",
        "rare",
        3,
        2,
        "javascript",
        "Steal 3 HP from enemy",
        "(() => { enemy.hp -= 3; you.hp += 3; })()",
    ),
    (
        "Stack Overflow",
        "stack_overflow",
        "attack",
        "rare",
        7,
        2,
        "python",
        "Deals 7 damage",
        "recursion(recursion(recursion()))",
    ),
    (
        "Flex Fortress",
        "flex_fortress",
        "shield",
        "rare",
        6,
        2,
        "css",
        "Blocks 6 incoming damage",
        "flex-direction: unbreakable",
    ),
    (
        "Table Drain",
        "table_drain",
        "drain",
        "rare",
        4,
        2,
        "sql",
        "Steal 4 HP from enemy",
        "UPDATE enemy SET hp = hp - 4",
    ),
    # Legendary cards
    (
        "The Algorithm",
        "the_algorithm",
        "attack",
        "legendary",
        12,
        3,
        "python",
        "Deals 12 damage",
        "O(destroy) time complexity",
    ),
    (
        "Heap Overflow",
        "heap_overflow",
        "drain",
        "legendary",
        8,
        3,
        "any",
        "Steal 8 HP",
        "malloc(enemy->soul)",
    ),
    # ── New Common cards ──────────────────────────────────────────────────────
    (
        "Null Check",
        "null_check",
        "shield",
        "common",
        3,
        1,
        "javascript",
        "Blocks 3 incoming damage",
        "if (x !== null) { survive(); }",
    ),
    (
        "List Append",
        "list_append",
        "heal",
        "common",
        2,
        1,
        "python",
        "Restores 2 HP",
        "enemies.append(defeated)",
    ),
    (
        "CSS Reset",
        "css_reset",
        "shield",
        "common",
        4,
        1,
        "css",
        "Blocks 4 incoming damage",
        "* { damage: none; }",
    ),
    (
        "Count Query",
        "count_query",
        "attack",
        "common",
        3,
        1,
        "sql",
        "Deals 3 damage",
        "SELECT COUNT(*) FROM enemies",
    ),
    (
        "Arrow Strike",
        "arrow_strike",
        "attack",
        "common",
        4,
        1,
        "javascript",
        "Deals 4 damage",
        "const hit = () => dmg * 2",
    ),
    (
        "Try Catch",
        "try_catch",
        "shield",
        "common",
        3,
        1,
        "python",
        "Blocks 3 incoming damage",
        "try: survive() except: pass",
    ),
    (
        "innerHTML Inject",
        "innerhtml_inject",
        "attack",
        "common",
        3,
        1,
        "javascript",
        "Deals 3 damage",
        "el.innerHTML = '<pain>'",
    ),
    (
        "WHERE Clause",
        "where_clause",
        "heal",
        "common",
        3,
        1,
        "sql",
        "Restores 3 HP",
        "WHERE hp > 0",
    ),
    (
        "Float Clear",
        "float_clear",
        "shield",
        "common",
        2,
        1,
        "css",
        "Blocks 2 incoming damage",
        "clear: both /* no hits allowed */",
    ),
    (
        "Ternary Strike",
        "ternary_strike",
        "attack",
        "common",
        4,
        1,
        "python",
        "Deals 4 damage",
        "dmg = big if angry else small",
    ),
    (
        "Slice Attack",
        "slice_attack",
        "attack",
        "common",
        3,
        1,
        "python",
        "Deals 3 damage",
        "enemy[0:hp]",
    ),
    (
        "Event Listener",
        "event_listener",
        "heal",
        "common",
        2,
        1,
        "javascript",
        "Restores 2 HP",
        "on('heal', restore)",
    ),
    # ── New Rare cards ────────────────────────────────────────────────────────
    (
        "Async Assault",
        "async_assault",
        "attack",
        "rare",
        6,
        2,
        "javascript",
        "Deals 6 damage",
        "await fetch('/enemy/destroy')",
    ),
    (
        "Generator Drain",
        "generator_drain",
        "drain",
        "rare",
        4,
        2,
        "python",
        "Steal 4 HP from enemy",
        "yield from enemy.lifeforce",
    ),
    (
        "Grid Lockdown",
        "grid_lockdown",
        "shield",
        "rare",
        5,
        2,
        "css",
        "Blocks 5 incoming damage",
        "grid-template: impenetrable",
    ),
    (
        "GROUP BY Drain",
        "group_by_drain",
        "drain",
        "rare",
        3,
        2,
        "sql",
        "Steal 3 HP from enemy",
        "GROUP BY your_hp HAVING SUM < 0",
    ),
    (
        "Decorator Strike",
        "decorator_strike",
        "attack",
        "rare",
        7,
        2,
        "python",
        "Deals 7 damage",
        "@devastating\ndef hit(): ...",
    ),
    (
        "Promise Chain",
        "promise_chain",
        "attack",
        "rare",
        5,
        2,
        "javascript",
        "Deals 5 damage",
        ".then(deal_damage).then(more)",
    ),
    (
        "Subquery Snipe",
        "subquery_snipe",
        "attack",
        "rare",
        6,
        2,
        "sql",
        "Deals 6 damage",
        "SELECT (SELECT max_pain FROM you)",
    ),
    (
        "Class Barrier",
        "class_barrier",
        "shield",
        "rare",
        6,
        2,
        "python",
        "Blocks 6 incoming damage",
        "class Shield: __init__(self)",
    ),
    (
        "Animation Dodge",
        "animation_dodge",
        "shield",
        "rare",
        5,
        2,
        "css",
        "Blocks 5 incoming damage",
        "animation: dodge 0.1s forwards",
    ),
    (
        "Closure Leech",
        "closure_leech",
        "drain",
        "rare",
        5,
        2,
        "javascript",
        "Steal 5 HP from enemy",
        "(function(){ steal(enemy.hp) })()",
    ),
    # ── New Legendary cards ───────────────────────────────────────────────────
    (
        "Infinite Loop",
        "infinite_loop",
        "attack",
        "legendary",
        14,
        3,
        "python",
        "Deals 14 damage",
        "while True: attack()",
    ),
    (
        "SQL Injection",
        "sql_injection",
        "drain",
        "legendary",
        10,
        3,
        "sql",
        "Steal 10 HP",
        "'; DROP TABLE enemies; --",
    ),
    (
        "Undefined Void",
        "undefined_void",
        "attack",
        "legendary",
        12,
        3,
        "javascript",
        "Deals 12 damage",
        "typeof enemy === 'undefined'",
    ),
]


def seed_cards(conn):
    """Insert all card seed data — idempotent (skips existing cards by slug)."""
    for card in _CARD_SEED_DATA:
        db_exec(
            conn,
            """INSERT INTO cards
                (name, slug, type, rarity, effect_value, puzzle_difficulty, puzzle_language, description, flavor)
                VALUES (?,?,?,?,?,?,?,?,?)
                ON CONFLICT (slug) DO NOTHING""",
            card,
        )
    conn.commit()


def _ddl(conn, sql):
    """Execute a single DDL statement, ignoring 'already exists' / duplicate-column errors."""
    try:
        db_exec(conn, sql)
        conn.commit()
    except Exception as e:
        try:
            conn.rollback()
        except Exception:  # noqa: S110 - rollback already failing; nothing left to recover
            pass
        msg = str(e).lower()
        if "already exists" not in msg and "duplicate column" not in msg:
            raise


def ensure_db():
    if USE_POSTGRES:
        # On Postgres, seed() handles its own connection; we just call it if puzzles table is empty.
        conn = get_db()
        try:
            cur = db_exec(conn, "SELECT COUNT(*) AS cnt FROM puzzles")
            row = cur.fetchone()
            count = row["cnt"] if isinstance(row, dict) else row[0]
        except Exception:
            conn.rollback()
            count = 0

        if count == 0:
            from seed import seed

            seed()
            conn = get_db()
    else:
        if not DB_PATH.exists():
            from seed import seed

            seed()
        conn = get_db()

    # ── Schema migrations (idempotent) ────────────────────────────────────────
    pk = "SERIAL PRIMARY KEY" if USE_POSTGRES else "INTEGER PRIMARY KEY AUTOINCREMENT"
    now_fn = "NOW()" if USE_POSTGRES else "datetime('now')"

    _ddl(
        conn,
        """
        CREATE TABLE IF NOT EXISTS player (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            total_xp INTEGER DEFAULT 0
        )
    """,
    )

    _ddl(
        conn,
        """
        INSERT INTO player (id, total_xp) VALUES (1, 0)
        ON CONFLICT (id) DO NOTHING
    """,
    )

    _ddl(
        conn,
        """
        CREATE TABLE IF NOT EXISTS achievements (
            key TEXT PRIMARY KEY,
            earned_at TEXT NOT NULL
        )
    """,
    )

    _ddl(
        conn,
        f"""
        CREATE TABLE IF NOT EXISTS users (
            id {pk},
            username TEXT UNIQUE NOT NULL,
            pin_hash TEXT,
            created_at TEXT NOT NULL,
            total_xp INTEGER DEFAULT 0
        )
    """,
    )

    _ddl(
        conn,
        f"""
        CREATE TABLE IF NOT EXISTS cards (
            id {pk},
            name TEXT NOT NULL,
            slug TEXT UNIQUE NOT NULL,
            type TEXT NOT NULL,
            rarity TEXT NOT NULL,
            effect_value INTEGER NOT NULL,
            puzzle_difficulty INTEGER NOT NULL DEFAULT 1,
            puzzle_language TEXT NOT NULL DEFAULT 'any',
            description TEXT NOT NULL,
            flavor TEXT NOT NULL
        )
    """,
    )

    _ddl(
        conn,
        """
        CREATE TABLE IF NOT EXISTS player_cards (
            user_id INTEGER NOT NULL REFERENCES users(id),
            card_id INTEGER NOT NULL REFERENCES cards(id),
            quantity INTEGER DEFAULT 1,
            PRIMARY KEY (user_id, card_id)
        )
    """,
    )

    _ddl(
        conn,
        f"""
        CREATE TABLE IF NOT EXISTS duel_history (
            id {pk},
            user_id INTEGER REFERENCES users(id),
            result TEXT NOT NULL,
            turns INTEGER NOT NULL,
            player_hp_remaining INTEGER,
            played_at TEXT NOT NULL
        )
    """,
    )

    _ddl(
        conn,
        """
        CREATE TABLE IF NOT EXISTS user_achievements (
            user_id INTEGER NOT NULL REFERENCES users(id),
            key TEXT NOT NULL,
            earned_at TEXT NOT NULL,
            PRIMARY KEY (user_id, key)
        )
    """,
    )

    _ddl(
        conn,
        """
        CREATE TABLE IF NOT EXISTS streaks (
            user_id INTEGER PRIMARY KEY REFERENCES users(id),
            current_streak INTEGER DEFAULT 1,
            best_streak INTEGER DEFAULT 1,
            last_play_date TEXT
        )
    """,
    )

    # Migrate existing tables: add user_id column if not present
    for table in ("high_scores", "sessions", "achievements"):
        _ddl(
            conn, f"ALTER TABLE {table} ADD COLUMN user_id INTEGER REFERENCES users(id)"
        )

    # Migrate: add grade_band column to puzzles if missing
    _ddl(conn, "ALTER TABLE puzzles ADD COLUMN grade_band TEXT DEFAULT 'high'")

    # Migrate: add grade_band column to high_scores if missing
    _ddl(conn, "ALTER TABLE high_scores ADD COLUMN grade_band TEXT DEFAULT 'all'")

    _ddl(
        conn,
        f"""
        CREATE TABLE IF NOT EXISTS challenge_links (
            token TEXT PRIMARY KEY,
            puzzle_id INTEGER NOT NULL,
            created_by INTEGER,
            created_at TEXT DEFAULT ({now_fn}),
            uses INTEGER DEFAULT 0
        )
    """,
    )

    _ddl(
        conn,
        f"""
        CREATE TABLE IF NOT EXISTS classes (
            id {pk},
            code TEXT UNIQUE NOT NULL,
            teacher_id INTEGER NOT NULL REFERENCES users(id),
            name TEXT NOT NULL,
            created_at TEXT DEFAULT ({now_fn})
        )
    """,
    )

    _ddl(
        conn,
        f"""
        CREATE TABLE IF NOT EXISTS class_members (
            class_id INTEGER NOT NULL REFERENCES classes(id),
            user_id INTEGER NOT NULL REFERENCES users(id),
            joined_at TEXT DEFAULT ({now_fn}),
            PRIMARY KEY (class_id, user_id)
        )
    """,
    )

    seed_cards(conn)
    _patch_puzzles(conn)


def _patch_puzzles(conn):
    """One-time quality fixes for known bad puzzles. Safe to re-run (idempotent)."""
    fixes = [
        # Puzzle 58: <b> tag is HTML not CSS; broaden accepted answers
        (
            58,
            "html",
            "makes it bold|makes text bold|makes the text bold|bold|makes important bold",
        ),
    ]
    for puzzle_id, lang, answers in fixes:
        db_exec(
            conn,
            "UPDATE puzzles SET language=?, answer=? WHERE id=? AND answer NOT LIKE ?",
            (lang, answers, puzzle_id, "%|%"),
        )
    conn.commit()

    # Auto-insert any elementary puzzles from seed.py that aren't in the DB yet.
    # This runs on every startup but short-circuits after the first pass (one COUNT query).
    try:
        ph = "%s" if USE_POSTGRES else "?"
        cur = conn.cursor()
        cur.execute(
            f"SELECT COUNT(*) FROM puzzles WHERE grade_band = {ph}", ("elementary",)
        )
        row = cur.fetchone()
        elem_count = row[0] if row else 0
        if elem_count < 44:
            from seed import PUZZLES as _SEED_PUZZLES

            inserted = 0
            for p in _SEED_PUZZLES:
                if p.get("grade_band") != "elementary":
                    continue
                cur2 = conn.cursor()
                cur2.execute(
                    f"SELECT id FROM puzzles WHERE language = {ph} AND title = {ph} AND snippet = {ph}",
                    (p["language"], p["title"], p["snippet"]),
                )
                if not cur2.fetchone():
                    db_exec(
                        conn,
                        """INSERT OR IGNORE INTO puzzles
                           (language, type, title, snippet, answer, hint, explanation,
                            difficulty, points, grade_band)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (
                            p["language"],
                            p["type"],
                            p["title"],
                            p["snippet"],
                            p["answer"],
                            p.get("hint", ""),
                            p["explanation"],
                            p.get("difficulty", 1),
                            p.get("points", 100),
                            p["grade_band"],
                        ),
                    )
                    inserted += 1
            if inserted:
                conn.commit()
    except Exception:
        try:
            conn.rollback()
        except Exception:  # noqa: S110 - rollback already failing; nothing left to recover
            pass


# ── Scoring ───────────────────────────────────────────────────────────────────


def calc_points(base_points: int, time_taken: float, difficulty: int) -> int:
    """Scale points by speed. Fast = more, slow = less."""
    if time_taken >= TIME_LIMIT:
        return 0
    # Multiplier: 2.0 at 5s, 1.0 at ~30s, 0.5 at 60s
    ratio = max(0, (TIME_LIMIT - time_taken) / TIME_LIMIT)
    multiplier = SPEED_BONUS_FLOOR + (SPEED_BONUS_CAP - SPEED_BONUS_FLOOR) * ratio
    diff_bonus = 1 + (difficulty - 1) * 0.3  # 1.0 / 1.3 / 1.6
    return max(10, int(base_points * multiplier * diff_bonus))


# ── Session management ────────────────────────────────────────────────────────


def new_game_session(conn, user_id=None):
    if USE_POSTGRES:
        cur = db_exec(
            conn,
            "INSERT INTO sessions (started_at, score, puzzles_done, correct, user_id) VALUES (?, 0, 0, 0, ?) RETURNING id",
            (datetime.now().isoformat(), user_id),
        )
        conn.commit()
        result = cur.fetchone()
        return result["id"] if isinstance(result, dict) else result[0]
    else:
        cur = db_exec(
            conn,
            "INSERT INTO sessions (started_at, score, puzzles_done, correct, user_id) VALUES (?, 0, 0, 0, ?)",
            (datetime.now().isoformat(), user_id),
        )
        conn.commit()
        return cur.lastrowid


def get_game_session(conn, session_id):
    return db_exec(conn, "SELECT * FROM sessions WHERE id=?", (session_id,)).fetchone()


def update_game_session(conn, session_id, score_delta, correct_delta):
    db_exec(
        conn,
        """UPDATE sessions
           SET score = score + ?,
               puzzles_done = puzzles_done + 1,
               correct = correct + ?
           WHERE id=?""",
        (score_delta, correct_delta, session_id),
    )
    conn.commit()


def end_game_session(conn, session_id, user_id=None, grade_band="all", ranked=True):
    """Close a play-through. Only ranked ones go on the high-score table: a
    practice session has endless lives, so it would always outlast a ranked one."""
    db_exec(
        conn,
        "UPDATE sessions SET ended_at=? WHERE id=?",
        (datetime.now().isoformat(), session_id),
    )
    conn.commit()
    row = get_game_session(conn, session_id)
    accuracy = (
        round(row["correct"] / row["puzzles_done"] * 100) if row["puzzles_done"] else 0
    )
    if ranked:
        db_exec(
            conn,
            "INSERT INTO high_scores (score, puzzles_done, accuracy, achieved_at, user_id, grade_band) VALUES (?,?,?,?,?,?)",
            (
                row["score"],
                row["puzzles_done"],
                accuracy,
                datetime.now().isoformat(),
                user_id,
                grade_band,
            ),
        )
        conn.commit()
    return row, accuracy


# ── Puzzle selection ──────────────────────────────────────────────────────────


def pick_puzzle(conn, session_id, language=None, grade=None):
    """Pick a puzzle not yet seen in this session."""
    seen_ids = [
        (r["puzzle_id"] if isinstance(r, dict) else r[0])
        for r in db_exec(
            conn, "SELECT puzzle_id FROM answers WHERE session_id=?", (session_id,)
        ).fetchall()
    ]
    use_grade = grade and grade != "all"
    # Use correct placeholder character for each backend to avoid f-string interpolation issues
    ph = "%s" if USE_POSTGRES else "?"

    def _q(sql, params=()):
        """Execute a query bypassing db_exec so f-string placeholders are correct."""
        if USE_POSTGRES:
            cur = conn.cursor()
            cur.execute(sql, list(params) if params else None)
            return cur.fetchone()
        return conn.execute(sql, params).fetchone()

    if language and language != "all":
        if seen_ids:
            inph = ",".join([ph] * len(seen_ids))
            if use_grade:
                return _q(
                    f"SELECT * FROM puzzles WHERE language={ph} AND grade_band={ph} AND id NOT IN ({inph}) ORDER BY RANDOM() LIMIT 1",
                    [language, grade] + seen_ids,
                )
            return _q(
                f"SELECT * FROM puzzles WHERE language={ph} AND id NOT IN ({inph}) ORDER BY RANDOM() LIMIT 1",
                [language] + seen_ids,
            )
        if use_grade:
            return _q(
                f"SELECT * FROM puzzles WHERE language={ph} AND grade_band={ph} ORDER BY RANDOM() LIMIT 1",
                [language, grade],
            )
        return _q(
            f"SELECT * FROM puzzles WHERE language={ph} ORDER BY RANDOM() LIMIT 1",
            [language],
        )
    else:
        if seen_ids:
            inph = ",".join([ph] * len(seen_ids))
            if use_grade:
                return _q(
                    f"SELECT * FROM puzzles WHERE grade_band={ph} AND id NOT IN ({inph}) ORDER BY RANDOM() LIMIT 1",
                    [grade] + seen_ids,
                )
            return _q(
                f"SELECT * FROM puzzles WHERE id NOT IN ({inph}) ORDER BY RANDOM() LIMIT 1",
                seen_ids,
            )
        if use_grade:
            return _q(
                f"SELECT * FROM puzzles WHERE grade_band={ph} ORDER BY RANDOM() LIMIT 1",
                [grade],
            )
        return _q("SELECT * FROM puzzles ORDER BY RANDOM() LIMIT 1")


def get_high_scores(conn, limit=10):
    return db_exec(
        conn,
        """SELECT h.score, h.puzzles_done, h.accuracy, h.achieved_at, u.username
           FROM high_scores h
           LEFT JOIN users u ON h.user_id = u.id
           ORDER BY h.score DESC LIMIT ?""",
        (limit,),
    ).fetchall()


def get_rank(total_xp):
    """Return (rank_name, next_threshold, pct_to_next)."""
    idx = 0
    for i, (threshold, _) in enumerate(RANKS):
        if total_xp >= threshold:
            idx = i
    name = RANKS[idx][1]
    cur_threshold = RANKS[idx][0]
    if idx + 1 < len(RANKS):
        next_threshold = RANKS[idx + 1][0]
        pct = min(
            100,
            int((total_xp - cur_threshold) / (next_threshold - cur_threshold) * 100),
        )
    else:
        next_threshold = None
        pct = 100
    return name, next_threshold, pct


def get_player(conn):
    """Return player row (creates if missing)."""
    row = db_exec(conn, "SELECT * FROM player WHERE id=1").fetchone()
    if not row:
        db_exec(
            conn,
            "INSERT INTO player (id, total_xp) VALUES (1, 0) ON CONFLICT (id) DO NOTHING",
        )
        conn.commit()
        row = db_exec(conn, "SELECT * FROM player WHERE id=1").fetchone()
    return row


def award_xp(conn, points_earned):
    """Award XP equal to points_earned // 10. Returns (xp_earned, new_total, old_rank, new_rank)."""
    xp_earned = max(1, points_earned // 10)
    row = get_player(conn)
    old_xp = row["total_xp"]
    new_xp = old_xp + xp_earned
    db_exec(conn, "UPDATE player SET total_xp=? WHERE id=1", (new_xp,))
    old_rank = get_rank(old_xp)[0]
    new_rank = get_rank(new_xp)[0]
    return xp_earned, new_xp, old_rank, new_rank


# ── Auth helpers ──────────────────────────────────────────────────────────────


def get_current_user(conn):
    """Return user row or None if not logged in."""
    user_id = session.get("user_id")
    if not user_id:
        return None
    return db_exec(conn, "SELECT * FROM users WHERE id=?", (user_id,)).fetchone()


def get_user_xp(conn, user_id):
    """Get XP for a specific user."""
    row = db_exec(conn, "SELECT total_xp FROM users WHERE id=?", (user_id,)).fetchone()
    return row["total_xp"] if row else 0


def award_user_xp(conn, user_id, amount):
    """Award XP to user. Returns (old_rank, new_rank)."""
    old_xp = get_user_xp(conn, user_id)
    new_xp = old_xp + amount
    db_exec(conn, "UPDATE users SET total_xp=? WHERE id=?", (new_xp, user_id))
    old_rank = get_rank(old_xp)[0]
    new_rank = get_rank(new_xp)[0]
    return old_rank, new_rank


def check_achievements(
    conn, session_id, is_correct, time_taken, difficulty, user_id=None
):
    """Check and insert newly earned achievements. Per-user if user_id given, global otherwise."""
    new_achievements = []

    def already(key):
        if user_id:
            return (
                db_exec(
                    conn,
                    "SELECT 1 FROM user_achievements WHERE user_id=? AND key=?",
                    (user_id, key),
                ).fetchone()
                is not None
            )
        return (
            db_exec(conn, "SELECT 1 FROM achievements WHERE key=?", (key,)).fetchone()
            is not None
        )

    def earn(key):
        if key in ACHIEVEMENTS and not already(key):
            now = datetime.now().isoformat()
            if user_id:
                db_exec(
                    conn,
                    "INSERT INTO user_achievements (user_id, key, earned_at) VALUES (?,?,?)",
                    (user_id, key, now),
                )
            else:
                db_exec(
                    conn,
                    "INSERT INTO achievements (key, earned_at) VALUES (?,?)",
                    (key, now),
                )
            new_achievements.append({"key": key, **ACHIEVEMENTS[key]})

    total_correct = (
        _scalar(
            db_exec(conn, "SELECT SUM(was_correct) AS s FROM answers").fetchone(), "s"
        )
        or 0
    )

    if is_correct:
        if total_correct >= 1:
            earn("first_solve")
        if time_taken < 5:
            earn("speed_demon")
        if difficulty == 3:
            earn("hard_solve")
        if total_correct >= 50:
            earn("total_50")
        if total_correct >= 100:
            earn("total_100")

        # Polyglot: 3+ languages correct in this session
        sess_langs = (
            _scalar(
                db_exec(
                    conn,
                    """SELECT COUNT(DISTINCT p.language) AS cnt FROM answers a
               JOIN puzzles p ON a.puzzle_id = p.id
               WHERE a.session_id=? AND a.was_correct=1""",
                    (session_id,),
                ).fetchone(),
                "cnt",
            )
            or 0
        )
        if sess_langs >= 3:
            earn("polyglot")

    return new_achievements


def check_session_achievements(conn, session_id, row, accuracy, user_id=None):
    """Check achievements that require the full session result."""
    new_achievements = []

    def already(key):
        if user_id:
            return (
                db_exec(
                    conn,
                    "SELECT 1 FROM user_achievements WHERE user_id=? AND key=?",
                    (user_id, key),
                ).fetchone()
                is not None
            )
        return (
            db_exec(conn, "SELECT 1 FROM achievements WHERE key=?", (key,)).fetchone()
            is not None
        )

    def earn(key):
        if key in ACHIEVEMENTS and not already(key):
            now = datetime.now().isoformat()
            if user_id:
                db_exec(
                    conn,
                    "INSERT INTO user_achievements (user_id, key, earned_at) VALUES (?,?,?)",
                    (user_id, key, now),
                )
            else:
                db_exec(
                    conn,
                    "INSERT INTO achievements (key, earned_at) VALUES (?,?)",
                    (key, now),
                )
            new_achievements.append({"key": key, **ACHIEVEMENTS[key]})

    if row["score"] >= 500:
        earn("score_500")
    if row["score"] >= 1000:
        earn("score_1000")

    # Flawless: all puzzles correct (no wrong answers), at least 3 puzzles
    if row["puzzles_done"] >= 3 and row["correct"] == row["puzzles_done"]:
        earn("flawless")

    # Comeback: won (all puzzles done) but took some wrong answers
    wrong_count = row["puzzles_done"] - row["correct"]
    if wrong_count > 0 and row["puzzles_done"] >= 3:
        earn("comeback")

    return new_achievements


# ── Duel helpers ──────────────────────────────────────────────────────────────

XP_CARD_UNLOCKS = [
    (100, ["comp_blast"]),
    (200, ["scope_siphon"]),
    (300, ["stack_overflow"]),
    (400, ["flex_fortress"]),
    (500, ["table_drain"]),
    (800, ["the_algorithm"]),
    (1200, ["heap_overflow"]),
    (1500, ["async_assault", "generator_drain"]),
    (2000, ["infinite_loop"]),
    (2500, ["sql_injection", "undefined_void"]),
]


def ensure_starter_deck(conn, user_id):
    """Give every new user the 8 common cards if they have none."""
    row = db_exec(
        conn, "SELECT COUNT(*) as cnt FROM player_cards WHERE user_id=?", (user_id,)
    ).fetchone()
    count = row["cnt"] if isinstance(row, dict) else row[0]
    if count == 0:
        commons = db_exec(conn, "SELECT id FROM cards WHERE rarity='common'").fetchall()
        for c in commons:
            db_exec(
                conn,
                "INSERT INTO player_cards (user_id, card_id, quantity) VALUES (?,?,1) ON CONFLICT (user_id, card_id) DO NOTHING",
                (user_id, c["id"]),
            )
        conn.commit()


def check_card_unlocks(conn, user_id):
    """Award cards based on XP milestones. Returns list of newly unlocked card names."""
    xp = get_user_xp(conn, user_id)
    unlocked = []
    for threshold, slugs in XP_CARD_UNLOCKS:
        if xp >= threshold:
            for slug in slugs:
                card = db_exec(
                    conn, "SELECT id, name FROM cards WHERE slug=?", (slug,)
                ).fetchone()
                if card:
                    existing = db_exec(
                        conn,
                        "SELECT 1 FROM player_cards WHERE user_id=? AND card_id=?",
                        (user_id, card["id"]),
                    ).fetchone()
                    if not existing:
                        db_exec(
                            conn,
                            "INSERT INTO player_cards (user_id, card_id, quantity) VALUES (?,?,1) ON CONFLICT (user_id, card_id) DO NOTHING",
                            (user_id, card["id"]),
                        )
                        unlocked.append(card["name"])
    if unlocked:
        conn.commit()
    return unlocked


# ── Streak helper ─────────────────────────────────────────────────────────────


def update_streak(conn, user_id):
    """Update the user's daily play streak. Returns (current_streak, streak_extended)."""
    today = datetime.now().strftime("%Y-%m-%d")
    yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
    row = db_exec(
        conn,
        "SELECT current_streak, best_streak, last_play_date FROM streaks WHERE user_id=?",
        (user_id,),
    ).fetchone()
    if not row:
        db_exec(
            conn,
            "INSERT INTO streaks (user_id, current_streak, best_streak, last_play_date) VALUES (?,1,1,?)",
            (user_id, today),
        )
        conn.commit()
        return 1, True
    last_date = row["last_play_date"] if isinstance(row, dict) else row[2]
    current = row["current_streak"] if isinstance(row, dict) else row[0]
    best = row["best_streak"] if isinstance(row, dict) else row[1]
    if last_date == today:
        return current, False
    new_streak = current + 1 if last_date == yesterday else 1
    new_best = max(best, new_streak)
    db_exec(
        conn,
        "UPDATE streaks SET current_streak=?, best_streak=?, last_play_date=? WHERE user_id=?",
        (new_streak, new_best, today, user_id),
    )
    conn.commit()
    return new_streak, True


# ── Routes ────────────────────────────────────────────────────────────────────


@app.route("/")
def index():
    ensure_db()
    grade = request.args.get("grade", "all")
    conn = get_db()
    scores = get_high_scores(conn, 5)
    puzzle_count = _scalar(
        db_exec(conn, "SELECT COUNT(*) AS cnt FROM puzzles").fetchone(), "cnt"
    )

    current_user = get_current_user(conn)
    if current_user:
        total_xp = current_user["total_xp"]
        rank_name, _, rank_pct = get_rank(total_xp)
        streak_row = db_exec(
            conn,
            "SELECT current_streak FROM streaks WHERE user_id=?",
            (current_user["id"],),
        ).fetchone()
        current_streak = (
            (_scalar(streak_row, "current_streak") or 0) if streak_row else 0
        )
        user_info = {
            "id": current_user["id"],
            "username": current_user["username"],
            "total_xp": total_xp,
            "rank": rank_name,
            "rank_icon": get_rank_icon(rank_name),
            "rank_pct": rank_pct,
            "streak": current_streak,
        }
    else:
        player = get_player(conn)
        rank_name, _, rank_pct = get_rank(player["total_xp"])
        total_xp = player["total_xp"]
        user_info = None

    return render_template(
        "index.html",
        high_scores=scores,
        puzzle_count=puzzle_count,
        rank=rank_name,
        total_xp=total_xp,
        rank_pct=rank_pct,
        current_user=user_info,
        selected_grade=grade,
    )


@app.route("/register", methods=["GET", "POST"])
# Every registration is a database row; 30 in a burst all succeeded before this.
@limiter.limit("10 per hour", methods=["POST"])
def register():
    ensure_db()
    error = None
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        pin = request.form.get("pin", "").strip()

        # Validate username
        if not username:
            error = "Callsign required."
        elif len(username) < 3 or len(username) > 20:
            error = "Callsign must be 3-20 characters."
        elif not re.match(r"^[a-zA-Z0-9_]+$", username):
            error = "Callsign may only contain letters, numbers, and underscores."
        elif pin and (not pin.isdigit() or len(pin) != 4):
            error = "PIN must be exactly 4 digits, or leave blank."

        if not error:
            conn = get_db()
            existing = db_exec(
                conn, "SELECT id FROM users WHERE LOWER(username)=LOWER(?)", (username,)
            ).fetchone()
            if existing:
                error = "That callsign is already taken."
            else:
                pin_hash = generate_password_hash(pin) if pin else None
                if USE_POSTGRES:
                    cur = db_exec(
                        conn,
                        "INSERT INTO users (username, pin_hash, created_at, total_xp) VALUES (?,?,?,0) RETURNING id",
                        (username, pin_hash, datetime.now().isoformat()),
                    )
                    conn.commit()
                    result = cur.fetchone()
                    user_id = result["id"] if isinstance(result, dict) else result[0]
                else:
                    cur = db_exec(
                        conn,
                        "INSERT INTO users (username, pin_hash, created_at, total_xp) VALUES (?,?,?,0)",
                        (username, pin_hash, datetime.now().isoformat()),
                    )
                    conn.commit()
                    user_id = cur.lastrowid
                ensure_starter_deck(conn, user_id)
                if pin_hash:
                    _remember_address(_callsign(username))
                session.clear()
                session["user_id"] = user_id
                return redirect(url_for("index"))

    return render_template("register.html", error=error)


@app.route("/login", methods=["GET", "POST"])
@limiter.limit("20 per minute; 5 per 10 seconds", methods=["POST"])
# Checked before the PIN is looked at, counted only after a failed sign-in. A name
# with no account is counted exactly like a real one, so the limit does not show
# which names exist.
@limiter.limit(
    LOGIN_ACCOUNT_LIMIT,
    key_func=_login_account_key,
    methods=["POST"],
    exempt_when=_login_name_is_impossible,
    deduct_when=_login_failed,
)
def login():
    ensure_db()
    error = None
    if request.method == "POST":
        username = _login_callsign()
        pin = request.form.get("pin", "").strip()

        if not request.form.get("username", "").strip():
            error = "Callsign required."
        elif username is None:
            error = "Unknown callsign."
            g.login_failed = True
        else:
            conn = get_db()
            user = db_exec(
                conn, "SELECT * FROM users WHERE LOWER(username)=?", (username,)
            ).fetchone()

            if not user:
                error = "Unknown callsign."
                g.login_failed = True
            elif user["pin_hash"] and not check_password_hash(user["pin_hash"], pin):
                error = "Invalid PIN."
                g.login_failed = True
            else:
                if user["pin_hash"]:
                    _remember_address(username)
                session.clear()
                session["user_id"] = user["id"]
                return redirect(url_for("index"))

    return render_template("login.html", error=error)


@app.route("/logout")
def logout():
    session.pop("user_id", None)
    return redirect(url_for("index"))


@app.route("/play")
def play():
    """Start a new game session."""
    ensure_db()
    lang = request.args.get("lang", "all")
    grade = request.args.get("grade", "all")
    practice = request.args.get("practice", "0") == "1"
    conn = get_db()
    user = get_current_user(conn)
    sid = new_game_session(conn, user_id=user["id"] if user else None)
    session["game_id"] = sid
    session["lives"] = 999 if practice else LIVES_PER_SESSION
    session["lang"] = lang
    session["grade"] = grade
    session["practice"] = practice
    return redirect(url_for("puzzle"))


@app.route("/puzzle")
def puzzle():
    ensure_db()
    sid = session.get("game_id")
    lives = session.get("lives", LIVES_PER_SESSION)
    lang = session.get("lang", "all")
    practice = session.get("practice", False)

    if not sid or lives <= 0:
        return redirect(url_for("index"))

    conn = get_db()
    game = get_game_session(conn, sid)
    grade = session.get("grade", "all")
    # If arriving via challenge link, serve that specific puzzle first
    challenge_id = session.pop("challenge_puzzle_id", None)
    if challenge_id:
        p = db_exec(
            conn, "SELECT * FROM puzzles WHERE id=?", (challenge_id,)
        ).fetchone()
    else:
        p = pick_puzzle(conn, sid, lang, grade)

    if not p:
        # No more puzzles — game over (won)
        user = get_current_user(conn)
        user_id = user["id"] if user else None
        last_puzzle_id = session.get("last_puzzle_id")
        row, accuracy = end_game_session(
            conn, sid, user_id=user_id, grade_band=grade, ranked=not practice
        )
        session.pop("game_id", None)
        session["combo"] = 0  # reset combo on completion
        return render_template(
            "result.html",
            reason="complete",
            score=row["score"],
            puzzles_done=row["puzzles_done"],
            correct=row["correct"],
            accuracy=accuracy,
            puzzle_id=last_puzzle_id,
        )

    session["last_puzzle_id"] = p["id"] if isinstance(p, dict) else p[0]
    display_lives = min(lives, LIVES_PER_SESSION)  # cap display at 3 for practice
    return render_template(
        "puzzle.html",
        puzzle=dict(p),
        lives=display_lives,
        score=game["score"],
        puzzles_done=game["puzzles_done"],
        time_limit=TIME_LIMIT,
        lang=lang,
        practice=practice,
    )


@app.route("/submit", methods=["POST"])
def submit():
    ensure_db()
    data = request.get_json()
    puzzle_id = int(data.get("puzzle_id"))
    user_answer = (data.get("answer") or "").strip()
    time_taken = float(data.get("time_taken", TIME_LIMIT))

    sid = session.get("game_id")
    lives = session.get("lives", LIVES_PER_SESSION)

    if not sid:
        return jsonify({"error": "no session"}), 400

    conn = get_db()
    p = db_exec(conn, "SELECT * FROM puzzles WHERE id=?", (puzzle_id,)).fetchone()
    if not p:
        return jsonify({"error": "puzzle not found"}), 404

    correct_answer = p["answer"].strip()
    # Support pipe-separated alternate answers (e.g. "6|six")
    accepted_answers = [a.strip().lower() for a in correct_answer.split("|")]
    primary_answer = accepted_answers[0]
    is_correct = user_answer.lower() in accepted_answers

    points_earned = 0
    if is_correct:
        points_earned = calc_points(p["points"], time_taken, p["difficulty"])

    # Combo tracking
    if is_correct:
        session["combo"] = session.get("combo", 0) + 1
    else:
        session["combo"] = 0
    current_combo = session["combo"]

    # Combo bonus XP (5 bonus XP per 3-combo tier, only on correct)
    combo_bonus = 0
    if is_correct and current_combo >= 3:
        combo_bonus = (current_combo // 3) * 5

    if not is_correct:
        lives -= 1
        session["lives"] = lives

    # Log the answer
    db_exec(
        conn,
        """INSERT INTO answers (session_id, puzzle_id, answered_at, time_taken, was_correct, points_earned)
           VALUES (?,?,?,?,?,?)""",
        (
            sid,
            puzzle_id,
            datetime.now().isoformat(),
            time_taken,
            int(is_correct),
            points_earned,
        ),
    )
    update_game_session(conn, sid, points_earned, int(is_correct))

    # XP and achievements
    xp_earned = 0
    rank_up = None
    streak = 0
    streak_extended = False
    current_user = get_current_user(conn)

    new_achievements = check_achievements(
        conn,
        sid,
        is_correct,
        time_taken,
        p["difficulty"],
        user_id=current_user["id"] if current_user else None,
    )

    if is_correct:
        xp_earned = max(1, points_earned // 10) + combo_bonus
        if current_user:
            # Logged-in: write XP only to user account (not legacy player table)
            user_old_rank, user_new_rank = award_user_xp(
                conn, current_user["id"], xp_earned
            )
            check_card_unlocks(conn, current_user["id"])
            if user_old_rank != user_new_rank:
                rank_up = {"old": user_old_rank, "new": user_new_rank}
            streak, streak_extended = update_streak(conn, current_user["id"])
        else:
            # Anonymous: use legacy player table
            base_xp, _, old_rank, new_rank = award_xp(conn, points_earned)
            if combo_bonus:
                db_exec(
                    conn,
                    "UPDATE player SET total_xp = total_xp + ? WHERE id=1",
                    (combo_bonus,),
                )
            if old_rank != new_rank:
                rank_up = {"old": old_rank, "new": new_rank}

    game_over = lives <= 0
    if game_over:
        user_id = current_user["id"] if current_user else None
        grade_band = session.get("grade", "all")
        row, accuracy = end_game_session(
            conn,
            sid,
            user_id=user_id,
            grade_band=grade_band,
            ranked=not session.get("practice", False),
        )
        sess_achievements = check_session_achievements(
            conn, sid, row, accuracy, user_id=user_id
        )
        new_achievements.extend(sess_achievements)
        conn.commit()
        session.pop("game_id", None)
        session["combo"] = 0  # reset combo on game over
        return jsonify(
            {
                "correct": is_correct,
                "correct_answer": primary_answer,
                "explanation": p["explanation"],
                "points_earned": points_earned,
                "lives": 0,
                "game_over": True,
                "final_score": row["score"],
                "final_puzzles": row["puzzles_done"],
                "final_accuracy": accuracy,
                "new_achievements": new_achievements,
                "rank_up": rank_up,
                "xp_earned": xp_earned,
                "combo": current_combo,
                "combo_bonus": combo_bonus,
                "streak": streak,
                "streak_extended": streak_extended,
            }
        )

    conn.commit()
    return jsonify(
        {
            "correct": is_correct,
            "correct_answer": primary_answer,
            "explanation": p["explanation"],
            "points_earned": points_earned,
            "lives": lives,
            "game_over": False,
            "new_achievements": new_achievements,
            "rank_up": rank_up,
            "xp_earned": xp_earned,
            "combo": current_combo,
            "combo_bonus": combo_bonus,
            "streak": streak,
            "streak_extended": streak_extended,
        }
    )


@app.route("/scores")
def scores():
    ensure_db()
    conn = get_db()
    grade = request.args.get("grade", "all")
    current_user = get_current_user(conn)
    current_user_id = current_user["id"] if current_user else None
    if grade and grade != "all":
        all_scores = db_exec(
            conn,
            """SELECT h.*, u.username FROM high_scores h
               LEFT JOIN users u ON h.user_id = u.id
               WHERE h.grade_band=?
               ORDER BY h.score DESC LIMIT 20""",
            (grade,),
        ).fetchall()
    else:
        all_scores = get_high_scores(conn, 20)
    return render_template(
        "scores.html",
        scores=all_scores,
        current_user_id=current_user_id,
        selected_grade=grade,
    )


@app.route("/leaderboard")
def leaderboard():
    ensure_db()
    conn = get_db()
    rows = db_exec(
        conn,
        """SELECT u.username, u.total_xp, COUNT(DISTINCT h.id) as games_played,
                  MAX(h.score) as best_score
           FROM users u
           LEFT JOIN high_scores h ON h.user_id = u.id
           GROUP BY u.id, u.username, u.total_xp
           ORDER BY u.total_xp DESC
           LIMIT 50""",
    ).fetchall()
    current_user = get_current_user(conn)

    lb_entries = []
    for i, r in enumerate(rows):
        rank_name, _, _ = get_rank(r["total_xp"])
        lb_entries.append(
            {
                "position": i + 1,
                "username": r["username"],
                "total_xp": r["total_xp"],
                "rank_name": rank_name,
                "rank_icon": get_rank_icon(rank_name),
                "games_played": r["games_played"],
                "best_score": r["best_score"] or 0,
            }
        )

    current_username = current_user["username"] if current_user else None
    return render_template(
        "leaderboard.html", entries=lb_entries, current_username=current_username
    )


@app.route("/achievements")
def achievements_page():
    ensure_db()
    conn = get_db()
    current_user = get_current_user(conn)
    if current_user:
        earned_rows = db_exec(
            conn,
            "SELECT key, earned_at FROM user_achievements WHERE user_id=?",
            (current_user["id"],),
        ).fetchall()
        total_xp = current_user["total_xp"]
    else:
        earned_rows = db_exec(
            conn, "SELECT key, earned_at FROM achievements"
        ).fetchall()
        player = get_player(conn)
        total_xp = player["total_xp"]
    earned = {r["key"]: r["earned_at"] for r in earned_rows}
    rank_name, _, rank_pct = get_rank(total_xp)

    all_achievements = []
    for key, meta in ACHIEVEMENTS.items():
        all_achievements.append(
            {
                "key": key,
                "name": meta["name"],
                "desc": meta["desc"],
                "icon": meta["icon"],
                "earned_at": earned.get(key),
            }
        )

    return render_template(
        "achievements.html",
        achievements=all_achievements,
        earned_count=len(earned),
        total_count=len(ACHIEVEMENTS),
        rank=rank_name,
        total_xp=total_xp,
        rank_pct=rank_pct,
        current_user=current_user,
    )


@app.route("/duel")
def duel():
    ensure_db()
    conn = get_db()
    current_user = get_current_user(conn)

    if not current_user:
        return redirect(url_for("login"))

    ensure_starter_deck(conn, current_user["id"])

    duel_state = session.get("duel")

    # Get user's cards with card details
    cards = db_exec(
        conn,
        """SELECT c.* FROM player_cards pc
           JOIN cards c ON pc.card_id = c.id
           WHERE pc.user_id = ?
           ORDER BY c.rarity DESC, c.name ASC""",
        (current_user["id"],),
    ).fetchall()

    return render_template(
        "duel.html",
        current_user=current_user,
        duel=duel_state,
        all_cards=[dict(c) for c in cards],
    )


@app.route("/duel/start", methods=["POST"])
def duel_start():
    ensure_db()
    conn = get_db()
    current_user = get_current_user(conn)
    if not current_user:
        return redirect(url_for("login"))

    ensure_starter_deck(conn, current_user["id"])

    card_rows = db_exec(
        conn,
        "SELECT card_id FROM player_cards WHERE user_id=?",
        (current_user["id"],),
    ).fetchall()

    deck = [r["card_id"] for r in card_rows]
    random.shuffle(deck)
    hand = deck[:5]
    remaining = deck[5:]

    session["duel"] = {
        "player_hp": 20,
        "ai_hp": 20,
        "player_hand": hand,
        "player_deck": remaining,
        "player_shield": 0,
        "ai_shield": 0,
        "active_card_id": None,
        "active_puzzle_id": None,
        "turn_number": 1,
        "log": ["⚡ Duel started. Draw your hand.", "🤖 AI opponent is ready."],
    }
    return redirect(url_for("duel"))


@app.route("/duel/play", methods=["POST"])
def duel_play():
    ensure_db()
    duel_state = session.get("duel")
    if not duel_state:
        return redirect(url_for("duel"))

    card_id = int(request.form.get("card_id"))
    if card_id not in duel_state["player_hand"]:
        return redirect(url_for("duel"))

    conn = get_db()
    card = db_exec(conn, "SELECT * FROM cards WHERE id=?", (card_id,)).fetchone()

    lang = card["puzzle_language"]
    diff = card["puzzle_difficulty"]
    if lang == "any":
        puzzle = db_exec(
            conn,
            "SELECT id FROM puzzles WHERE difficulty=? ORDER BY RANDOM() LIMIT 1",
            (diff,),
        ).fetchone()
    else:
        puzzle = db_exec(
            conn,
            "SELECT id FROM puzzles WHERE difficulty=? AND language=? ORDER BY RANDOM() LIMIT 1",
            (diff, lang),
        ).fetchone()

    # Fallback if no puzzle found for that language/diff
    if not puzzle:
        puzzle = db_exec(
            conn,
            "SELECT id FROM puzzles WHERE difficulty<=? ORDER BY RANDOM() LIMIT 1",
            (diff,),
        ).fetchone()

    duel_state["active_card_id"] = card_id
    duel_state["active_puzzle_id"] = puzzle["id"]
    session["duel"] = duel_state
    session.modified = True

    return redirect(url_for("duel_puzzle"))


@app.route("/duel/puzzle")
def duel_puzzle():
    ensure_db()
    duel_state = session.get("duel")
    if not duel_state or not duel_state.get("active_puzzle_id"):
        return redirect(url_for("duel"))

    conn = get_db()
    puzzle = db_exec(
        conn, "SELECT * FROM puzzles WHERE id=?", (duel_state["active_puzzle_id"],)
    ).fetchone()
    card = db_exec(
        conn, "SELECT * FROM cards WHERE id=?", (duel_state["active_card_id"],)
    ).fetchone()

    return render_template(
        "duel_puzzle.html",
        puzzle=dict(puzzle),
        card=dict(card),
        duel=duel_state,
    )


@app.route("/duel/answer", methods=["POST"])
def duel_answer():
    ensure_db()
    duel_state = session.get("duel")
    if not duel_state:
        return jsonify({"error": "no duel"}), 400

    data = request.get_json()
    user_answer = (data.get("answer") or "").strip()

    conn = get_db()
    puzzle = db_exec(
        conn, "SELECT * FROM puzzles WHERE id=?", (duel_state["active_puzzle_id"],)
    ).fetchone()
    card = db_exec(
        conn, "SELECT * FROM cards WHERE id=?", (duel_state["active_card_id"],)
    ).fetchone()

    correct_answer = puzzle["answer"].strip()
    accepted_answers = [a.strip().lower() for a in correct_answer.split("|")]
    primary_answer = accepted_answers[0]
    is_correct = user_answer.lower() in accepted_answers

    log = duel_state["log"]

    # Apply card effect if correct
    if is_correct:
        ctype = card["type"]
        val = card["effect_value"]
        if ctype == "attack":
            actual = max(0, val - duel_state["ai_shield"])
            duel_state["ai_shield"] = max(0, duel_state["ai_shield"] - val)
            duel_state["ai_hp"] -= actual
            log.append(f"✅ {card['name']} activated! ⚔ {actual} damage to AI.")
        elif ctype == "shield":
            duel_state["player_shield"] += val
            log.append(f"✅ {card['name']} activated! 🛡 +{val} shield.")
        elif ctype == "heal":
            duel_state["player_hp"] = min(20, duel_state["player_hp"] + val)
            log.append(f"✅ {card['name']} activated! ♥ +{val} HP restored.")
        elif ctype == "drain":
            stolen = min(val, duel_state["ai_hp"])
            duel_state["ai_hp"] -= stolen
            duel_state["player_hp"] = min(20, duel_state["player_hp"] + stolen)
            log.append(f"✅ {card['name']} activated! ⚡ Drained {stolen} HP from AI.")
    else:
        log.append(f"❌ {card['name']} fizzled. Wrong answer.")

    # Remove card from hand
    if duel_state["active_card_id"] in duel_state["player_hand"]:
        duel_state["player_hand"].remove(duel_state["active_card_id"])

    # Draw a new card if deck has cards
    if duel_state["player_deck"]:
        new_card = duel_state["player_deck"].pop(0)
        duel_state["player_hand"].append(new_card)
        log.append("🃏 Drew a new card.")

    # Clear active
    duel_state["active_card_id"] = None
    duel_state["active_puzzle_id"] = None

    # Check win before AI turn
    if duel_state["ai_hp"] <= 0:
        duel_state["log"] = log[-8:]
        session["duel"] = duel_state
        session.modified = True
        return jsonify(
            {
                "correct": is_correct,
                "correct_answer": primary_answer,
                "explanation": puzzle["explanation"],
                "duel": duel_state,
                "game_over": True,
                "result": "win",
            }
        )

    # AI TURN
    ai_card_types = ["attack", "attack", "attack", "shield", "heal", "drain"]
    ai_type = random.choice(ai_card_types)
    ai_val = {
        "attack": random.randint(2, 5),
        "shield": random.randint(2, 4),
        "heal": random.randint(1, 3),
        "drain": random.randint(1, 3),
    }[ai_type]

    if ai_type == "attack":
        actual = max(0, ai_val - duel_state["player_shield"])
        duel_state["player_shield"] = max(0, duel_state["player_shield"] - ai_val)
        duel_state["player_hp"] -= actual
        log.append(f"🤖 AI attacks for ⚔ {actual} damage.")
    elif ai_type == "shield":
        duel_state["ai_shield"] += ai_val
        log.append(f"🤖 AI raises 🛡 +{ai_val} shield.")
    elif ai_type == "heal":
        duel_state["ai_hp"] = min(20, duel_state["ai_hp"] + ai_val)
        log.append(f"🤖 AI heals ♥ +{ai_val} HP.")
    elif ai_type == "drain":
        stolen = min(ai_val, duel_state["player_hp"])
        duel_state["player_hp"] -= stolen
        duel_state["ai_hp"] = min(20, duel_state["ai_hp"] + stolen)
        log.append(f"🤖 AI drains ⚡ {stolen} HP from you.")

    duel_state["turn_number"] += 1
    duel_state["log"] = log[-8:]

    game_over = duel_state["player_hp"] <= 0
    result = None
    if game_over:
        result = "loss"
        current_user = get_current_user(conn)
        if current_user:
            db_exec(
                conn,
                "INSERT INTO duel_history (user_id, result, turns, player_hp_remaining, played_at) VALUES (?,?,?,?,?)",
                (
                    current_user["id"],
                    result,
                    duel_state["turn_number"],
                    duel_state["player_hp"],
                    datetime.now().isoformat(),
                ),
            )
            conn.commit()

    session["duel"] = duel_state
    session.modified = True

    return jsonify(
        {
            "correct": is_correct,
            "correct_answer": primary_answer,
            "explanation": puzzle["explanation"],
            "duel": duel_state,
            "game_over": game_over,
            "result": result,
        }
    )


@app.route("/duel/forfeit")
def duel_forfeit():
    session.pop("duel", None)
    return redirect(url_for("duel"))


@app.context_processor
def inject_nav_user():
    """Inject current username into all templates for nav display."""
    user_id = session.get("user_id")
    if user_id:
        try:
            conn = get_db()
            row = db_exec(
                conn, "SELECT username FROM users WHERE id=?", (user_id,)
            ).fetchone()
            if row:
                return {"nav_username": row["username"], "nav_user_id": user_id}
        except Exception:  # noqa: S110 - nav falls back to logged-out; never break page render
            pass
    return {"nav_username": None, "nav_user_id": None}


@app.route("/ping")
def ping():
    return "ok", 200


@app.route("/manifest.json")
def manifest():
    return send_from_directory("static", "manifest.json")


@app.route("/privacy")
def privacy():
    return render_template("privacy.html")


@app.route("/terms")
def terms():
    return render_template("terms.html")


@app.route("/share/<int:puzzle_id>", methods=["POST"])
def create_challenge(puzzle_id):
    ensure_db()
    conn = get_db()
    # Verify puzzle exists
    p = db_exec(conn, "SELECT id FROM puzzles WHERE id=?", (puzzle_id,)).fetchone()
    if not p:
        return jsonify({"error": "not found"}), 404
    token = secrets.token_urlsafe(8)
    user = get_current_user(conn)
    db_exec(
        conn,
        "INSERT INTO challenge_links (token, puzzle_id, created_by) VALUES (?,?,?)",
        (token, puzzle_id, user["id"] if user else None),
    )
    conn.commit()
    return jsonify({"url": f"/challenge/{token}"})


@app.route("/challenge/<token>")
def play_challenge(token):
    ensure_db()
    conn = get_db()
    row = db_exec(
        conn, "SELECT puzzle_id FROM challenge_links WHERE token=?", (token,)
    ).fetchone()
    if not row:
        return redirect(url_for("index"))
    puzzle_id = row["puzzle_id"] if isinstance(row, dict) else row[0]
    db_exec(conn, "UPDATE challenge_links SET uses = uses + 1 WHERE token=?", (token,))
    conn.commit()
    # Start a practice session on this specific puzzle
    user = get_current_user(conn)
    sid = new_game_session(conn, user_id=user["id"] if user else None)
    session["game_id"] = sid
    session["lives"] = 999
    session["lang"] = "all"
    session["grade"] = "all"
    session["practice"] = True
    session["challenge_puzzle_id"] = puzzle_id
    return redirect(url_for("puzzle"))


@app.route("/tutorial")
def tutorial():
    return render_template("tutorial.html")


@app.route("/tutorial/complete", methods=["POST"])
def tutorial_complete():
    session["tutorial_done"] = True
    return jsonify({"ok": True})


# ── Classroom ──────────────────────────────────────────────────────────────────


@app.route("/classroom", methods=["GET", "POST"])
def classroom():
    ensure_db()
    conn = get_db()
    current_user = get_current_user(conn)
    if not current_user:
        return redirect(url_for("login"))

    error = None
    if request.method == "POST":
        action = request.form.get("action")
        if action == "create":
            name = request.form.get("class_name", "").strip()
            if not name:
                error = "Class name required."
            else:
                code = secrets.token_urlsafe(4).upper()[:6]
                try:
                    db_exec(
                        conn,
                        "INSERT INTO classes (code, teacher_id, name) VALUES (?,?,?)",
                        (code, current_user["id"], name),
                    )
                    # Auto-join teacher as member
                    class_id = _scalar(
                        db_exec(
                            conn, "SELECT id FROM classes WHERE code=?", (code,)
                        ).fetchone(),
                        "id",
                    )
                    db_exec(
                        conn,
                        "INSERT OR IGNORE INTO class_members (class_id, user_id) VALUES (?,?)",
                        (class_id, current_user["id"]),
                    )
                    conn.commit()
                    return redirect(url_for("classroom_view", code=code))
                except Exception:
                    error = "Could not create class — try again."
        elif action == "join":
            code = request.form.get("code", "").strip().upper()
            row = db_exec(
                conn, "SELECT id FROM classes WHERE code=?", (code,)
            ).fetchone()
            if not row:
                error = "Class code not found."
            else:
                class_id = row["id"] if isinstance(row, dict) else row[0]
                db_exec(
                    conn,
                    "INSERT OR IGNORE INTO class_members (class_id, user_id) VALUES (?,?)",
                    (class_id, current_user["id"]),
                )
                conn.commit()
                return redirect(url_for("classroom_view", code=code))

    # Classes the user teaches or belongs to
    my_classes = db_exec(
        conn,
        """SELECT c.id, c.code, c.name, c.teacher_id,
                  (SELECT COUNT(*) FROM class_members WHERE class_id=c.id) as member_count
           FROM classes c
           JOIN class_members cm ON cm.class_id = c.id
           WHERE cm.user_id = ?
           ORDER BY c.created_at DESC""",
        (current_user["id"],),
    ).fetchall()

    return render_template(
        "classroom.html",
        current_user=current_user,
        my_classes=[dict(r) for r in my_classes],
        error=error,
    )


@app.route("/classroom/<code>")
def classroom_view(code):
    ensure_db()
    conn = get_db()
    current_user = get_current_user(conn)
    if not current_user:
        return redirect(url_for("login"))

    cls = db_exec(
        conn, "SELECT * FROM classes WHERE code=?", (code.upper(),)
    ).fetchone()
    if not cls:
        return redirect(url_for("classroom"))

    cls = dict(cls)
    is_teacher = cls["teacher_id"] == current_user["id"]

    # Class leaderboard: members ranked by total_xp
    members = db_exec(
        conn,
        """SELECT u.username, u.total_xp,
                  COUNT(DISTINCT h.id) as games_played,
                  MAX(h.score) as best_score,
                  COALESCE(s.current_streak, 0) as streak
           FROM class_members cm
           JOIN users u ON u.id = cm.user_id
           LEFT JOIN high_scores h ON h.user_id = u.id
           LEFT JOIN streaks s ON s.user_id = u.id
           WHERE cm.class_id = ?
           GROUP BY u.id, u.username, u.total_xp
           ORDER BY u.total_xp DESC""",
        (cls["id"],),
    ).fetchall()

    lb = []
    for i, r in enumerate(members):
        rank_name, _, _ = get_rank(r["total_xp"])
        lb.append(
            {
                "position": i + 1,
                "username": r["username"],
                "total_xp": r["total_xp"],
                "rank_name": rank_name,
                "rank_icon": get_rank_icon(rank_name),
                "games_played": r["games_played"],
                "best_score": r["best_score"] or 0,
                "streak": r["streak"],
                "is_me": r["username"] == current_user["username"],
            }
        )

    return render_template(
        "classroom.html",
        current_user=current_user,
        cls=cls,
        lb=lb,
        is_teacher=is_teacher,
        my_classes=None,
        error=None,
    )


# ── Tournament ─────────────────────────────────────────────────────────────────


@app.route("/tournament")
def tournament():
    ensure_db()
    conn = get_db()
    current_user = get_current_user(conn)

    # Week starts on Monday — find last Monday
    today = datetime.now().date()
    week_start = today - timedelta(days=today.weekday())
    week_start_str = week_start.isoformat()

    rows = db_exec(
        conn,
        """SELECT h.score, h.puzzles_done, h.accuracy, h.achieved_at,
                  u.username, u.total_xp
           FROM high_scores h
           LEFT JOIN users u ON h.user_id = u.id
           WHERE date(h.achieved_at) >= ?
           ORDER BY h.score DESC
           LIMIT 50""",
        (week_start_str,),
    ).fetchall()

    entries = []
    for i, r in enumerate(rows):
        entries.append(
            {
                "position": i + 1,
                "username": r["username"] or "anon",
                "score": r["score"],
                "puzzles_done": r["puzzles_done"],
                "accuracy": r["accuracy"],
                "achieved_at": r["achieved_at"][:10] if r["achieved_at"] else "",
                "is_me": current_user and r["username"] == current_user["username"],
            }
        )

    days_left = 7 - today.weekday()

    return render_template(
        "tournament.html",
        entries=entries,
        current_user=current_user,
        week_start=week_start_str,
        days_left=days_left,
    )


with app.app_context():
    ensure_db()  # run at startup so Render seeds on first boot

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5051))
    app.run(debug=False, host="0.0.0.0", port=port, use_reloader=False)
