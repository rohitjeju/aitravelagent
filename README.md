# Kasol Trip Orchestrator

A true multi-agent, parallel Python orchestrator that builds complete trip itineraries for Kasol using the Anthropic Claude API with live web search.

## What it does

- Runs real Claude agents (not simulated personas) to plan flights, nightlife/stays, and build an hour-by-hour itinerary.
- Agents run in parallel when independent and loop back through a verifier that can revise specific components until approved.
- Each agent has server-side access to `web_search_20250305` so it fetches live fares, cab rates, venue status, etc.

## Architecture

1. **Phase 1 (parallel)** — Flight Scout || Nightlife Scout || Stay Scout  
2. **Phase 2** — Itinerary Architect (needs flight times + chosen stay)  
3. **Phase 3 (loop)** — Verifier → if conflicts, re-dispatch only the named agents, then re-verify (up to `MAX_ITERATIONS`)  
4. **Phase 4** — Synthesizer → final consolidated itinerary + INR cost table

## Requirements

- Python 3.x
- `pip install anthropic`
- An Anthropic API key (`ANTHROPIC_API_KEY`)

## Setup

```bash
export ANTHROPIC_API_KEY=sk-ant-...
pip install anthropic
python kasol_orchestrator.py
```

Edit the `TRIP_BRIEF` triple-quoted string at the top of `kasol_orchestrator.py` with your trip details.

## How it works (high level)

- **Worker agents** (`claude-sonnet-4-6`) handle flights, nightlife, accommodation, and itinerary drafting.
- **Orchestrator agent** (`claude-opus-4-8`) performs verification and final synthesis.
- Each agent call may use up to 6 server-side web searches; total API calls for a typical run with revisions: ~6–10.

## Models & tool version

Swap freely in the config section:

```python
WORKER_MODEL = "claude-sonnet-4-6"        # flights, nightlife, itinerary
ORCH_MODEL   = "claude-opus-4-8"          # verifier + synthesizer
WEB_SEARCH   = {
    "type": "web_search_20250305",
    "name": "web_search",
    "max_uses": 6,
    ...
}
MAX_ITERATIONS = 3
```

## Cost note

- Workers run on Sonnet.
- Orchestrator (verifier + synthesizer) runs on Opus.
- Each agent call may trigger multiple web searches server-side.

## Example output

On completion, the final itinerary is printed to stdout and saved as:

`kasol_itinerary_YYYYMMDD_HHMM.md`

It includes:

1. One-line summary (dates, route, stay, total INR).
2. Hour-by-hour itinerary table.
3. Flight options with cost comparison.
4. Ground transport legs.
5. Accommodation picks with monsoon availability.
6. Nightlife shortlist with vibe and timing.
7. Cost breakdown and booking tips + risk notes.

## Other Tools

### tel-dl.py (Telegram Video Downloader)

A high-speed, multi-threaded Telegram Premium video downloader that:
- Shares a fixed pool of MTProto sockets across concurrent downloads
- Shows live progress with percentage and aggregate speed (MB/s)
- Skips videos already fully downloaded
- Falls back to standard download if socket pool fails

**Usage:**
1. Set credentials in `.env` (`TELEGRAM_API_ID`, `TELEGRAM_API_HASH`, `DOWNLOAD_FOLDER`)
2. Run: `python tel-dl.py`
3. Pick a channel by number after logging in

## License

This project is provided as-is for personal trip planning. No warranty expressed or implied.

---

*Built on Anthropic’s Claude API with parallel multi-agent planning.*