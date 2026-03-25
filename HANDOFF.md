# Decipher — Handoff Document

**Live URL**: https://decipher-a7fk.onrender.com
**Repo**: IASC-00/decipher (private)
**Stack**: Flask + SQLite, Render free tier, UptimeRobot keepalive
**Last updated**: 2026-03-25

---

## Goal

Build Decipher into a fully-featured, advertisable educational coding game for ages K–college. All features must be complete, tested, and polished before any advertising begins.

---

## What's Been Built (Complete)

### Core game
- Timed code-reading puzzles (trace, bug, fill, concept types)
- 5 lives system, 60s timer, speed-bonus scoring
- 120+ puzzles across Python, JS, CSS, SQL (40 original + 80 new K-college)
- Grade bands: elementary / middle / high / college — filterable on home screen

### Progression
- Per-language XP + rank system (Civilian → Analyst → Specialist → Operative → Ghost)
- 10 achievements with toast notifications
- Combo multiplier (3x streak = bonus XP + visual banner)
- Flying XP numbers animation, sound effects (Web Audio API), mute toggle

### Card Duel mode (`/duel`)
- 40 cards: 20 common, 15 rare, 5 legendary
- Card types: attack, shield, heal, drain
- Activated by solving code puzzles — wrong answer = fizzle
- AI opponent auto-resolves its turn
- Starter deck (8 commons) auto-granted on register
- Cards unlock via XP milestones (100 → 2500 XP)
- Legendary card glow animation, HP bars, battle log

### User accounts
- Register with callsign (username) + optional 4-digit PIN
- Per-user XP, rank, achievements
- Global leaderboard at `/leaderboard` ranked by total XP
- Scores and sessions attached to user accounts
- Anonymous play still works without login

### Infrastructure
- PWA (Progressive Web App) — installable from browser on iOS/Android
  - `static/manifest.json`, `static/js/sw.js` service worker
- Privacy Policy (`/privacy`) + Terms of Service (`/terms`) — COPPA-safe
- Footer with legal links on every page
- UptimeRobot pings every 5 min to prevent Render cold starts

---

## Critical Blocker — Postgres Migration (NOT DONE)

**Problem**: Render free tier uses ephemeral storage. Every redeploy wipes the SQLite database — all users, XP, cards, and scores reset.

**Fix**: Migrate from SQLite to Postgres (Neon free tier).

**Steps needed**:
1. User creates Neon account at neon.tech, creates a project named "decipher"
2. User copies the connection string (looks like `postgresql://user:pass@ep-xxx.neon.tech/neondb?sslmode=require`)
3. User adds `DATABASE_URL` env var to Render service
4. Developer migrates app.py to use psycopg2:
   - `?` placeholders → `%s`
   - `INTEGER PRIMARY KEY AUTOINCREMENT` → `SERIAL PRIMARY KEY`
   - `INSERT OR IGNORE` → `INSERT ... ON CONFLICT DO NOTHING`
   - `conn.row_factory = sqlite3.Row` → `RealDictCursor`
   - `executescript()` → individual statements
   - `COLLATE NOCASE` → `LOWER()` / `ILIKE`
5. Add `psycopg2-binary` to requirements.txt
6. Keep SQLite fallback for local dev (check for DATABASE_URL env var)

---

## Remaining Features (Not Started)

### High priority
- **Teacher/classroom mode**: Teacher account creates a classroom code; students join by code. Teacher sees class roster, progress, scores. Biggest viral loop for edu market.
- **Share/invite mechanic**: "Challenge a friend" link — generates a URL with your score for them to beat.
- **Leaderboard by grade band**: Separate rankings for elementary/middle/high/college. Kids shouldn't compete against college students.

### Medium priority
- **Weekly challenge/tournament**: Fixed puzzle set, everyone gets same puzzles that week, ranked by score. Resets Monday.
- **Certificate system**: Pass threshold (750+ score, 80%+ accuracy) → generates certificate with unique verify code. User adds to LinkedIn "Licenses & Certifications" with `/verify/<code>` URL. Monetization: $2–5 for PDF download.
- **More duel cards**: Expand to 60+ cards. Add new effect types: `double` (next attack does 2x), `skip` (opponent loses a turn).
- **Profile page**: Avatar display (emoji-based by rank), stats, achievements showcase, playtime, card collection.

### Nice to have
- Dark/light mode toggle (accessibility)
- Offline mode (service worker already in place — just needs puzzle caching strategy)
- Real PNG icons for PWA (192x192 and 512x512) — currently no icons, browser uses default

---

## Key Files

| File | Lines | Purpose |
|------|-------|---------|
| `app.py` | 1702 | All routes, DB helpers, game logic, card system, duel |
| `seed.py` | 1515 | Puzzle seeder (120+ puzzles) + card seeder |
| `schema.sql` | ~80 | Reference schema (actual creation in ensure_db()) |
| `templates/duel.html` | ~120 | Card duel lobby + active board |
| `templates/duel_puzzle.html` | ~90 | Card casting puzzle screen |
| `templates/base.html` | ~120 | Nav, SFX system, PWA SW registration, toasts |
| `static/css/style.css` | ~600 | Full design system |

---

## DB Tables (SQLite today, Postgres soon)

- `puzzles` — puzzle bank (120+ rows, has `grade_band` column)
- `sessions` — game sessions (has `user_id`)
- `answers` — per-puzzle answers
- `high_scores` — score archive (has `user_id`)
- `player` — global XP (legacy, kept for anonymous play)
- `achievements` — earned achievements (has `user_id`)
- `users` — accounts (username, pin_hash, total_xp, created_at)
- `cards` — 40 cards seeded at startup
- `player_cards` — which cards each user owns
- `duel_history` — duel results

---

## Design System

- Font: Space Grotesk (UI), JetBrains Mono (code/terminal)
- Primary: #39ff14 (neon green), Background: #080c08
- Correct: #58e040, Wrong: #ff4b4b
- Language pills: Python #4a9eff, JS #f7c948, CSS #c084fc, SQL #34d399
- Aesthetic: terminal/hacker (CRT scanlines, glow effects)

---

## How to Resume

Start fresh conversation and say:
> "Read /home/iswai/decipher/HANDOFF.md and continue from next steps"

Highest priority next action: **Postgres migration** — waiting on user to create Neon account and paste the DATABASE_URL connection string.
