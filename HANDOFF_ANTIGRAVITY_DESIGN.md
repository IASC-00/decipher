# Decipher — Visual Redesign Handoff
Date: 2026-04-07

## Current state
Decipher already has a distinctive terminal-green aesthetic (Space Grotesk + JetBrains Mono, neon green `#39ff14`, very dark green-black bg). This is the right direction but needs polish:
- The background has a green tint (#080c08) that looks muddy — replace with neutral dark
- The neon green is overused — it should be the star, used sparingly
- Typography hierarchy is flat — needs more contrast between headings and body
- Game states (correct answer, wrong answer, win screen) need more visual drama

## Design direction
**Cryptographic intelligence.** This is a code-puzzle game — it should feel sharp, precise, and a bit dangerous. Like a decoded transmission.
- Neutral near-black bg (remove the green tint) so neon green POPS when it appears
- Tighten the typography scale — larger headings, smaller body, more contrast
- Make correct/wrong states hit harder (brighter green pulse, sharper red)
- Win state should feel like a reward — gold + glow

## New CSS variables — replace the :root block in static/css/style.css

```css
:root {
  --bg:         #080810;   /* neutral near-black, NO green tint */
  --surface:    #0e0e1a;
  --surface2:   #14142a;
  --border:     #1e1e38;
  --text:       #e8e8f0;   /* cool white, not green-tinted */
  --muted:      #5a5a7a;

  /* The star: electric green — use sparingly */
  --green:      #00ff88;   /* shifted slightly blue-green, more 2026 */
  --green-dim:  #007a40;
  --green-glow: rgba(0,255,136,.18);
  --green-pale: rgba(0,255,136,.06);

  /* Game states */
  --correct:    #00ff88;
  --correct-bg: rgba(0,255,136,.08);
  --wrong:      #ff3366;   /* hotter red-pink, more dramatic */
  --wrong-bg:   rgba(255,51,102,.08);
  --gold:       #ffd700;
  --gold-bg:    rgba(255,215,0,.08);
  --amber:      #ffb300;

  /* Language colors — keep as-is */
  --c-python:   #4a9eff;
  --c-js:       #f7c948;
  --c-css:      #c084fc;
  --c-sql:      #34d399;

  --radius-sm:  4px;
  --radius:     8px;
  --radius-lg:  14px;
  --font-ui:    'Space Grotesk', -apple-system, BlinkMacSystemFont, sans-serif;
  --font-mono:  'JetBrains Mono', 'Cascadia Code', 'Fira Code', 'Courier New', monospace;
}
```

## Typography improvements
In the base body style, change to:
```css
body {
  background: var(--bg);
  color: var(--text);
  font-family: var(--font-ui);  /* Space Grotesk for prose */
  font-size: 15px;
  line-height: 1.6;
}
```

Puzzle/code elements keep `var(--font-mono)`. Only puzzle letters, code snippets, and game tiles use mono.

## Header/nav polish
Tighten the nav — it should feel like a product header, not a dev site:
```css
.nav, header, .site-header {
  border-bottom: 1px solid var(--border);
  background: var(--bg);
  /* remove any glow/shadow on the header itself */
}
/* The brand name gets the green — nothing else in the header */
.brand, .site-title, h1.logo {
  color: var(--green);
  text-shadow: 0 0 14px var(--green-glow);
  font-weight: 800;
  letter-spacing: -0.5px;
}
```

## Game tile improvements
Puzzle tiles (letter boxes) should have more weight:
```css
.tile, .letter-box, .puzzle-cell {
  border: 2px solid var(--border);
  border-radius: var(--radius-sm);
  font-family: var(--font-mono);
  font-size: 1.4rem;
  font-weight: 700;
  transition: border-color 0.15s, background-color 0.15s;
}
.tile.correct, .letter-box.correct {
  border-color: var(--correct);
  background: var(--correct-bg);
  color: var(--correct);
  box-shadow: 0 0 12px var(--green-glow);
}
.tile.wrong, .letter-box.wrong {
  border-color: var(--wrong);
  background: var(--wrong-bg);
  color: var(--wrong);
}
```

## Files to change
- `/home/iswai/decipher/static/css/style.css` — CSS variables + any hardcoded color values

## Important constraints
- Do NOT change any Python/Flask backend files
- Do NOT change HTML structure — CSS only
- After changes, run `python3 app.py` in WSL and verify at localhost that all pages render correctly (index, puzzle, leaderboard, login, register)
- Check that green glow effects still appear on hover/active states but aren't overwhelming

## What to report back
- Confirm all pages load without broken styles
- Note any elements where the new `--text` color had insufficient contrast
- List any hardcoded hex colors you found and updated in the CSS beyond the :root block
