# Grand Vista — Hotel Operations Automation

**Python · REST API integration · Event-driven automation · Business process analysis · Exception management · Automated testing**

## Overview

I developed this hotel operations automation project to explore how a simulated 20-room hotel could coordinate room allocation, housekeeping, maintenance and guest communication using one event-driven Python engine. The portfolio version preserves the original decision logic and adds a self-contained fictional simulator, allowing recruiters to review and run the project without any external API or credentials.

This is a personal assessment-inspired project, not a system deployed for a real hotel or a claim of commercial business impact.

## Try it locally — no API required

Requires Python 3.10+ (standard library only). Download or clone this repository and open the folder in VS Code or a terminal.

```bash
python demo.py
python -m unittest discover -s tests -v
```

On Windows, replace `python` with `py -3` if necessary. No pip installation, API key, account or internet access is needed. The demonstration uses the actual `HotelBot.tick()` event engine and its existing room/message rules; the in-memory adapter records simulated actions instead of sending HTTP requests. It writes no hotel logs or checkpoints.

### Example results from the offline demo

| Scenario | Observed outcome |
| --- | --- |
| Guest requiring step-free access | Assigned room 103 on floor 1 |
| Guest requesting floor 3 or above | Assigned room 301 on floor 3 |
| Empty dirty rooms | Two cleaning assignments scheduled within capacity |
| Leaking shower | Repair scheduled and guest reply drafted |
| Duplicate-charge complaint | Flagged for human review; no refund approved |
| Breakfast enquiry | Draft response generated |
| Repeated processing tick | No duplicate actions |
| Guest checkout | Room queued for cleaning |

Actual summary from the walkthrough:

```text
Room assignments: 2
Guest replies (simulated): 3
Cleaning assignments: 3
Repair assignments: 1
Human review required: 1
PASS: accessibility, preference, cleaning capacity, message triage,
      repair scheduling, duplicate prevention and checkout cleanup.
No messages sent, no external service accessed.
```

## Business problem and requirements

Hotel operations depend on accurate, timely coordination between reception, housekeeping and maintenance. A room must be suitable and ready before allocation; limited staff capacity, stale booking reports, duplicate events and unresolved guest issues can disrupt service.

| Requirement | Decision logic |
| --- | --- |
| Room allocation | Check occupancy, cleanliness, room type and accessibility; consider eligible guest preferences |
| Housekeeping | Schedule dirty empty rooms within a two-cleaner capacity |
| Maintenance | Queue room issues using priority and deadline; track one active repair |
| Guest communication | Rule-based multi-topic classification, draft replies and escalation for safety/refund issues |
| Operational exceptions | Present urgent notices to an operator; handle supported room blocks and relocations |
| Reliability | Deduplicate events, reconcile uncertain actions, use bounded retries and avoid blindly replaying ambiguous writes |

## Architecture

```mermaid
flowchart TD
    A[Offline fictional simulator] --> C[Event orchestration]
    B[Compatible authorised REST API] --> D[HTTP client]
    D --> C
    C --> E[Room and message rules]
    E --> F[Allocation, cleaning and repair queues]
    E --> G[Guest reply and escalation]
    F --> H[Simulated or authorised actions]
    G --> H
    C --> I[Audit and recovery support]
```

| Module | Purpose |
| --- | --- |
| `demo.py` | Independent in-memory adapter and deterministic offline walkthrough |
| `hotel_bot.py` | Event processing, state reconciliation, queues, operational console and checkpoint support |
| `hotel_rules.py` | Room eligibility, preferences, message classification and response rules |
| `hotel_api.py` | JSON/HTTP client with request spacing, bounded retries and ambiguous-write handling |
| `tests/test_hotel.py` | Mock API tests, rule tests and regression cases |

## Testing and reliability

**39 automated tests passed locally.** The suite exercises room eligibility, accessibility, floor preferences, booking changes and stale state, cleaning and repair capacity, message escalation, urgent notices, event pagination, duplicate handling, checkpoint recovery, safe HTTP retry behaviour and uncertain replies. All tests use mock data or mocked HTTP; no external service is called.

The offline demo also verifies its scenario outcomes at runtime, including duplicate prevention. It is deliberately narrower than a complete production hotel simulator.

## Skills demonstrated

- Python automation, REST APIs, JSON and event-driven workflows
- Business requirements analysis, process mapping and exception handling
- Operational prioritisation, human-in-the-loop escalation and service continuity
- State reconciliation, API error handling, test design and regression testing

## Project background and technical scope

AI-assisted development tools supported implementation and iterative refinement; my contribution included understanding the operational requirements, defining practical decision rules, testing behaviour and using feedback to improve the approach.

The original assessment endpoint and instructions are excluded from the current portfolio files. Fictional sample data is used throughout. The full engine remains available for use with a compatible authorised API, but the client now defaults to a local placeholder; no live integration is provided or tested. The standalone demo and tests are the recommended evaluation path. The original decision logic remains unchanged apart from documentation and user-facing wording, and the new simulator is separate from it. This is not a production-ready hotel system or an AI model: runtime classifications are deterministic rules rather than calls to an external AI service.
