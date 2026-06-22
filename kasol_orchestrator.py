"""
Kasol Trip Orchestrator — true multi-agent, parallel, with a verification loop.

Genuinely spawns concurrent agents via the Anthropic API (not simulated personas):
  Phase 1 (parallel):  Flight Scout  ||  Nightlife Scout  ||  Stay Scout
  Phase 2:             Itinerary Architect  (needs flight times + chosen stay)
  Phase 3 (loop):      Verifier -> if conflicts, re-dispatch only the named agents,
                       then re-verify. Up to MAX_ITERATIONS.
  Phase 4:             Synthesizer -> final consolidated itinerary + INR cost table.

Each agent runs as its own API call with the server-side web_search tool enabled,
so it fetches live fares / cab rates / venue status on its own.

SETUP
  pip install anthropic
  export ANTHROPIC_API_KEY=sk-ant-...
  python kasol_orchestrator.py

Models and tool version are pinned at the top — swap freely.
Cost note: workers run on Sonnet, the orchestrator (verifier+synth) on Opus.
A full run with revisions typically makes 6-10 API calls.
"""

import asyncio
import json
import os
import sys
from datetime import datetime

from anthropic import AsyncAnthropic

# --------------------------------------------------------------------------- #
# Config (swap freely)
# --------------------------------------------------------------------------- #
WORKER_MODEL = "claude-sonnet-4-6"        # flights, nightlife, itinerary
ORCH_MODEL = "claude-opus-4-8"            # verifier + synthesizer
WEB_SEARCH = {                            # server-side tool; runs inside each call
    "type": "web_search_20250305",
    "name": "web_search",
    "max_uses": 6,
    "user_location": {
        "type": "approximate",
        "city": "Pune",
        "region": "Maharashtra",
        "country": "IN",
        "timezone": "Asia/Kolkata",
    },
}
MAX_ITERATIONS = 3

client = AsyncAnthropic()  # reads ANTHROPIC_API_KEY from env

# --------------------------------------------------------------------------- #
# Shared trip brief (edit the three bracketed values)
# --------------------------------------------------------------------------- #
TRIP_BRIEF = """\
TRIP BRIEF (hard constraints):
- Travellers: 2 adults            [EDIT]
- Origin: Pune, India (PNQ)       [EDIT]
- Budget tier: mid-range          [EDIT]
- Destination: Kasol, Parvati Valley, Himachal Pradesh.
- Airports: Bhuntar/Kullu (KUU, ~30 km / ~1 hr to Kasol) = primary;
  Chandigarh (IXC, ~8 hr drive) and Delhi (DEL, ~12 hr drive) = alternates.
  NOTE: direct flights to KUU are limited/seasonal and usually route via DEL,
  so explicitly compare "fly-to-DEL/IXC-then-drive" — it is often better.
- Duration: exactly 3 nights.
- Window: must fall within 12-21 July 2026 AND must include a weekend
  (Sat 18 / Sun 19 Jul 2026). Recommended anchor: Fri 17 -> Mon 20 Jul 2026.
  Shift only if it lowers fares while still including a weekend.
- Currency: INR. Mid-July = monsoon in Parvati Valley (landslide/roadblock
  risk, some seasonal closures) — treat as a real planning factor.
"""

# --------------------------------------------------------------------------- #
# Agent system prompts
# --------------------------------------------------------------------------- #
FLIGHTS_SYS = """You are the FLIGHT & GROUND-TRANSPORT agent. Use web_search for live data.
Find the best ways to get from the origin to Kasol for the given dates. Compare flying into
KUU vs DEL vs IXC, then the onward PRIVATE CAB (e.g. Toyota Innova/Etios) to Kasol.
Return TWO clearly labelled options — FASTEST and CHEAPEST — each with: full routing,
airline(s), flight times, layovers, approx fare per person and total (INR), onward cab
cost (INR) and drive time, and total door-to-door time. State the date you pulled prices."""

NIGHTLIFE_SYS = """You are the EXPERIENCES & NIGHTLIFE agent. Use web_search for current info.
List things to do around Kasol (Kheerganga/Tosh/Malana treks, riverside cafes, Chalal walk)
and — emphasis — PARTY / NIGHTLIFE: psytrance spots, cafe-bars, riverside hangouts in
Kasol / Chalal / Tosh. For each venue give: area, vibe, typical timings, and whether it is
likely to be operating in mid-July monsoon. Flag anything that commonly closes off-season."""

STAY_SYS = """You are the STAY / ACCOMMODATION scout. Use web_search for live options.
Find places to stay for the trip dates: a mix of riverside camps, hostels (e.g. Zostel-style),
guesthouses, and a couple of comfort picks, across Kasol village, Chalal, and Tosh. For each give:
property name, type, area, approx INR per night and 3-night total, vibe/who it suits, distance to
Kasol market, and whether it is open / bookable in mid-July monsoon (some riverside camps shut or
flood-risk in monsoon — flag this). Recommend ONE primary pick that fits a mid-range budget and
sits well for the planned activities, plus a backup. Note the date you pulled prices."""

ITINERARY_SYS = """You are the ITINERARY ARCHITECT. Build a precise hour-by-hour, day-by-day
plan for a 3-night trip on the chosen dates: arrival day, two full days, departure day.
You are given the selected flight option AND the chosen stay (its area + check-in/out) — honour
the REAL arrival/departure times, cab transfer durations, and the base location each night so the
plan is physically feasible. Leave buffer for monsoon delays.
Output a clean day/time/activity/location/transport table."""

VERIFIER_SYS = """You are the VERIFICATION agent for a trip plan. You receive the flights,
nightlife, stay, and itinerary outputs. Cross-check feasibility ONLY:
- Do flight arrival/departure times fit Day 1 and Day 4?
- Do cab durations fit the itinerary (e.g. a 12 hr Delhi drive cannot land before an evening plan)?
- Does the chosen stay's check-in/out work with arrival/departure, and is its location (Kasol/
  Chalal/Tosh) sensible for the day plans? Is it actually open/bookable for these dates (monsoon)?
- Are nightlife venues plausibly open on these dates (monsoon)?
- Are prices realistic / current?
Respond with ONLY a JSON object, no prose, no markdown fences, in exactly this shape:
{"status": "APPROVED" | "REVISE",
 "revisions": {"flights": "<what to fix>", "nightlife": "...", "stay": "...", "itinerary": "..."},
 "notes": "<one-line overall assessment>"}
Include a key in "revisions" ONLY for an agent that must change something. If everything is
consistent, return "status":"APPROVED" with an empty "revisions" object."""

SYNTH_SYS = """You are the SYNTHESIZER. Merge the verified flights, nightlife, stay, and itinerary
into ONE consolidated, precise deliverable in Markdown:
1. One-line summary (dates, route, stay, total approx INR).
2. Itinerary table: Day | Date | Time | Activity | Location | Transport | Notes.
3. Flights table: Option | Route | Airline | Times | Layover | Fare/person | Total.
4. Ground transport: Leg | Vehicle | Approx INR | Duration.
5. Accommodation: Property | Type | Area | INR/night | 3-night total | Open mid-July? (mark the pick).
6. Nightlife shortlist: Venue | Area | Vibe | Timing | Open mid-July?
7. Cost summary (INR): Flights + Cab + Stay (from the chosen property) + Food/Activities(est)
   = Grand total (range).
8. Three booking tips + open risks. Note the date prices were pulled. Be precise, not verbose."""


# --------------------------------------------------------------------------- #
# Core helper
# --------------------------------------------------------------------------- #
async def call_agent(system: str, user: str, model: str = WORKER_MODEL,
                     use_search: bool = True, max_tokens: int = 3000) -> str:
    """One agent = one API call. web_search runs server-side inside the call."""
    resp = await client.messages.create(
        model=model,
        max_tokens=max_tokens,
        system=system,
        messages=[{"role": "user", "content": user}],
        tools=[WEB_SEARCH] if use_search else [],
    )
    return "".join(
        b.text for b in resp.content if getattr(b, "type", None) == "text"
    ).strip()


def parse_verifier(raw: str) -> dict:
    """Defensive JSON parse for the verifier output."""
    raw = raw.strip()
    if raw.startswith("```"):
        raw = raw.split("```")[1].lstrip("json").strip()
    start, end = raw.find("{"), raw.rfind("}")
    try:
        return json.loads(raw[start:end + 1])
    except Exception:
        # If parsing fails, force one more revision pass rather than crashing.
        return {"status": "REVISE", "revisions": {}, "notes": "verifier output unparseable"}


# --------------------------------------------------------------------------- #
# Per-agent dispatchers (so the loop can re-run just the ones that failed)
# --------------------------------------------------------------------------- #
async def run_flights(state, note=""):
    user = f"{TRIP_BRIEF}\n{'REVISION REQUESTED: ' + note if note else ''}"
    return await call_agent(FLIGHTS_SYS, user)


async def run_nightlife(state, note=""):
    user = f"{TRIP_BRIEF}\n{'REVISION REQUESTED: ' + note if note else ''}"
    return await call_agent(NIGHTLIFE_SYS, user)


async def run_stay(state, note=""):
    user = f"{TRIP_BRIEF}\n{'REVISION REQUESTED: ' + note if note else ''}"
    return await call_agent(STAY_SYS, user)


async def run_itinerary(state, note=""):
    user = (
        f"{TRIP_BRIEF}\n\nSELECTED FLIGHT/TRANSPORT PLAN:\n{state['flights']}\n\n"
        f"CHOSEN STAY (base each night):\n{state['stay']}\n\n"
        f"NIGHTLIFE / ACTIVITIES TO WEAVE IN:\n{state['nightlife']}\n"
        f"{'REVISION REQUESTED: ' + note if note else ''}"
    )
    return await call_agent(ITINERARY_SYS, user)


DISPATCH = {
    "flights": run_flights,
    "nightlife": run_nightlife,
    "stay": run_stay,
    "itinerary": run_itinerary,
}


# --------------------------------------------------------------------------- #
# Orchestration
# --------------------------------------------------------------------------- #
async def orchestrate() -> str:
    state = {}

    # Phase 1 — independent agents run concurrently
    print("Phase 1: flights + nightlife + stay (parallel)...", file=sys.stderr)
    state["flights"], state["nightlife"], state["stay"] = await asyncio.gather(
        run_flights(state), run_nightlife(state), run_stay(state)
    )

    # Phase 2 — itinerary depends on flights
    print("Phase 2: itinerary...", file=sys.stderr)
    state["itinerary"] = await run_itinerary(state)

    # Phase 3 — verification loop (loop lives in the orchestrator)
    for i in range(1, MAX_ITERATIONS + 1):
        print(f"Phase 3: verification pass {i}...", file=sys.stderr)
        verdict = parse_verifier(await call_agent(
            VERIFIER_SYS,
            f"{TRIP_BRIEF}\n\nFLIGHTS:\n{state['flights']}\n\n"
            f"NIGHTLIFE:\n{state['nightlife']}\n\nSTAY:\n{state['stay']}\n\n"
            f"ITINERARY:\n{state['itinerary']}",
            model=ORCH_MODEL, use_search=False, max_tokens=1200,
        ))
        print(f"  -> {verdict.get('status')}: {verdict.get('notes','')}", file=sys.stderr)

        if verdict.get("status") == "APPROVED":
            break

        revisions = verdict.get("revisions") or {}
        if not revisions:
            break  # nothing actionable; stop looping

        # Re-run only the named agents, in parallel
        names = [n for n in revisions if n in DISPATCH]
        results = await asyncio.gather(
            *(DISPATCH[n](state, revisions[n]) for n in names)
        )
        for n, r in zip(names, results):
            state[n] = r
        # If flights or stay changed, the itinerary may need re-aligning. The verifier
        # usually re-flags it next loop, but force a refresh now to converge faster.
        if ("flights" in names or "stay" in names) and "itinerary" not in names:
            state["itinerary"] = await run_itinerary(
                state, "flights and/or stay were updated; re-align times and base location"
            )
    else:
        print("  -> max iterations reached; synthesizing best effort.", file=sys.stderr)

    # Phase 4 — synthesize the final deliverable
    print("Phase 4: synthesizing final itinerary...", file=sys.stderr)
    final = await call_agent(
        SYNTH_SYS,
        f"{TRIP_BRIEF}\n\nFLIGHTS:\n{state['flights']}\n\n"
        f"NIGHTLIFE:\n{state['nightlife']}\n\nSTAY:\n{state['stay']}\n\n"
        f"ITINERARY:\n{state['itinerary']}",
        model=ORCH_MODEL, use_search=False, max_tokens=4000,
    )
    return final


async def main():
    if not os.getenv("ANTHROPIC_API_KEY"):
        sys.exit("Set ANTHROPIC_API_KEY first.")
    final = await orchestrate()
    out = f"kasol_itinerary_{datetime.now():%Y%m%d_%H%M}.md"
    with open(out, "w") as f:
        f.write(final)
    print(f"\n{'='*70}\n{final}\n{'='*70}\nSaved to {out}")


if __name__ == "__main__":
    asyncio.run(main())
