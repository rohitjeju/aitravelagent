# Kasol Trip — Multi-Agent Setup

Two ways to run the same trip-planning crew. Both genuinely spawn concurrent agents (not
simulated personas) and run a verification loop before synthesizing one consolidated itinerary.

Agents: **flight-scout** · **nightlife-scout** · **stay-scout** (parallel) →
**itinerary-architect** → **trip-verifier** (loop) → final synthesis.

## Structure
```
kasol-trip/
├── CLAUDE.md                  # orchestration rules for the Claude Code native setup
├── kasol_orchestrator.py      # standalone Python orchestrator (Anthropic API)
└── .claude/
    └── agents/
        ├── flight-scout.md
        ├── nightlife-scout.md
        ├── stay-scout.md
        ├── itinerary-architect.md
        └── trip-verifier.md
```

---

## Option A — Claude Code native (`.claude/agents/` + `CLAUDE.md`)

Each file in `.claude/agents/` is a real sub-agent in its own isolated context window. The main
session spawns the independent scouts in parallel, then runs the verification loop itself — a
sub-agent cannot spawn other sub-agents, so the loop lives in the main session (encoded in
`CLAUDE.md`).

1. Edit the `[EDIT]` fields in `CLAUDE.md` (travellers, origin airport, budget).
2. From inside this folder, launch Claude Code: `claude`
3. Paste the kickoff prompt:

```text
Plan my Kasol trip using the orchestration protocol in CLAUDE.md.
Start now: spawn flight-scout, nightlife-scout, and stay-scout in parallel, then proceed through
the itinerary, the verifier loop, and the final synthesis. Show me only the final consolidated
itinerary unless a verifier pass fails twice — then show me what's blocking.
```

### Tuning
- More thorough loop: change "max 3 passes" to "max 5" in CLAUDE.md and add
  "do not synthesize until APPROVED."
- Cheaper: set every scout's `model:` to `haiku`; keep `trip-verifier` on `opus`.
- Watch it work live: run the scouts with `Ctrl+B` (background) and check `/agents` → Running tab.

---

## Option B — Standalone Python orchestrator (`kasol_orchestrator.py`)

Spawns the same crew as concurrent Anthropic API calls, each with the server-side `web_search`
tool enabled, so every agent fetches live fares / cab rates / venue status on its own. Workers run
on Sonnet; the verifier + synthesizer run on Opus. A full run with revisions typically makes 6-10
API calls.

```bash
pip install anthropic
export ANTHROPIC_API_KEY=sk-ant-...
python kasol_orchestrator.py
```

Edit the three bracketed values in `TRIP_BRIEF` (travellers, origin, budget) before running.
Models, the web-search tool version, and `MAX_ITERATIONS` are pinned at the top of the file — swap
freely. The final itinerary is printed and saved to `kasol_itinerary_<timestamp>.md`.
