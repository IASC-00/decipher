"""Practice sessions (no timer pressure, endless lives) stay out of the ranked scores.

A practice player cannot lose, so they can work through a whole puzzle pool and
finish it. Finishing used to write a high-score row exactly as a ranked game does.
"""

import re
import sqlite3

import pytest

import app as decipher
from app import app


@pytest.fixture
def client():
    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c


def _db():
    conn = sqlite3.connect(decipher.DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


_COUNT = {
    "high_scores": "SELECT COUNT(*) FROM high_scores",
    "sessions": "SELECT COUNT(*) FROM sessions",
}


def _count(table):
    with _db() as conn:
        return conn.execute(_COUNT[table]).fetchone()[0]


def _smallest_pool():
    with _db() as conn:
        row = conn.execute(
            "SELECT language, COUNT(*) AS n FROM puzzles GROUP BY language ORDER BY n LIMIT 1"
        ).fetchone()
    return row["language"], row["n"]


def _answer(puzzle_id):
    with _db() as conn:
        row = conn.execute(
            "SELECT answer FROM puzzles WHERE id=?", (puzzle_id,)
        ).fetchone()
    return row["answer"].split("|")[0]


def _play_to_the_end(client, lang, practice, right_answers):
    """Play one session until the result page or game over. Returns (how it ended, puzzles played)."""
    client.get(f"/play?lang={lang}&practice={1 if practice else 0}")
    played = 0
    while True:
        page = client.get("/puzzle")
        assert page.status_code == 200
        found = re.search(rb"const PUZZLE_ID\s*=\s*(\d+);", page.data)
        if not found:
            assert b"final-score" in page.data or b"score" in page.data.lower()
            return "complete", played
        puzzle_id = int(found.group(1))
        answer = _answer(puzzle_id) if played < right_answers else "definitely wrong"
        r = client.post(
            "/submit", json={"puzzle_id": puzzle_id, "answer": answer, "time_taken": 5}
        )
        assert r.status_code == 200
        played += 1
        if r.get_json()["game_over"]:
            return "game_over", played


def test_finished_practice_session_is_not_a_high_score(client):
    client.get("/")  # make sure the database exists
    lang, pool = _smallest_pool()
    scores_before, sessions_before = _count("high_scores"), _count("sessions")

    ended, played = _play_to_the_end(client, lang, practice=True, right_answers=2)

    assert (ended, played) == ("complete", pool)
    assert _count("sessions") == sessions_before + 1  # the session itself is still kept
    with _db() as conn:
        last = conn.execute(
            "SELECT * FROM sessions ORDER BY id DESC LIMIT 1"
        ).fetchone()
    assert last["ended_at"] and last["score"] > 0 and last["puzzles_done"] == pool
    assert _count("high_scores") == scores_before


def test_practice_game_over_is_not_a_high_score(client):
    """Not reachable through play today (999 lives, 139 puzzles), covered anyway."""
    client.get("/play?lang=all&practice=1")
    with client.session_transaction() as s:
        s["lives"] = 1
    scores_before = _count("high_scores")
    page = client.get("/puzzle")
    puzzle_id = int(re.search(rb"const PUZZLE_ID\s*=\s*(\d+);", page.data).group(1))
    r = client.post(
        "/submit", json={"puzzle_id": puzzle_id, "answer": "wrong", "time_taken": 5}
    )
    assert r.get_json()["game_over"] is True
    assert _count("high_scores") == scores_before


def test_ranked_game_over_is_still_a_high_score(client):
    client.get("/")
    scores_before = _count("high_scores")
    ended, played = _play_to_the_end(client, "all", practice=False, right_answers=2)
    assert (ended, played) == ("game_over", 5)
    assert _count("high_scores") == scores_before + 1
    with _db() as conn:
        row = conn.execute(
            "SELECT * FROM high_scores ORDER BY id DESC LIMIT 1"
        ).fetchone()
    assert row["score"] > 0 and row["puzzles_done"] == 5 and row["accuracy"] == 40


def test_finished_ranked_session_is_still_a_high_score(client):
    """A ranked player who clears a whole pool with fewer than three mistakes."""
    client.get("/")
    lang, pool = _smallest_pool()
    scores_before = _count("high_scores")
    ended, played = _play_to_the_end(client, lang, practice=False, right_answers=pool)
    assert (ended, played) == ("complete", pool)
    assert _count("high_scores") == scores_before + 1
