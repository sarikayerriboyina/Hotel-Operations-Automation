# Grand Vista Hotel — CBIT automation assessment

An event-driven Python program for a **pretend** 20-room hotel. It uses the
documented hotel API, not its own database or a web interface. No external AI
service or paid dependency is necessary. All normal decisions run automatically;
the operator can intervene when an unexpected notice appears.

## 1. Quick start (Windows, VS Code)

1. Extract the ZIP into a new folder (do not run from inside the ZIP).
2. In VS Code choose **File > Open Folder** and select the extracted
   `CBIT_Hotel_Automation` folder. Open **Terminal > New Terminal**.
3. Run the offline tests (these NEVER contact the assessment API):

   ```powershell
   python -m unittest discover -s tests -v
   ```

   If `python` is not recognised, try `py -3` instead of `python`.
   You need Python 3.10 or newer. The program uses only the standard library,
   so no pip install is necessary. You can reuse your existing virtual
   environment, if desired.

4. Create your private configuration:

   ```powershell
   Copy-Item .env.example .env
   notepad .env
   ```

   In Notepad, paste your private assessment key after `HOTEL_API_KEY=`.
   Save and close. **Never upload .env or paste your key in logs/GitHub.**
   Alternatively, skip .env: the program prompts for your key privately when
   it starts. Do not pass it as a command line argument.

5. On the assessment webpage, click **Start a practice day** first (12
   minutes). Immediately return to VS Code and run:

   ```powershell
   python hotel_bot.py
   ```

   Keep the terminal open and keep the laptop awake. Do NOT start a live day
   from this program; the assessment page controls it. This program performs
   API writes only when you explicitly run it.

6. Watch the terminal for `URGENT NOTICE` and read the original instruction.
   See section 3 for commands. Continue until you see DAY FINISHED, then check
   your actual assessment score on the website. If the website says the day
   has ended but the bot doesn't stop, press Ctrl+C.

7. Use practice feedback to improve the rules before you click **Start the
   final run**. The final run is only once and lasts approximately 30 minutes.
   The task must be started within the assessment's six-hour deadline.

### Optional commands

`python hotel_bot.py --check`: sends only GET /status to the live API.
This is NOT an offline test; use it only when you want to check connectivity.

`python hotel_bot.py --resume`: resume **the same ongoing day** from the
local state checkpoint if the bot exits unexpectedly. Never use --resume
for a new practice or final day because its event cursor belongs to the
previous run. For a new day just use `python hotel_bot.py`.

## 2. What the program does

| Score category | Implementation |
|---|---|
| Arrival allocation (30) | Uses fresh /rooms state and event arrivals, assigns clean/free rooms, never smaller than booked; step-free guests only get floor 1. Prioritises waiting guests and reserves rooms during uncertain assignments. |
| Guest comments (15) | Recognises explicit floor/room requests, accessibility, high/low/quiet floors, room upgrades, avoid-room/floor requests, and near/same-floor requests referencing a room or another guest. Soft preferences are weighed against capacity and availability. |
| Housekeeping (10) | Queues all empty dirty rooms, oldest first; tracks maximum two cleaners and completion events; checks occupancy before every assignment of a cleaner. |
| Messages and repairs (20) | Multi-label topic classification; safety/refund escalation only; guest-specific replies, prioritised safety deadlines; one repair person with an earliest-deadline queue and completion events. |
| Unexpected notice (25) | Prints original notice in a prominent alert; extracts explicit deadlines when possible; cautiously blocks explicit closure targets and relocates only for clear move instructions; offers manual commands for arbitrary notices. |

Architecture:

```text
Assessment API
   | GET status / rooms / bookings / events (cursor and pagination)
   v
hotel_api.py -- HTTP, JSON, rate limiting, bounded retry
   |
   v
hotel_bot.py -- event overlays + current room state + queues
   |
   v
hotel_rules.py -- room compatibility / preferences / message topics
   |
   v
POST assign / clean / repair / reply
   |
   +-- hotel.log -- action audit
   +-- .hotel_state.json -- same-day recovery checkpoint
   +-- operator console -- notice handling
```

The API client spaces requests at least 0.26 real seconds apart (under the
5 requests/second cap), retries GET failures with bounded backoff and
retries explicit HTTP 429 rejections. Timeout/5xx on a POST may mean it
already happened: the bot does not blindly replay it. Assignment and
cleaning are reconciled via room state, repair reservations via completion
events, and an uncertain message reply is flagged for manual review.

The booking report is delayed, so new booking events, booking changes,
cancellations, arrivals and check-outs overlay the report. The bot uses live
room occupancy and maintains a server event cursor. A fresh day starts at
cursor 0. Dirty/repair work is done by limited-capacity queues.

## 3. Handling the unexpected notice

**Important:** no notice text or notice-action API is specified. The notice
is a real instruction, not just a message you can acknowledge. The bot
can't promise it understands a new notice. You must read the notice and
ensure the required POST actions happen before its hotel-time deadline.
Do not waste the whole simulated deadline waiting for advice. The bot
continues in the background while you type a command and press Enter.

| Terminal command | What happens |
|---|---|
| `help` | Lists available commands |
| `status` | Summary of hotel operations and open notices |
| `notices` | Prints full original notices |
| `rooms` | Shows live room status and blocked rooms |
| `bookings` | Shows booking IDs, guest names, types and comments |
| `messages` | Shows messages and reply status |
| `block 304` / `block floor 3` | Prevents new assignments; does NOT move occupants |
| `unblock 304` / `unblock floor 3` | Restores room eligibility |
| `relocate 304` / `relocate floor 3` | Blocks target, attempts suitable moves |
| `move B123 205` | Moves a specific guest to a free/clean/suitable room; replace B123 with actual booking ID |
| `assign B123 205` | Assigns an arriving guest to a suitable room |
| `repair 304` | Queues or starts maintenance |
| `clean 304` | Cleans if free, dirty and a cleaner is available |
| `reply M123 "Thank you. Reception will assist." question` | Sends a manual reply with classified and additional declared topic(s) |
| `ack 1` | Marks notice #1 reviewed **locally only**; does NOT resolve it on server |
| `pause` / `resume` | Pauses/resumes automated actions; continues polling |
| `quit` | Stops program |

Example: notice says "Room 304 is unusable. Move its guest by 14:00."
The bot might automatically block 304 and relocate the guest, but verify
with `rooms` and `bookings`. If it didn't relocate, type `relocate 304`,
or use `move ACTUAL_BOOKING_ID SUITABLE_ROOM` with the actual values.
If the instruction names a particular destination, check its availability
and suitability and use the explicit move command. If a notice instead
requires a different action, follow that exact action, not the example.
Use `pause` only briefly if automated activity conflicts with the instruction.

## 4. GitHub submission (after final run)

Open the extracted project in VS Code. In PowerShell:

```powershell
git init
git add .
git status
```

Check that **.env, hotel.log, .hotel_state.json and any private test data
are NOT listed**. The .gitignore excludes those. If sensitive material is
staged by mistake, remove it before committing. Never publish the API key,
guest details, or assessment screenshots.

```powershell
git commit -m "Build event-driven hotel operations automation"
git branch -M main
```

Create a new GitHub repository using your account. Copy the repository URL
from GitHub and use it in these commands:

```powershell
git remote add origin YOUR_GITHUB_REPOSITORY_URL
git push -u origin main
```

If Git asks for authentication, use GitHub's normal sign-in flow. Confirm
that the repository contains the Python source, README, tests, requirements,
.env.example and .gitignore, but no credential or log file. Share the code
URL with CBIT as requested; use the repository visibility required by them.

## 5. Short video explanation (adapt to your actual results)

Explain your work honestly, including AI-assisted development authorised
by the assessment. Suggested points (do not claim a score you didn't get):

- I built a Python-based autonomous hotel operations program which
  integrates with a REST API and reacts to live booking and guest events.
- Python's standard libraries handle HTTP, JSON and logging; rule-based
  decision-making protects hard constraints like room type, step-free access,
  cleaner capacity and refund escalation.
- I use local state overlays to prevent an outdated booking report from
  overriding newer events. I track room availability and service queues.
- I included retries, rate limiting, a recovery checkpoint and a manual
  intervention interface for unexpected operational notices.
- This solves real hospitality problems: avoid missed arrivals, improve
  guest response times, coordinate housekeeping and maintenance, and reduce
  repetitive manual work while keeping managers in control.
- Mention the actual notice, practice results, what changed, and what you
  would improve.

## 6. Testing and limitations

The unit test suite runs with a mock API and checks room selection,
accessibility, preferences, event pagination, stale reports, cleanup
capacity, urgent messages, repair queues, notice closures, POST uncertainty,
retry behaviour and checkpoint restoration.

The real server was **not contacted during development**. Its exact JSON
response nesting, status strings, comment wording and notice format may
differ; the practice run is essential. The provided API spec does not
describe a room's view, distance from lifts, bed layout or noise map.
Quiet/high/low and adjacent-room preferences are best-effort heuristics.
No invented facility times or money-back promises are sent. Keyword
classification is not a substitute for full language understanding; review
the practice score and messages for missed topics. Notices with unusual
requirements require operator judgement. The checkpoint is not a transactional
database; an interruption at the instant of an accepted write can still
require manual verification. Never replay uncertain replies without checking.

No score is guaranteed. Follow the real assessment page's instructions
and use its actual feedback.

## Version 2 — practice-feedback improvements

The first live practice exposed six arrivals with only booking IDs, no room
type or accessibility data in the retained report. V2 polls the report more
frequently while an incomplete booking waits, reads nested/aliased booking
fields, logs missing fields, and tries a best-effort fallback before the
30-minute deadline. At 15 hotel minutes it prefers a family room, on floor 1
where available; at 24 minutes it considers the largest free suitable room
under the information available. Known hard constraints still apply.
**Without the actual booking data, fallback suitability and guest preferences
cannot be guaranteed**, because a fallback to a smaller room or non-accessible
floor could be unsuitable for an unknown booking. Inspect the practice result.

V2 automatically interprets explicit "empty and clean" room inspection notices:
it reserves the rooms, relocates identified guests, prioritises cleaning,
retains the reservation until the stated hold expires, and releases the rooms
at the end. This is a general pattern, not a universal notice interpreter.
Inspect every notice, especially if the final scenario differs.

Raw event payloads are now retained in local hotel_events.jsonl for debugging.
It contains pretend guest details and must stay private. The .gitignore
excludes this diagnostic file. Tests use a mock API and never require a key.

For a fresh installation, copy .env.example to .env and enter the private
key as before, or privately copy .env from the original project folder.
Do not copy the old checkpoint to a fresh practice day. Start as normal with
python hotel_bot.py.

## Version 3 — second practice feedback
V3 deduplicates replayed events by event_id (not sequence number), protects
newer check-in state from late booking creation events, parses 12-hour clock
arrival times, understands explicit floor ranges and heights/stairs concerns,
and reserves suitable free floor-1 capacity for known upcoming step-free
arrivals. If there is insufficient space for an imminent known accessible
booking it may proactively relocate a known non-access guest to a suitable
upper-floor room, only when needed and sufficiently early to clean the room.

Unknown accessibility is treated conservatively as requiring floor 1. For
unknown room type, the fallback prefers a family room, then the largest
available first-floor room as the arrival deadline nears. Without the missing
booking data, room-size and comment suitability cannot be guaranteed and
the guest may still have to wait if there is no safe room. The bot will not
guess that unknown accessibility means upper floors are safe.

The bot also records changing booking reports to hotel_booking_reports.jsonl.
Do not commit this private file, the event log, .env, or state checkpoint.
The final notice may differ from practice: monitor it live.

## Version 4 — third practice feedback
Every recorded practice booking report contained the same eight booking IDs.
V4 follows explicit booking report pagination metadata (e.g. next_offset,
next_page, next_cursor), and if an eight-row result has no useful continuation
it makes one bounded series of read-only probes using the documented /bookings
endpoint's common list query parameters. Those queries MAY be ignored by the
actual server; this is a hypothesis, not proof that pagination exists.
API rate limiting still applies. The report metadata is saved privately as
hotel_report_metadata.jsonl. If no supported option reveals more bookings,
missing details cannot be reconstructed from an arrival event alone.

V4 removes V3 proactive moves, retaining passive reservations and explicit
notice-driven moves. No fallback into a smaller room is allowed when room
type is unknown; only a family room is considered, on floor 1 if accessibility
is unknown. A guest may leave rather than be sent to a potentially unsuitable
room. Explicit bigger-bed requests constrain room size. Operator command
details BOOKING_ID double true "verified comment" can record ONLY actual booking
information visible on the platform; never guess. No API key or real guest
information should be committed to GitHub.

Version 4 supersedes earlier README claims about proactive moves or fallback
to smaller rooms. Watch the final notice: the final incident differs from
practice. Offline tests do not prove live pagination or guarantee the score.

## Version 5 — targeted guest-message improvement
V4 reached 96, 94 and 96 in practice; V5 leaves the hotel engine and room,
cleaning, incident, API and checkpoint logic unchanged. Only message rules
were enhanced: foreign-language maintenance recognition, electrical hazards
classified as both safety and room problems with repair, lost-property
descriptions such as a coloured jacket, distinguishing independent general
questions from other enquiries, and clear escalation without trusting claimed
refund approval in untrusted guest text. Spanish maintenance replies may be
in Spanish. Added six regression tests based on observed practice scenarios.
No external AI model is called at runtime. New guest language may still
require operator review; final scoring is not guaranteed.
