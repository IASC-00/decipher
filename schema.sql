-- Decipher — Schema

-- Puzzle bank
CREATE TABLE IF NOT EXISTS puzzles (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    language    TEXT NOT NULL,           -- python | javascript | css | sql
    type        TEXT NOT NULL,           -- trace | bug | fill | concept
    title       TEXT NOT NULL,           -- shown above the code
    snippet     TEXT NOT NULL,           -- code to read
    answer      TEXT NOT NULL,           -- exact correct answer (trimmed, lowercased for compare)
    hint        TEXT,                    -- shown after 1st wrong attempt
    explanation TEXT NOT NULL,
    difficulty  INTEGER DEFAULT 1,       -- 1=easy 2=medium 3=hard
    points      INTEGER DEFAULT 100      -- base points (scaled by speed)
);

-- Sessions: each play-through
CREATE TABLE IF NOT EXISTS sessions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at  TEXT NOT NULL,
    ended_at    TEXT,
    score       INTEGER DEFAULT 0,
    puzzles_done INTEGER DEFAULT 0,
    correct     INTEGER DEFAULT 0
);

-- Answers: per-puzzle attempt log
CREATE TABLE IF NOT EXISTS answers (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id  INTEGER NOT NULL REFERENCES sessions(id),
    puzzle_id   INTEGER NOT NULL REFERENCES puzzles(id),
    answered_at TEXT NOT NULL,
    time_taken  REAL NOT NULL,           -- seconds
    was_correct INTEGER NOT NULL,        -- 0 or 1
    points_earned INTEGER DEFAULT 0
);

-- High scores
CREATE TABLE IF NOT EXISTS high_scores (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    score       INTEGER NOT NULL,
    puzzles_done INTEGER NOT NULL,
    accuracy    INTEGER NOT NULL,        -- percent
    achieved_at TEXT NOT NULL
);

-- Player profile (global XP and stats)
CREATE TABLE IF NOT EXISTS player (
    id          INTEGER PRIMARY KEY CHECK (id = 1),
    total_xp    INTEGER DEFAULT 0
);

-- Earned achievements
CREATE TABLE IF NOT EXISTS achievements (
    key         TEXT PRIMARY KEY,
    earned_at   TEXT NOT NULL
);

INSERT OR IGNORE INTO player (id, total_xp) VALUES (1, 0);
