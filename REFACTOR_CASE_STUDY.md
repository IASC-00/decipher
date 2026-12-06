# From Server-Rendered Flask to Vue 3 SPA — Decipher Refactor Case Study

**Project**: Decipher (timed code-reading challenge game)  
**Original stack**: Flask + Jinja2 server-rendered templates  
**New stack**: Vue 3 SPA (Composition API, Pinia, vue-router) consuming the unchanged Flask API  
**Date**: 2026-04-11  

---

## The Legacy Pattern

The original Decipher was a classic server-rendered monolith. Flask handled every request end-to-end:
the route fetched data, passed it into a Jinja2 template, and returned fully-rendered HTML.

Three patterns made it hard to evolve:

### Pattern 1 — State embedded in template variables

The puzzle page received all game state as Jinja variables at render time:

```html
<!-- puzzle.html (original) -->
const PUZZLE_ID   = {{ puzzle.id }};
const TIME_LIMIT  = {{ time_limit }};
const LANG        = {{ lang | tojson }};
const PRACTICE    = {{ 'true' if practice else 'false' }};
```

**Problem**: UI state was baked into the HTML at server render time. To change what the
timer displayed or how lives were shown, you touched both `app.py` (the route) and the
template. There was no clean boundary between "what the server knows" and "what the UI shows."

### Pattern 2 — Conditional server-rendered HTML for auth state

Navigation state was controlled by Jinja conditionals:

```html
<!-- base.html (original) -->
{% if nav_username %}
  <span class="user-badge">&#x25CF; {{ nav_username }}</span>
  <a href="/logout" class="nav-link">logout</a>
{% else %}
  <a href="/login" class="nav-link">login</a>
  <a href="/register" class="nav-link nav-link-enlist">enlist</a>
{% endif %}
```

**Problem**: Auth state drove HTML structure at the server. A full page reload was required
to reflect any change in who was logged in. No way to update nav without a round trip.

### Pattern 3 — Hard-coded navigation links in every page transition

When the user submitted a correct answer, the "Next puzzle" button was a plain `<a>` tag:

```html
<!-- puzzle.html (original) — inside the feedback panel JS -->
<a class="continue-btn" href="/puzzle">Next puzzle →</a>
```

And game-over state was injected into the DOM via innerHTML with hardcoded Flask route paths:

```js
document.getElementById('fb-actions').innerHTML = `
  <a class="continue-btn" href="/play?lang=${LANG}">Play again</a>
  <a class="scores-link" href="/scores">Scoreboard</a>
`;
```

**Problem**: Routing was implicit — scattered across JS strings that referenced Flask URL paths.
No single source of truth for where routes lived. Changing `/scores` to `/leaderboard` meant
searching JS strings across multiple template files.

---

## The Refactor Strategy

**Core principle**: Keep the Flask backend completely unchanged. Don't refactor the API, don't
change how sessions work, don't touch the database. The only thing changing is the front end.

This mirrors exactly what a ColdFusion refactor looks like in production: the legacy backend
keeps running, the new frontend consumes its existing endpoints, and you migrate page by page
without a flag day.

### Step 1 — API-first audit

Before writing a single Vue component, map every route to its JSON contract:

| Route | Input | Output |
|---|---|---|
| `GET /play` | session cookie | puzzle object + session state |
| `POST /submit` | `{ puzzle_id, answer, time_taken }` | `{ correct, points_earned, lives, ... }` |
| `GET /scores` | session cookie | array of score records |

The Flask routes already returned JSON for the AJAX calls (`/submit`, `/share`). The
page-rendering routes (`/play`, `/puzzle`, `/scores`) needed no changes — the Vue app
simply doesn't use their HTML output.

### Step 2 — State ownership moves to the client

Instead of template variables injected at render time, a Pinia store owns game state:

```js
// Before (server pushes state into JS at render time):
const TIME_LIMIT = {{ time_limit }};
const PRACTICE   = {{ 'true' if practice else 'false' }};

// After (client fetches state, owns it):
// stores/game.js
const puzzle = ref(null)
const timeLeft = ref(0)

async function startSession() {
  const data = await get('/play')
  puzzle.value = data.puzzle
  timeLeft.value = data.time_limit
}
```

One round trip to `/play` populates the store. From that point, all state lives in Pinia —
the timer, lives remaining, score — and components react to it via Vue's reactivity system.

### Step 3 — Auth state moves to a client store

```js
// Before (server renders different HTML based on session):
{% if nav_username %} ... {% endif %}

// After (Pinia auth store, NavBar reacts to it):
// stores/auth.js
const user = ref(null)

// NavBar.vue:
<template>
  <template v-if="auth.isAuthenticated">
    <span class="user-badge">{{ auth.user.username }}</span>
    <button @click="auth.logout()">logout</button>
  </template>
  <template v-else>
    <RouterLink to="/login">login</RouterLink>
  </template>
</template>
```

No page reload needed. When `auth.logout()` calls `GET /logout` and clears the store,
the NavBar updates immediately.

### Step 4 — Routing centralised in vue-router

```js
// Before: route paths scattered as strings in multiple template files

// After: single source of truth
const routes = [
  { path: '/',           component: HomeView },
  { path: '/play',       component: GameView,       meta: { requiresAuth: true } },
  { path: '/scores',     component: ScoresView,     meta: { requiresAuth: true } },
  { path: '/leaderboard',component: LeaderboardView },
]
```

Changing `/scores` to `/leaderboard` is one line in `router/index.js`. Every `<RouterLink>`
and `router.push()` in the app updates automatically.

---

## What the backend never knew

The Flask backend continued serving `decipher-a7fk.onrender.com` throughout the entire
Vue migration. It had no knowledge that a new frontend existed. It kept:

- Managing sessions with `flask.session`
- Running rate limiting with `Flask-Limiter`
- Reading/writing SQLite and Postgres
- Returning the same JSON it always returned

The only infrastructure change: the Vue SPA proxies `/api` to the Flask backend in dev
(via Vite's `server.proxy`), and in production both are deployed separately.

---

## Outcome

| Concern | Before | After |
|---|---|---|
| State ownership | Server pushes into template vars | Pinia store, client owns it |
| Auth-driven UI | Jinja conditionals in HTML | Reactive Pinia getter |
| Page transitions | Flask redirect + full page reload | vue-router, no reload |
| Route references | Hardcoded strings in JS/HTML | Centralised router config |
| Backend changes needed | Yes — any new UI feature touches app.py | No — backend unchanged |
| Independent deploy | No — one unit | Yes — frontend and backend deploy separately |

The backend was never touched. The same session cookie that authenticated users on the
original server-rendered site authenticates them on the Vue SPA. The migration was invisible
to users.

---

## Transferable pattern

This is the standard approach for modernising legacy server-rendered applications:

1. **Audit** — map every route to its JSON contract. Don't assume anything is already an API.
2. **Don't break the backend** — new frontend consumes existing endpoints. No flag day.
3. **Move state to the client** — Pinia/Vuex/Redux replaces template variables.
4. **Centralise routing** — one router file replaces implicit path strings scattered in markup.
5. **Deploy independently** — frontend and backend become separate deployable units.

For ColdFusion specifically: CFML pages that mix database queries, business logic, and HTML
rendering follow the exact same pattern as the Jinja templates above. The refactor path is
identical — extract the data layer to a CFML API endpoint, replace the HTML output with JSON,
build the view in Vue.
