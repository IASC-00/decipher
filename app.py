#!/usr/bin/env python3
"""Decipher — timed code-reading challenge game."""

import json
import math
import os
import sqlite3
from datetime import datetime
from pathlib import Path

from flask import Flask, jsonify, redirect, render_template, request, session, url_for

DB_PATH = Path.home() / ".decipher" / "decipher.db"

app = Flask(__name__)
app.secret_key = "decipher-local-secret-2025"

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


# ── DB helpers ────────────────────────────────────────────────────────────────


def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def ensure_db():
    if not DB_PATH.exists():
        from seed import seed

        seed()
    # Migrate: ensure new tables exist (safe to re-run)
    conn = get_db()
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS player (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            total_xp INTEGER DEFAULT 0
        );
        INSERT OR IGNORE INTO player (id, total_xp) VALUES (1, 0);
        CREATE TABLE IF NOT EXISTS achievements (
            key TEXT PRIMARY KEY,
            earned_at TEXT NOT NULL
        );
    """)
    conn.commit()
    conn.close()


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


def new_game_session(conn):
    cur = conn.execute(
        "INSERT INTO sessions (started_at, score, puzzles_done, correct) VALUES (?, 0, 0, 0)",
        (datetime.now().isoformat(),),
    )
    conn.commit()
    return cur.lastrowid


def get_game_session(conn, session_id):
    return conn.execute("SELECT * FROM sessions WHERE id=?", (session_id,)).fetchone()


def update_game_session(conn, session_id, score_delta, correct_delta):
    conn.execute(
        """UPDATE sessions
           SET score = score + ?,
               puzzles_done = puzzles_done + 1,
               correct = correct + ?
           WHERE id=?""",
        (score_delta, correct_delta, session_id),
    )
    conn.commit()


def end_game_session(conn, session_id):
    conn.execute(
        "UPDATE sessions SET ended_at=? WHERE id=?",
        (datetime.now().isoformat(), session_id),
    )
    conn.commit()
    row = get_game_session(conn, session_id)
    accuracy = (
        round(row["correct"] / row["puzzles_done"] * 100) if row["puzzles_done"] else 0
    )
    # Save to high scores
    conn.execute(
        "INSERT INTO high_scores (score, puzzles_done, accuracy, achieved_at) VALUES (?,?,?,?)",
        (row["score"], row["puzzles_done"], accuracy, datetime.now().isoformat()),
    )
    conn.commit()
    return row, accuracy


# ── Puzzle selection ──────────────────────────────────────────────────────────


def pick_puzzle(conn, session_id, language=None):
    """Pick a puzzle not yet seen in this session."""
    seen_ids = [
        r[0]
        for r in conn.execute(
            "SELECT puzzle_id FROM answers WHERE session_id=?", (session_id,)
        ).fetchall()
    ]
    if language and language != "all":
        if seen_ids:
            placeholder = ",".join("?" * len(seen_ids))
            row = conn.execute(
                f"SELECT * FROM puzzles WHERE language=? AND id NOT IN ({placeholder}) ORDER BY RANDOM() LIMIT 1",
                [language] + seen_ids,
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT * FROM puzzles WHERE language=? ORDER BY RANDOM() LIMIT 1",
                (language,),
            ).fetchone()
    else:
        if seen_ids:
            placeholder = ",".join("?" * len(seen_ids))
            row = conn.execute(
                f"SELECT * FROM puzzles WHERE id NOT IN ({placeholder}) ORDER BY RANDOM() LIMIT 1",
                seen_ids,
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT * FROM puzzles ORDER BY RANDOM() LIMIT 1"
            ).fetchone()
    return row


def get_high_scores(conn, limit=10):
    return conn.execute(
        "SELECT * FROM high_scores ORDER BY score DESC LIMIT ?", (limit,)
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
    row = conn.execute("SELECT * FROM player WHERE id=1").fetchone()
    if not row:
        conn.execute("INSERT OR IGNORE INTO player (id, total_xp) VALUES (1, 0)")
        conn.commit()
        row = conn.execute("SELECT * FROM player WHERE id=1").fetchone()
    return row


def award_xp(conn, points_earned):
    """Award XP equal to points_earned // 10. Returns (xp_earned, new_total, old_rank, new_rank)."""
    xp_earned = max(1, points_earned // 10)
    row = get_player(conn)
    old_xp = row["total_xp"]
    new_xp = old_xp + xp_earned
    conn.execute("UPDATE player SET total_xp=? WHERE id=1", (new_xp,))
    old_rank = get_rank(old_xp)[0]
    new_rank = get_rank(new_xp)[0]
    return xp_earned, new_xp, old_rank, new_rank


def check_achievements(conn, session_id, is_correct, time_taken, difficulty):
    """Check and insert newly earned achievements. Returns list of new ones."""
    new_achievements = []

    def already(key):
        return (
            conn.execute("SELECT 1 FROM achievements WHERE key=?", (key,)).fetchone()
            is not None
        )

    def earn(key):
        if key in ACHIEVEMENTS and not already(key):
            conn.execute(
                "INSERT INTO achievements (key, earned_at) VALUES (?,?)",
                (key, datetime.now().isoformat()),
            )
            new_achievements.append({"key": key, **ACHIEVEMENTS[key]})

    total_correct = (
        conn.execute("SELECT SUM(was_correct) FROM answers").fetchone()[0] or 0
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
        sess_langs = conn.execute(
            """SELECT COUNT(DISTINCT p.language) FROM answers a
               JOIN puzzles p ON a.puzzle_id = p.id
               WHERE a.session_id=? AND a.was_correct=1""",
            (session_id,),
        ).fetchone()[0]
        if sess_langs >= 3:
            earn("polyglot")

    return new_achievements


def check_session_achievements(conn, session_id, row, accuracy):
    """Check achievements that require the full session result."""
    new_achievements = []

    def already(key):
        return (
            conn.execute("SELECT 1 FROM achievements WHERE key=?", (key,)).fetchone()
            is not None
        )

    def earn(key):
        if key in ACHIEVEMENTS and not already(key):
            conn.execute(
                "INSERT INTO achievements (key, earned_at) VALUES (?,?)",
                (key, datetime.now().isoformat()),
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


# ── Routes ────────────────────────────────────────────────────────────────────


@app.route("/")
def index():
    ensure_db()
    conn = get_db()
    scores = get_high_scores(conn, 5)
    puzzle_count = conn.execute("SELECT COUNT(*) FROM puzzles").fetchone()[0]
    player = get_player(conn)
    rank_name, _, rank_pct = get_rank(player["total_xp"])
    conn.close()
    return render_template(
        "index.html",
        high_scores=scores,
        puzzle_count=puzzle_count,
        rank=rank_name,
        total_xp=player["total_xp"],
        rank_pct=rank_pct,
    )


@app.route("/play")
def play():
    """Start a new game session."""
    ensure_db()
    lang = request.args.get("lang", "all")
    practice = request.args.get("practice", "0") == "1"
    conn = get_db()
    sid = new_game_session(conn)
    conn.close()
    session["game_id"] = sid
    session["lives"] = 999 if practice else LIVES_PER_SESSION
    session["lang"] = lang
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
    p = pick_puzzle(conn, sid, lang)

    if not p:
        # No more puzzles — game over (won)
        row, accuracy = end_game_session(conn, sid)
        conn.close()
        session.pop("game_id", None)
        return render_template(
            "result.html",
            reason="complete",
            score=row["score"],
            puzzles_done=row["puzzles_done"],
            correct=row["correct"],
            accuracy=accuracy,
        )

    conn.close()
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
    puzzle_id = data.get("puzzle_id")
    user_answer = (data.get("answer") or "").strip()
    time_taken = float(data.get("time_taken", TIME_LIMIT))

    sid = session.get("game_id")
    lives = session.get("lives", LIVES_PER_SESSION)

    if not sid:
        return jsonify({"error": "no session"}), 400

    conn = get_db()
    p = conn.execute("SELECT * FROM puzzles WHERE id=?", (puzzle_id,)).fetchone()
    if not p:
        conn.close()
        return jsonify({"error": "puzzle not found"}), 404

    correct_answer = p["answer"].strip()
    is_correct = user_answer.lower() == correct_answer.lower()

    points_earned = 0
    if is_correct:
        points_earned = calc_points(p["points"], time_taken, p["difficulty"])

    if not is_correct:
        lives -= 1
        session["lives"] = lives

    # Log the answer
    conn.execute(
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
    new_total_xp = 0
    rank_up = None
    new_achievements = check_achievements(
        conn, sid, is_correct, time_taken, p["difficulty"]
    )

    if is_correct:
        xp_earned, new_total_xp, old_rank, new_rank = award_xp(conn, points_earned)
        if old_rank != new_rank:
            rank_up = {"old": old_rank, "new": new_rank}

    game_over = lives <= 0
    if game_over:
        row, accuracy = end_game_session(conn, sid)
        sess_achievements = check_session_achievements(conn, sid, row, accuracy)
        new_achievements.extend(sess_achievements)
        conn.commit()
        conn.close()
        session.pop("game_id", None)
        return jsonify(
            {
                "correct": is_correct,
                "correct_answer": correct_answer,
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
            }
        )

    conn.commit()
    conn.close()
    return jsonify(
        {
            "correct": is_correct,
            "correct_answer": correct_answer,
            "explanation": p["explanation"],
            "points_earned": points_earned,
            "lives": lives,
            "game_over": False,
            "new_achievements": new_achievements,
            "rank_up": rank_up,
            "xp_earned": xp_earned,
        }
    )


@app.route("/scores")
def scores():
    ensure_db()
    conn = get_db()
    all_scores = get_high_scores(conn, 20)
    conn.close()
    return render_template("scores.html", scores=all_scores)


@app.route("/achievements")
def achievements_page():
    ensure_db()
    conn = get_db()
    earned_rows = conn.execute("SELECT key, earned_at FROM achievements").fetchall()
    earned = {r["key"]: r["earned_at"] for r in earned_rows}
    player = get_player(conn)
    rank_name, _, rank_pct = get_rank(player["total_xp"])
    conn.close()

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
        total_xp=player["total_xp"],
        rank_pct=rank_pct,
    )


ensure_db()  # run at startup so Render seeds on first boot

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5051))
    app.run(debug=False, host="0.0.0.0", port=port, use_reloader=False)
