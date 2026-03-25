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


# ── DB helpers ────────────────────────────────────────────────────────────────


def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def ensure_db():
    if not DB_PATH.exists():
        from seed import seed

        seed()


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


# ── Routes ────────────────────────────────────────────────────────────────────


@app.route("/")
def index():
    ensure_db()
    conn = get_db()
    scores = get_high_scores(conn, 5)
    puzzle_count = conn.execute("SELECT COUNT(*) FROM puzzles").fetchone()[0]
    conn.close()
    return render_template("index.html", high_scores=scores, puzzle_count=puzzle_count)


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

    game_over = lives <= 0
    if game_over:
        row, accuracy = end_game_session(conn, sid)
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
            }
        )

    conn.close()
    return jsonify(
        {
            "correct": is_correct,
            "correct_answer": correct_answer,
            "explanation": p["explanation"],
            "points_earned": points_earned,
            "lives": lives,
            "game_over": False,
        }
    )


@app.route("/scores")
def scores():
    ensure_db()
    conn = get_db()
    all_scores = get_high_scores(conn, 20)
    conn.close()
    return render_template("scores.html", scores=all_scores)


ensure_db()  # run at startup so Render seeds on first boot

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5051))
    app.run(debug=False, host="0.0.0.0", port=port, use_reloader=False)
