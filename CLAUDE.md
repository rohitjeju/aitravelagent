# Kasol Trip Orchestrator — main-session rules

## Trip brief (hard constraints)
- Travellers: 10 adults [EDIT] · Origin: Pune (PNQ) . Budget: mid-high range 
- Destination: Kasol, Parvati Valley, Himachal Pradesh.
- Airports: KUU (~30 km / ~1 hr) primary; DEL (~12 hr drive) and IXC (~8 hr) alternates.
  Direct KUU flights are thin — always compare fly-to-DEL/IXC-then-drive.
- 3 nights, within 12-21 Jul 2026, MUST include a weekend (Sat 18 / Sun 19).
  Anchor: Fri 17 -> Mon 20 Jul 2026. Currency INR. Mid-July = monsoon (plan for delays).

## Orchestration protocol
1. Spawn `flight-scout`, `nightlife-scout`, and `stay-scout` IN PARALLEL (one turn, all three).
2. When they return, spawn `itinerary-architect`, passing it the chosen flight option, the chosen
   stay (area + check-in/out), and the nightlife shortlist.
3. Spawn `trip-verifier` with all four outputs.
4. LOOP (max 3 passes): if the verifier returns revision requests, re-spawn ONLY the named agents
   (in parallel where independent), feed them the verifier's note, then re-run
   `itinerary-architect` if flights OR stay changed, and re-verify. Stop when the verifier returns
   APPROVED or after 3 passes.
5. THEN synthesize the final deliverable yourself (the main session has all results):
   - One-line summary · Itinerary table · Flights table · Ground-transport table ·
     Accommodation table (mark the pick) · Nightlife shortlist · INR cost summary
     (Flights+Cab+Stay+Food/Activities est=Grand total) · 3 booking tips + open risks.
     Note the date prices were pulled.

## Notes
- Sub-agents can't spawn sub-agents — never ask one scout to call another. Routing happens here.
- Keep each scout's output tight; they report a summary back, not their full search transcript.
