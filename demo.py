"""Offline walkthrough of the real hotel engine using a fictional in-memory adapter."""
from collections import Counter
import logging
import sys

from hotel_bot import HotelBot
from hotel_rules import suitable


class DemoHotel:
    """Only implements operations needed for the walkthrough; never uses HTTP."""

    def __init__(self):
        self.hotel_time = "09:00"
        self.rooms = {
            floor * 100 + index: {
                "room": floor * 100 + index, "floor": floor,
                "type": "single" if index <= 2 else "double" if index <= 4 else "family",
                "clean": True, "occupied_by": None, "cleaner_inside": False,
            }
            for floor in range(1, 5) for index in range(1, 6)
        }
        self.rooms[104]["clean"] = False
        self.rooms[201]["clean"] = False
        self.bookings = {
            "DEMO-001": {"booking_id": "DEMO-001", "guest": "Demo Guest A",
                         "room_type": "double", "status": "booked",
                         "step_free": True, "comment": "I cannot climb stairs."},
            "DEMO-002": {"booking_id": "DEMO-002", "guest": "Demo Guest B",
                         "room_type": "single", "status": "booked",
                         "step_free": False, "comment": "Please put me on floor 3 or higher."},
        }
        self.events = []
        self.calls = []
        self.active_repair = None

    def emit(self, kind, **data):
        self.events.append({"event_id": len(self.events) + 1, "type": kind,
                            "occurred_at": self.hotel_time, "data": data})

    def get(self, path, params=None):
        if path == "status":
            return {"finished": False, "hotel_time": self.hotel_time}
        if path == "rooms":
            return {"rooms": [dict(r) for r in self.rooms.values()]}
        if path == "bookings":
            return {"bookings": [dict(b) for b in self.bookings.values()]}
        if path == "events":
            after = int(params["after"])
            events = [e for e in self.events if e["event_id"] > after][:50]
            return {"events": events, "next": events[-1]["event_id"] if events else after}
        raise ValueError(f"Unsupported demo read: {path}")

    def post(self, path, body):
        # Enforce demo invariants before recording a simulated action.
        if path == "assign":
            bid, rn = body["booking_id"], body["room"]
            room = self.rooms[rn]
            if room["occupied_by"] or not room["clean"] or room["cleaner_inside"]:
                raise RuntimeError("Invalid room allocation")
            if not suitable(self.bookings[bid], room):
                raise RuntimeError("Incompatible room")
            room["occupied_by"] = bid
            self.bookings[bid].update(room=rn, status="checked_in")
        elif path == "clean":
            room = self.rooms[body["room"]]
            if room["occupied_by"] or room["clean"] or room["cleaner_inside"]:
                raise RuntimeError("Invalid cleaning assignment")
            if sum(r["cleaner_inside"] for r in self.rooms.values()) >= 2:
                raise RuntimeError("Cleaning capacity exceeded")
            room["cleaner_inside"] = True
        elif path == "repair":
            if self.active_repair is not None:
                raise RuntimeError("Repair capacity exceeded")
            self.active_repair = body["room"]
        elif path == "reply":
            if any(a == "reply" and b["message_id"] == body["message_id"]
                   for a, b in self.calls):
                raise RuntimeError("Duplicate reply")
        else:
            raise ValueError(f"Unsupported demo write: {path}")
        self.calls.append((path, dict(body)))
        return {"success": True, "hotel_time": self.hotel_time}

    def complete_cleaning(self, rn):
        self.rooms[rn].update(clean=True, cleaner_inside=False)
        self.emit("cleaning.finished", room=rn)

    def complete_repair(self):
        rn = self.active_repair
        if rn is not None:
            self.active_repair = None
            self.emit("repair.finished", room=rn)

    def checkout(self, bid):
        rn = self.bookings[bid]["room"]
        self.rooms[rn].update(occupied_by=None, clean=False)
        self.bookings[bid].update(status="checked_out", room=None)
        self.emit("guest.checked_out", booking_id=bid, room=rn)


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stdout)
    api = DemoHotel()
    bot = HotelBot(api)  # No checkpoint, file writes, API key or network.
    print("GRAND VISTA | OFFLINE HOTEL OPERATIONS DEMO")
    print("20 fictional rooms | original decision engine | no network\n")

    print("=== 09:00 | ARRIVALS AND HOUSEKEEPING ===")
    for bid in api.bookings:
        api.emit("guest.arrived", booking_id=bid)
    bot.tick()
    assigned = {bid: b.get("room") for bid, b in api.bookings.items()}
    require(assigned["DEMO-001"] is not None and assigned["DEMO-001"] // 100 == 1,
            "Step-free allocation failed")
    require(assigned["DEMO-002"] is not None and assigned["DEMO-002"] // 100 >= 3,
            "Floor preference failed")
    require(sum(r["cleaner_inside"] for r in api.rooms.values()) == 2,
            "Expected two active cleaners")
    print("Allocation:", assigned)

    print("\n=== 09:15 | MESSAGE TRIAGE ===")
    api.hotel_time = "09:15"
    messages = [
        ("M001", "DEMO-001", "The shower is leaking."),
        ("M002", "DEMO-002", "I was charged twice."),
        ("M003", "DEMO-002", "What time is breakfast?"),
    ]
    for mid, bid, msg in messages:
        api.emit("message.received", message_id=mid, booking_id=bid, text=msg)
    bot.tick()
    replies = {b["message_id"]: b for a, b in api.calls if a == "reply"}
    for mid, _, msg in messages:
        reply = replies[mid]
        print(f"{mid} | {msg} | topics={', '.join(reply['topics'])}"
              f" | escalation={reply['escalate']}")
        print(f"  Draft: {reply['text']}")
    require(replies["M002"]["escalate"], "Refund did not escalate")
    require(api.active_repair == assigned["DEMO-001"], "Repair was not scheduled")
    before = len(api.calls)
    bot.tick()
    require(len(api.calls) == before, "Repeated tick produced duplicate actions")

    print("\n=== 10:00 | SERVICE COMPLETION AND CHECKOUT ===")
    api.hotel_time = "10:00"
    for rn, room in api.rooms.items():
        if room["cleaner_inside"]:
            api.complete_cleaning(rn)
    api.complete_repair()
    api.checkout("DEMO-001")
    bot.tick()
    require(api.rooms[assigned["DEMO-001"]]["cleaner_inside"],
            "Checkout cleaning was not scheduled")
    counts = Counter(action for action, _ in api.calls)
    print("\n=== DEMO RESULTS ===")
    print(f"Room assignments: {counts['assign']}")
    print(f"Guest replies (simulated): {counts['reply']}")
    print(f"Cleaning assignments: {counts['clean']}")
    print(f"Repair assignments: {counts['repair']}")
    print(f"Human review required: {sum(b['escalate'] for b in replies.values())}")
    print("PASS: accessibility, preference, cleaning capacity, message triage,")
    print("      repair scheduling, duplicate prevention and checkout cleanup.")
    print("No messages sent, no external service accessed.")


if __name__ == "__main__":
    main()
