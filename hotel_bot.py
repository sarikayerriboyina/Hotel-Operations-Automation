"""Hotel event-processing engine. Use only an authorized, compatible simulation API."""
import argparse
import getpass
import json
import logging
import os
from pathlib import Path
import queue
import re
import shlex
import sys
import threading
import time
from urllib.parse import urlparse, parse_qsl

from hotel_api import HotelAPI, APIError
from hotel_rules import (ARRIVED, STAYING, TERMINAL, available, choose_room,
                         classify, hotel_minutes, norm, prefs, related_room, RANK,
                         reply_text, room_id, suitable, truth)

ROOT = Path(__file__).resolve().parent
LOG = logging.getLogger("hotel")

def config_key():
    # Environment takes priority. No key is ever printed or written by this program.
    value = os.environ.get("HOTEL_API_KEY")
    if not value and (ROOT / ".env").exists():
        for line in (ROOT / ".env").read_text(encoding="utf-8-sig").splitlines():
            if line.strip().startswith("HOTEL_API_KEY="):
                value = line.split("=",1)[1].strip().strip('"').strip("'")
                break
    return value or getpass.getpass("Paste hotel API key (hidden): ").strip()

def records(response, name):
    data = response.get(name)
    if data is None and isinstance(response.get("data"),dict):
        data = response["data"].get(name)
    if data is None and isinstance(response.get("data"),list):
        data = response["data"]
    if isinstance(data, list):
        return [x for x in data if isinstance(x,dict)]
    if isinstance(data, dict):
        return [({("booking_id" if name=="bookings" else "room" if name=="rooms" else "event_id"): key, **x})
                for key,x in data.items() if isinstance(x,dict)]
    raise APIError(f"Unexpected /{name} payload (no list of records)")

def booking_fields(data):
    """Recognise flat and nested booking details without discarding the originals."""
    result = dict(data)
    for key in ("booking", "details", "booking_details", "booking_data", "attributes"):
        if isinstance(data.get(key), dict):
            result.update(data[key])
    for dest, keys in {
        "booking_id": ("bookingId", "id"), "room_type": ("roomType", "requested_room_type", "requested_type"),
        "step_free": ("stepFree", "accessible", "requires_step_free"),
        "comment": ("comments", "guest_comment", "special_requests", "notes"),
        "arrival_time": ("arrivalTime", "arrival"), "checkout_due": ("checkoutDue",),
        "guest": ("guest_name", "guestName"),
    }.items():
        if result.get(dest) is None:
            for key in keys:
                if result.get(key) is not None:
                    result[dest] = result[key]; break
    if result.get("room_type") is None and norm(result.get("type")) in ("single","double","family"):
        result["room_type"] = result["type"]
    if isinstance(result.get("guest"),dict):
        g = result["guest"]
        result["guest"] = g.get("name") or g.get("full_name") or " ".join(str(g.get(k,"")) for k in ("first_name","last_name")).strip()
    return result

def booking_id(data):
    value = data.get("booking_id", data.get("id"))
    return str(value) if value is not None else None

def finished(response):
    inner = response.get("data", {})
    if not isinstance(inner,dict):
        inner = {}
    return any(truth(x.get(key)) for x in (response,inner)
               for key in ("finished","day_finished","is_finished","complete","ended","day_over","is_complete","day_complete")) or any(
        norm(x.get(key)) in ("finished","completed","complete","ended","over")
        for x in (response,inner) for key in ("status","day_status","state"))

class HotelBot:
    def __init__(self, api, checkpoint=None):
        self.api = api
        self.bookings = {}
        self.overlays = {}
        self.rooms = {}
        self.cursor = 0
        self.seen_event_ids = set()
        self.waiting = {}       # booking id -> arrival minute
        self.dirty_since = {}
        self.cleaning = {}      # accepted or uncertain clean requests
        self.repairs = {}       # room -> oldest request deadline
        self.active_repair = None
        self.messages = {}
        self.replied = set()
        self.uncertain_replies = set()
        self.assign_pending = {} # booking -> (room, hotel minute)
        self.blocked_rooms = set()
        self.blocked_floors = set()
        self.notices = []
        self.relocations = set()
        self.inspection_rooms = {}  # room -> {deadline, release}
        self.report_signature = None
        self.booking_page_mode = None
        self.report_metadata_signature = None
        self.fallback_warned = set()
        self.commands = queue.Queue()
        self.paused = False
        self.stop = False
        self.checkpoint = checkpoint
        self.last_report = -100
        self.last_status = -100
        self.last_summary = -100
        self.cooldown = {}      # explicit failures: retry after a short real delay

    @property
    def minute(self):
        return hotel_minutes(self.api.hotel_time)

    def say(self, msg, *args):
        LOG.info("[%s] " + msg, self.api.hotel_time, *args)

    def patch(self, bid, values):
        self.overlays.setdefault(bid, {}).update(values)
        self.bookings.setdefault(bid, {"booking_id":bid}).update(values)

    def report_continuations(self,response,rows):
        """Only follow booking-list query parameters, never external URLs."""
        meta={}
        for obj in (response,response.get("data",{}),response.get("pagination",{}),response.get("meta",{}),response.get("links",{})):
            if isinstance(obj,dict): meta.update(obj)
        for k in ("pagination","meta","links"):
            if isinstance(meta.get(k),dict): meta.update(meta[k])
        for field,param in (("next_page","page"),("next_offset","offset"),("next_cursor","cursor"),("next_after","after"),("next","after")):
            nxt=meta.get(field)
            if nxt in (None,False,"",0): continue
            if isinstance(nxt,dict):
                params={k:v for k,v in nxt.items() if k in ("page","offset","cursor","after","limit","page_size")}
                if params: yield params
            elif isinstance(nxt,str) and ("?" in nxt or nxt.startswith("http")):
                u=urlparse(nxt)
                if u.path and not u.path.rstrip("/").endswith("/bookings"): continue
                params={k:v for k,v in parse_qsl(u.query) if k in ("page","offset","cursor","after","limit","page_size")}
                if params: yield params
            elif isinstance(nxt,(int,str)) and not isinstance(nxt,bool):
                yield {param:nxt}
                if field=="next":
                    for alt in ("cursor","offset","page"):
                        yield {alt:nxt}
        page=meta.get("page")
        total_pages=meta.get("total_pages")
        if isinstance(page,int) and isinstance(total_pages,int) and page<total_pages:
            yield {"page":page+1}

    def fetch_booking_report(self):
        response=self.api.get("bookings")
        initial=records(response,"bookings")
        rows={booking_id(booking_fields(x)):x for x in initial if booking_id(booking_fields(x))}
        shape={k:v for k,v in response.items() if k not in ("bookings","data","hotel_time")}
        if isinstance(response.get("data"),dict):
            shape["data_keys"]=list(response["data"])
            shape["data_metadata"]={k:v for k,v in response["data"].items() if k!="bookings"}
        shape["first_page_records"]=len(initial)
        sig=json.dumps(shape,sort_keys=True,default=str)
        if sig!=self.report_metadata_signature:
            self.report_metadata_signature=sig
            if self.checkpoint:
                try:
                    with (ROOT/"hotel_report_metadata.jsonl").open("a",encoding="utf-8") as audit:
                        audit.write(json.dumps({"hotel_time":self.api.hotel_time,"metadata":shape},ensure_ascii=False)+"\n")
                except OSError: pass
            self.say("Booking report metadata: %s",shape)
        seen_queries=set()
        def follow(params):
            key=json.dumps(params,sort_keys=True)
            if key in seen_queries: return None,False
            seen_queries.add(key)
            try:
                result=self.api.get("bookings",params)
                page=records(result,"bookings")
                added=False
                for x in page:
                    bid=booking_id(booking_fields(x))
                    if bid and bid not in rows:
                        rows[bid]=x; added=True
                    elif bid:
                        rows[bid]={**rows[bid],**x}
                return result,added
            except APIError as exc:
                self.say("Booking list continuation unavailable: %s",exc)
                return None,False
        # Follow explicit metadata first; never follow a link outside the documented endpoint.
        current=response
        for _ in range(8):
            progress=False
            for params in self.report_continuations(current,rows):
                nxt,added=follow(params)
                if added:
                    current=nxt; progress=True; break
            if not progress: break
        # If a report appears capped at eight rows, try a few bounded
        # read-only list options once, only if no continuation was discovered.
        if len(rows)==len(initial) and len(initial)==8 and self.booking_page_mode is None:
            for mode,params in (("limit",{"limit":100}),("page_size",{"page_size":100}),("page",{"page":2}),("offset",{"offset":8})):
                nxt,added=follow(params)
                if added:
                    self.booking_page_mode=mode
                    self.say("Booking report continuation discovered: %s",mode)
                    break
            else: self.booking_page_mode="none"
        mode=self.booking_page_mode
        if mode in ("limit","page_size"):
            follow({mode:100})
        elif mode in ("page","offset"):
            for i in range(2,9):
                params={"page":i} if mode=="page" else {"offset":(i-1)*8}
                if json.dumps(params,sort_keys=True) in seen_queries: continue
                _,added=follow(params)
                if not added: break
        return list(rows.values())

    def refresh_bookings(self):
        report=self.fetch_booking_report()
        signature=json.dumps(sorted(report,key=lambda r:str(booking_id(booking_fields(r)))),sort_keys=True,default=str)
        if signature!=self.report_signature:
            self.report_signature=signature
            if self.checkpoint:
                try:
                    with (ROOT/"hotel_booking_reports.jsonl").open("a",encoding="utf-8") as audit:
                        audit.write(json.dumps({"hotel_time":self.api.hotel_time,"bookings":report},ensure_ascii=False)+"\n")
                except OSError: pass
            self.say("Booking report: %d records; %d with known room type",len(report),sum(norm(booking_fields(r).get("room_type")) in ("single","double","family") for r in report))
        for record in report:
            raw=booking_fields(record)
            bid = booking_id(raw)
            if bid is None:
                continue
            # A delayed report must never undo a newer event or successful assignment.
            raw={k:v for k,v in raw.items() if v is not None or k=="room"}
            self.bookings[bid] = {**self.bookings.get(bid,{}), **raw, **self.overlays.get(bid,{}), "booking_id":raw.get("booking_id",raw.get("id",bid))}
            status = norm(self.bookings[bid].get("status"))
            if status in ARRIVED and bid not in self.assign_pending:
                self.waiting.setdefault(bid, min(self.minute,hotel_minutes(self.bookings[bid].get("arrival_time") or self.api.hotel_time)))
            elif status in TERMINAL:
                self.waiting.pop(bid,None)

    def refresh_rooms(self):
        self.rooms = {}
        for room in records(self.api.get("rooms"), "rooms"):
            rn = room_id(room.get("room"))
            if rn is not None:
                self.rooms[rn] = {**room, "room":rn}
        for rn,r in self.rooms.items():
            if not truth(r.get("clean")) and not r.get("occupied_by"):
                self.dirty_since.setdefault(rn,self.minute)
            if truth(r.get("clean")) and not truth(r.get("cleaner_inside")):
                self.dirty_since.pop(rn,None)
                self.cleaning.pop(rn,None)
            if truth(r.get("cleaner_inside")):
                self.cleaning.setdefault(rn,self.minute)
        # Confirm ambiguous writes through live room state; never allocate twice.
        for bid,(rn,when) in list(self.assign_pending.items()):
            b = self.bookings.get(bid,{})
            if self.occupancy_matches(self.rooms.get(rn,{}),b):
                self.patch(bid,{"room":rn,"status":"checked_in"})
                self.waiting.pop(bid,None)
                self.assign_pending.pop(bid,None)
            elif self.minute - when > 12:
                # Reconcile before trying again: the guest may already be elsewhere.
                actual = self.actual_room(bid)
                if actual is not None:
                    self.patch(bid,{"room":actual,"status":"checked_in"})
                    self.waiting.pop(bid,None)
                self.assign_pending.pop(bid,None)
        # Accepted cleaning remains reserved until completion. Ambiguous calls
        # release only after 35 hotel minutes if the room is still dirty and idle.
        for rn,start in list(self.cleaning.items()):
            r = self.rooms.get(rn,{})
            if self.minute-start > 35 and not truth(r.get("cleaner_inside")):
                self.cleaning.pop(rn,None)

    @staticmethod
    def occupancy_matches(room, booking):
        occupant = room.get("occupied_by")
        if occupant in (None, "", False):
            return False
        if isinstance(occupant,dict):
            occupant = occupant.get("booking_id",occupant.get("guest",occupant.get("id")))
        return str(occupant).strip().lower() in {str(booking.get("booking_id","")).strip().lower(), str(booking.get("guest","")).strip().lower()}

    def actual_room(self,bid):
        b = self.bookings.get(bid,{"booking_id":bid})
        return next((rn for rn,r in self.rooms.items() if self.occupancy_matches(r,b)),None)

    def handle_event(self,event):
        event_id=event.get("event_id")
        if event_id is not None:
            event_id=str(event_id)
            if event_id in self.seen_event_ids:
                return
            self.seen_event_ids.add(event_id)
        typ = event.get("type")
        data = event.get("data") or {}
        if not isinstance(data,dict):
            data = {"text":str(data)}
        when = hotel_minutes(event.get("occurred_at") or self.api.hotel_time)
        data = booking_fields(data) if typ.startswith(("booking.","guest.")) else data
        bid = booking_id(data)
        if typ in ("booking.created","booking.changed") and bid:
            changes = data.get("changes",data.get("changed",{}))
            if not isinstance(changes,dict): changes = {}
            # Accept both flat change fields and documented "changes" objects.
            values = {k:v for k,v in data.items() if k in ("guest","room_type","children","step_free","nights","status","room","comment","arrival_time","checkout_due")}
            for k,v in changes.items():
                if k in ("guest","room_type","children","step_free","nights","status","room","comment","arrival_time","checkout_due"):
                    values[k] = v.get("new",v.get("to",v.get("new_value",v))) if isinstance(v,dict) else v
            field = data.get("field")
            if field in ("guest","room_type","children","step_free","nights","status","room","comment","arrival_time","checkout_due"):
                values[field] = data.get("new_value",data.get("value"))
            if typ=="booking.created" and norm(self.bookings.get(bid,{}).get("status")) in ARRIVED|STAYING|TERMINAL:
                # A late creation event can fill missing facts, not reset check-in.
                values={k:v for k,v in values.items() if k not in ("status","room") and self.bookings.get(bid,{}).get(k) is None}
            self.patch(bid,{"booking_id":data.get("booking_id",data.get("id",bid)),**values})
            self.say("%s: booking %s",typ,bid)
            if typ == "booking.created" or not values:
                self.last_report = -100
        elif typ == "booking.cancelled" and bid:
            self.patch(bid,{"status":"cancelled"})
            self.waiting.pop(bid,None)
            self.assign_pending.pop(bid,None)
            self.say("Cancellation: %s",bid)
        elif typ == "guest.arrived" and bid:
            details = {k:v for k,v in data.items() if k in ("guest","room_type","children","step_free","comment","room")}
            self.patch(bid,{"booking_id":data.get("booking_id",data.get("id",bid)),**details,"status":"arrived"})
            # An actual arrival event supersedes any older arrival_time in a stale report.
            self.waiting[bid]=when
            if norm(self.bookings[bid].get("room_type")) not in ("single","double","family"):
                self.last_report = -100
            self.say("Arrival: %s (type=%s, step_free=%s, comment=%s)",bid,self.bookings[bid].get("room_type","UNKNOWN"),self.bookings[bid].get("step_free","UNKNOWN"),self.bookings[bid].get("comment","UNKNOWN"))
        elif typ == "guest.checked_out" and bid:
            rn = room_id(data.get("room")) or room_id(self.bookings.get(bid,{}).get("room"))
            self.patch(bid,{"status":"checked_out","room":None})
            self.waiting.pop(bid,None)
            self.assign_pending.pop(bid,None)
            if rn: self.dirty_since[rn] = when
            self.say("Checkout: %s, room %s",bid,rn)
        elif typ == "message.received":
            mid = data.get("message_id",data.get("id"))
            if mid is not None and str(mid) not in self.replied:
                self.messages.setdefault(str(mid),{"message_id":mid,"booking_id":bid,"text":str(data.get("text") or ""),"when":when})
                self.say("Message received: %s (booking %s)",mid,bid)
        elif typ == "cleaning.finished":
            rn = room_id(data.get("room"))
            self.cleaning.pop(rn,None)
            self.dirty_since.pop(rn,None)
            self.say("Cleaning finished: room %s",rn)
        elif typ == "repair.finished":
            rn = room_id(data.get("room"))
            if self.active_repair and rn == self.active_repair[0]:
                self.active_repair = None
            self.say("Repair finished: room %s",rn)
        elif typ == "notice":
            self.handle_notice(str(data.get("text") or event.get("text") or ""),when)
        else:
            self.say("Unrecognised event: %s (inspect events if needed)",typ)

    def poll_events(self):
        # Always follow server cursor, including pagination. Advance only after processing.
        for _ in range(20):
            response = self.api.get("events",{"after":self.cursor})
            events = records(response,"events")
            for event in events:
                if self.checkpoint:
                    try:
                        with (ROOT/"hotel_events.jsonl").open("a",encoding="utf-8") as audit:
                            audit.write(json.dumps(event,ensure_ascii=False)+"\n")
                    except OSError: pass
                self.handle_event(event)
            next_cursor = response.get("next")
            if next_cursor is None and isinstance(response.get("data"),dict):
                next_cursor = response["data"].get("next")
            if next_cursor is None:
                next_cursor = events[-1].get("seq",events[-1].get("event_id",self.cursor)) if events else self.cursor
            if next_cursor == self.cursor:
                break
            self.cursor = next_cursor
            if len(events)<50:
                break

    def handle_notice(self,text,when):
        deadline = None
        match = re.search(r"(?:deadline(?: is|:)?|before|by|no later than|at)\s+(\d{1,2}:\d{2})",text,re.I)
        if match:
            deadline = hotel_minutes(match[1])
        else:
            match = re.search(r"within\s+(\d+)\s*(?:hotel\s+)?(minutes?|hours?)",text,re.I)
            if match:
                deadline = when + int(match[1])*(60 if match[2].lower().startswith("hour") else 1)
        self.notices.append({"text":text,"when":when,"ack":False,"deadline":deadline})
        print("\a",end="",flush=True)
        LOG.warning("\n%s\nURGENT NOTICE AT %s — READ NOW\n%s\nUse 'help' and 'notices'. Do not assume this is resolved.\n%s",
                    "="*65,self.api.hotel_time,text,"="*65)
        # Only explicit, unambiguous closure language enables automatic blocking.
        # Complex policy changes/deadlines always require operator interpretation.
        low = text.lower()
        # Notices that require rooms to be empty/clean are time-bounded reservations,
        # not hazardous closures: they must remain eligible for cleaning.
        if re.search(r"\b(?:empty|vacant|unoccupied)\b",low) and re.search(r"\bclean\b",low) and re.search(r"\b(?:must|need|ensure|required|keep|inspector|inspection)\b",low):
            targets={int(n) for n in re.findall(r"\b[1-4]0[1-5]\b",low)}
            duration=None
            dur=re.search(r"(?:for|stay that way for|remain that way for)\s+(one|an|a|two|three|four|\d+)\s*(hotel\s+)?(hours?|minutes?)",low)
            if dur:
                number={"one":1,"an":1,"a":1,"two":2,"three":3,"four":4}.get(dur[1])
                if number is None: number=int(dur[1])
                duration=number*(60 if dur[3].startswith("hour") else 1)
            if targets:
                for rn in targets:
                    self.inspection_rooms[rn]={"deadline":deadline,"release":deadline+duration if deadline is not None and duration is not None else None}
                self.relocations.update(targets)
                self.say("INSPECTION PLAN: reserve %s, relocate occupants, clean urgently; deadline=%s, hold=%s hotel minutes",sorted(targets),deadline,duration)
        # Separate statements so "move room 301's guest to room 205" does
        # not accidentally block destination room 205.
        closure = r"out of (?:service|order)|uninhabitable|unusable|must (?:be )?(?:closed|vacated|evacuated)|do not (?:use|assign)|no longer available"
        rooms, floors = set(), set()
        words = {"first":1,"second":2,"third":3,"fourth":4}
        for clause in re.split(r"[.!;\n]+|\bthen\b",low):
            if not re.search(closure,clause) or re.search(r"\b(?:except|unless|reopen|re-open|reopened|back in service|until repaired|if)\b",clause):
                continue
            # If closure clause also includes a move destination, only
            # interpret the part containing the actual closure.
            clause = re.split(r"\b(?:move|relocate|transfer)\b",clause,maxsplit=1)[0]
            rooms.update(int(x) for x in re.findall(r"\b[1-4]0[1-5]\b",clause))
            floors.update(int(x) for x in re.findall(r"\bfloor\s+([1-4])\b",clause))
            floors.update(n for w,n in words.items() if re.search(r"\b"+w+r" floor\b",clause))
        if rooms or floors:
            self.blocked_rooms.update(rooms)
            self.blocked_floors.update(floors)
            self.say("Notice rule: blocked rooms=%s floors=%s; verify this interpretation",sorted(rooms),sorted(floors))
            # If a notice identifies a specific destination, the operator
            # must execute that instruction rather than guessing a room.
            explicit_destination = re.search(r"\b(?:to|into)\s+(?:room\s+)?[1-4]0[1-5]\b",low)
            if re.search(r"\b(?:move|relocate|evacuate|vacate)\b",low) and not explicit_destination:
                self.relocations.update(rooms)
                self.relocations.update(r for r in range(101,406) if room_id(r) and r//100 in floors)
        for match in re.finditer(r"\b(?:repair|fix)\s+(?:room\s+)?([1-4]0[1-5])\b",low):
            rn=int(match[1])
            self.repairs[rn] = min(self.repairs.get(rn,when+120),deadline or when+120)
        # Print original text and deadline; no undocumented 'notice' endpoint.

    def inspection_update(self):
        for rn,task in list(self.inspection_rooms.items()):
            release=task.get("release")
            if release is not None and self.minute>=release:
                self.inspection_rooms.pop(rn,None)
                if rn not in self.blocked_rooms and rn//100 not in self.blocked_floors:
                    self.relocations.discard(rn)
                self.say("Inspection hold ended for room %s",rn)

    def excluded(self):
        return self.blocked_rooms | set(self.inspection_rooms) | set(self.cleaning) | {v[0] for v in self.assign_pending.values()}

    def eligible(self,path,key):
        return time.monotonic() >= self.cooldown.get((path,str(key)),0)

    def perform(self,path,body,key):
        if not self.eligible(path,key):
            return "cooldown"
        try:
            self.api.post(path,body)
            self.say("OK %s %s",path, {k:v for k,v in body.items() if k != "text"})
            return "ok"
        except APIError as exc:
            self.cooldown[(path,str(key))] = time.monotonic()+1.5
            self.say("FAILED %s %s: %s%s",path,key,exc," — uncertain result, reconciling" if exc.ambiguous else "")
            return "uncertain" if exc.ambiguous else "rejected"

    def assign(self,bid,rn,move=False,assumed=None):
        b = self.bookings.get(bid)
        r = self.rooms.get(rn)
        if not b or not r or norm(b.get("status")) in TERMINAL:
            self.say("Cannot assign %s to %s: missing/terminal booking or unknown room",bid,rn)
            return False
        if not suitable(assumed or b,r,self.blocked_rooms|set(self.inspection_rooms),self.blocked_floors) or rn in self.cleaning or rn in {v[0] for v in self.assign_pending.values()}:
            self.say("Cannot assign %s to %s: room unavailable or unsuitable",bid,rn)
            return False
        actual = self.actual_room(bid)
        if actual and not move:
            self.patch(bid,{"room":actual,"status":"checked_in"})
            self.waiting.pop(bid,None)
            return False
        result = self.perform("assign",{"booking_id":b.get("booking_id",bid),"room":rn},bid)
        if result in ("ok","uncertain"):
            # Reserve destination optimistically; verify uncertain responses.
            self.rooms[rn]["occupied_by"] = bid
            self.assign_pending[bid] = (rn,self.minute)
            if result == "ok":
                self.patch(bid,{"room":rn,"status":"checked_in"})
                self.waiting.pop(bid,None)
                if actual and move:
                    self.dirty_since.setdefault(actual,self.minute)
            return True
        return False

    def upcoming_access(self):
        result=[]
        for bid,b in self.bookings.items():
            if norm(b.get("status")) in TERMINAL|STAYING|ARRIVED or bid in self.waiting or self.actual_room(bid): continue
            if prefs(b)["floor"]!=1 or norm(b.get("room_type")) not in RANK or not b.get("arrival_time"): continue
            eta=hotel_minutes(b["arrival_time"])
            if self.minute-5<=eta<=self.minute+180:
                result.append((eta,bid,b))
        return sorted(result,key=lambda item:(-RANK[norm(item[2]["room_type"])],item[0]))

    def reserve_access(self):
        """Reserve future access capacity from otherwise free rooms; do not reserve arbitrary floors."""
        held=set()
        for eta,bid,b in self.upcoming_access():
            candidates=[rn for rn,r in self.rooms.items() if rn//100==1 and rn not in self.excluded()|held and rn//100 not in self.blocked_floors and not r.get("occupied_by") and RANK.get(norm(r.get("type")),0)>=RANK[norm(b["room_type"])]]
            if candidates:
                held.add(min(candidates,key=lambda n:(RANK[norm(self.rooms[n]["type"])],n)))
        return held

    def allocate(self):
        # Arrival deadlines are primary, then accessibility and constrained bookings.
        candidates = sorted(self.waiting, key=lambda bid:(
            self.waiting[bid]//5, not bool(prefs(self.bookings.get(bid,{}))["floor"]), self.waiting[bid]))
        for bid in candidates:
            if bid in self.assign_pending:
                continue
            b = self.bookings.get(bid,{})
            if norm(b.get("status")) in TERMINAL:
                self.waiting.pop(bid,None)
                continue
            actual = self.actual_room(bid)
            if actual:
                self.patch(bid,{"room":actual,"status":"checked_in"})
                self.waiting.pop(bid,None)
                continue
            if self.minute-self.waiting[bid]>=30:
                self.patch(bid,{"status":"left"})
                self.say("WARNING: arrival window expired for %s; waiting for API status",bid)
                self.waiting.pop(bid,None)
                continue
            blocked = self.excluded()
            held=self.reserve_access()
            # A current known step-free guest takes precedence over future
            # reservations; other bookings should preserve accessible capacity.
            if prefs(b)["floor"]!=1:
                blocked |= held
            conservative={**b,"step_free":True} if b.get("step_free") is None else b
            r = choose_room(conservative,self.rooms,self.bookings,blocked,self.blocked_floors)
            if r:
                self.assign(bid,r["room"],assumed=conservative)
            elif norm(b.get("room_type")) not in ("single","double","family"):
                age=self.minute-self.waiting[bid]
                # Keep polling the report. Prefer a family room on floor 1
                # (satisfies all possible size/accessibility requirements).
                # At 15 minutes, consider only a family room (largest size).
                # Never guess a smaller room.
                if bid not in self.fallback_warned:
                    self.fallback_warned.add(bid)
                    self.say("Booking %s missing room_type; refreshing report; fallback if deadline approaches",bid)
                if age < 15:
                    continue
                candidate_rooms=[x for x in self.rooms.values() if available(x) and x["room"] not in blocked and x["room"]//100 not in self.blocked_floors and prefs(b)["min_floor"]<=x["room"]//100<=prefs(b)["max_floor"] and (b.get("step_free") is not None or x["room"]//100==1)]
                candidate_rooms=[x for x in candidate_rooms if norm(x.get("type"))=="family"]
                if candidate_rooms:
                    # Size is the primary unknown; reserve a floor-one family
                    # room if possible. Prefer accessibility when sizes tie.
                    sizes={"single":1,"double":2,"family":3}
                    r=max(candidate_rooms,key=lambda x:(sizes.get(norm(x.get("type")),0),x["room"]//100==1,-x["room"]))
                    assumed={**b,"room_type":"family","step_free":truth(b.get("step_free")) or b.get("step_free") is None}
                    self.say("FALLBACK %s: assigning room %s; missing booking details, actual suitability not guaranteed",bid,r["room"])
                    self.assign(bid,r["room"],assumed=assumed)

    def relocate(self):
        for rn in list(self.relocations):
            r = self.rooms.get(rn,{})
            if not r.get("occupied_by"):
                # Keep closure but no active guest to move.
                continue
            bid = next((b for b in self.bookings if self.occupancy_matches(r,self.bookings[b])),None)
            if not bid:
                occupant=r.get("occupied_by")
                if isinstance(occupant,dict): occupant=occupant.get("booking_id")
                if isinstance(occupant,str) and re.fullmatch(r"B\d+",occupant,re.I):
                    bid=occupant
                    self.bookings.setdefault(bid,{"booking_id":bid,"status":"checked_in","room":rn})
            if not bid or bid in self.assign_pending:
                continue
            b = self.bookings[bid]
            assumed=b
            if norm(b.get("room_type")) not in ("single","double","family"):
                assumed={**b,"room_type":r.get("type"),"step_free":truth(b.get("step_free")) or rn//100==1}
            room = choose_room(assumed,self.rooms,self.bookings,self.excluded()|{rn},self.blocked_floors)
            if room and self.assign(bid,room["room"],move=True,assumed=assumed):
                self.say("Notice relocation attempted: booking %s from %s to %s",bid,rn,room["room"])

    def clean_room(self,rn):
        r = self.rooms.get(rn,{})
        if not r or r.get("occupied_by") or truth(r.get("cleaner_inside")) or truth(r.get("clean")) or rn in self.cleaning:
            return False
        busy = set(self.cleaning) | {n for n,x in self.rooms.items() if truth(x.get("cleaner_inside"))}
        if len(busy)>=2:
            return False
        result = self.perform("clean",{"room":rn},rn)
        if result in ("ok","uncertain"):
            self.cleaning[rn] = self.minute
            r["cleaner_inside"] = True
            return True
        return False

    def schedule_cleaning(self):
        # Earliest dirty room first; all free dirty rooms qualify, not only checkouts.
        for rn in sorted(self.dirty_since,key=lambda n:(n not in self.inspection_rooms,self.inspection_rooms.get(n,{}).get("deadline") or 9999,self.dirty_since[n],n)):
            if rn not in self.inspection_rooms and (rn in self.blocked_rooms or rn//100 in self.blocked_floors):
                continue
            if self.minute-self.dirty_since[rn]>=240:
                self.say("WARNING: room %s overdue for cleaning",rn)
            self.clean_room(rn)

    def queue_repair(self,rn,deadline):
        if rn and not (self.active_repair and self.active_repair[0]==rn):
            self.repairs[rn] = min(deadline,self.repairs.get(rn,deadline))

    def repair_room(self,rn):
        if self.active_repair or rn not in self.rooms:
            return False
        result = self.perform("repair",{"room":rn},rn)
        if result in ("ok","uncertain"):
            self.active_repair = (rn,self.minute)
            self.repairs.pop(rn,None)
            return True
        return False

    def schedule_repairs(self):
        # Completion events are authoritative; time fallback prevents deadlock if missed.
        if self.active_repair and self.minute-self.active_repair[1]>=50:
            self.say("Repair completion event not seen for room %s; releasing slot after 50 hotel minutes",self.active_repair[0])
            self.active_repair = None
        if self.active_repair:
            return
        for rn in sorted(self.repairs,key=lambda n:(self.repairs[n],n)):
            if self.repair_room(rn):
                break

    def process_messages(self):
        pending = []
        for mid,m in self.messages.items():
            topics,escalate,repair = classify(m["text"])
            due = m["when"]+(30 if "safety" in topics else 120)
            if repair:
                rn = self.actual_room(m["booking_id"])
                if rn is None:
                    b = self.bookings.get(m["booking_id"],{})
                    candidate = room_id(b.get("room"))
                    if candidate and self.occupancy_matches(self.rooms.get(candidate,{}),b):
                        rn = candidate
                if rn and not m.get("repair_queued"):
                    self.queue_repair(rn,due)
                    m["repair_queued"] = True
                elif not rn and not m.get("repair_queued") and not m.get("repair_alerted"):
                    self.say("Repair message %s: room not yet confirmed; monitor booking %s",mid,m["booking_id"])
                    m["repair_alerted"] = True
            if mid not in self.replied and mid not in self.uncertain_replies:
                pending.append((due,mid,m,topics,escalate))
        # Safety (30 hotel minutes) and oldest deadlines first.
        for due,mid,m,topics,escalate in sorted(pending,key=lambda x:(x[0],x[1])):
            if self.minute>due:
                self.say("WARNING: message %s response deadline passed",mid)
            result = self.perform("reply",{"message_id":m["message_id"],"text":reply_text(m["text"],topics,bool(m.get("repair_queued"))),
                                           "topics":topics,"escalate":escalate},mid)
            if result=="ok":
                self.replied.add(mid)
            elif result=="uncertain":
                self.uncertain_replies.add(mid)
                self.say("MANUAL REVIEW: reply %s may have succeeded; not automatically replaying",mid)

    def summary(self):
        occupancy=sum(bool(r.get("occupied_by")) for r in self.rooms.values())
        clean=sum(available(r) for r in self.rooms.values())
        self.say("STATUS | occupied=%d free clean=%d waiting=%d dirty=%d repairs=%d active=%s replies=%d notices=%d",
                 occupancy,clean,len(self.waiting),len(self.dirty_since),len(self.repairs),self.active_repair,len(self.replied),sum(not n["ack"] for n in self.notices))

        for rn,task in self.inspection_rooms.items():
            r=self.rooms.get(rn,{})
            self.say("INSPECTION room %s: empty=%s clean=%s; deadline=%s; release=%s",rn,not bool(r.get("occupied_by")),truth(r.get("clean")),task.get("deadline"),task.get("release"))
        for i,n in enumerate(self.notices,1):
            if not n["ack"]:
                deadline=n.get("deadline")
                self.say("OPEN NOTICE %s | %s",i,
                         ("deadline in "+str(deadline-self.minute)+" hotel minutes") if deadline is not None else "read original notice")
    
    def handle_command(self,line):
        args=shlex.split(line)
        if not args: return
        cmd=args[0].lower()
        if cmd=="help":
            print(HELP,flush=True)
        elif cmd=="status": self.summary()
        elif cmd=="rooms":
            for rn,r in sorted(self.rooms.items()):
                print(rn,r.get("type"),"occupied="+str(r.get("occupied_by") or "-"),"clean="+str(r.get("clean")),"cleaner="+str(r.get("cleaner_inside")),"BLOCKED" if rn in self.blocked_rooms or rn in self.inspection_rooms or rn//100 in self.blocked_floors else "")
        elif cmd=="bookings":
            for bid,b in self.bookings.items():
                print(bid,b.get("guest"),b.get("room_type"),b.get("status"),"room="+str(self.actual_room(bid) or b.get("room")),"comment="+str(b.get("comment") or ""))
        elif cmd=="details":
            # Operator must use only verified booking data visible on the platform.
            bid=args[1]; typ=norm(args[2]); access=norm(args[3])
            if typ not in RANK or access not in ("true","false"): raise ValueError("details BOOKING_ID single|double|family true|false [verified comment]")
            self.patch(bid,{"room_type":typ,"step_free":access=="true","comment":args[4] if len(args)>4 else ""})
            self.say("Verified booking details recorded for %s",bid)
        elif cmd=="notices":
            for i,n in enumerate(self.notices,1): print(i,"ACK" if n["ack"] else "OPEN",n["text"])
        elif cmd=="messages":
            for mid,m in self.messages.items(): print(mid,m["booking_id"],"REPLIED" if mid in self.replied else "UNCERTAIN" if mid in self.uncertain_replies else "PENDING",m["text"])
        elif cmd=="ack":
            self.notices[int(args[1])-1]["ack"]=True
            self.say("Notice acknowledged locally; this is not an API action or proof of resolution")
        elif cmd in ("block","unblock"):
            if args[1].lower()=="floor":
                target=int(args[2])
                if target not in range(1,5): raise ValueError("Floor must be 1–4")
                group=self.blocked_floors
            else:
                target=room_id(args[1])
                if target is None: raise ValueError("Invalid room")
                group=self.blocked_rooms
            group.add(target) if cmd=="block" else group.discard(target)
            if cmd=="unblock":
                if args[1].lower()=="floor":
                    self.relocations.difference_update({r for r in self.relocations if r//100==target})
                else:
                    self.relocations.discard(target)
            self.say("%s %s",cmd,target)
        elif cmd in ("assign","move"):
            rn=room_id(args[2])
            if rn is None: raise ValueError("Invalid room")
            self.assign(args[1],rn,move=cmd=="move")
        elif cmd=="relocate":
            if args[1].lower()=="floor":
                floor=int(args[2])
                if floor not in range(1,5): raise ValueError("Invalid floor")
                self.blocked_floors.add(floor)
                self.relocations.update(r for r in self.rooms if r//100==floor)
            else:
                rn=room_id(args[1])
                if rn is None: raise ValueError("Invalid room")
                self.blocked_rooms.add(rn)
                self.relocations.add(rn)
            self.relocate()
        elif cmd=="clean":
            if not self.clean_room(room_id(args[1])): self.say("Clean not started: unsafe, already clean/busy or no capacity")
        elif cmd=="repair":
            rn=room_id(args[1])
            if rn is None: raise ValueError("Invalid room")
            self.queue_repair(rn,self.minute+120)
            self.schedule_repairs()
        elif cmd=="retryreply":
            # Operator should verify unsuccessful uncertain reply before using.
            mid=args[1]
            self.uncertain_replies.discard(mid)
            self.say("Reply %s released for retry by operator",mid)
        elif cmd=="reply":
            # reply <message_id> "<text>" topic1,topic2
            mid=args[1]
            if mid in self.replied or mid in self.uncertain_replies: raise ValueError("Message already replied or uncertain")
            m=self.messages[mid]
            topics,escalate,_=classify(m["text"])
            if len(args)>3:
                allowed={"room_problem","noise","late_arrival","early_checkin","refund","lost_property","safety","question"}
                extra=set(args[3].split(","))
                if not extra<=allowed: raise ValueError("Unsupported topic")
                topics=sorted(set(topics)|extra)
            escalate=bool({"safety","refund"}&set(topics))
            if re.search(r"\b(?:will|guarantee|promise|approved)\s+(?:a\s+|you\s+)?refund\b|\brefund (?:is|has been) approved",args[2],re.I):
                raise ValueError("Never promise or approve a refund")
            result=self.perform("reply",{"message_id":m["message_id"],"text":args[2],"topics":topics,"escalate":escalate},mid)
            if result=="ok": self.replied.add(mid)
            if result=="uncertain": self.uncertain_replies.add(mid)
        elif cmd=="pause":
            self.paused=True
            self.say("Automation paused. Events still monitored. Type resume soon.")
        elif cmd=="resume":
            self.paused=False
            self.say("Automation resumed")
        elif cmd in ("quit","exit"):
            self.stop=True
        else:
            print("Unknown command. Type help.",flush=True)

    def drain_commands(self):
        while True:
            try: line=self.commands.get_nowait()
            except queue.Empty: break
            try: self.handle_command(line)
            except (ValueError,IndexError,KeyError,APIError) as exc: self.say("Command failed: %s",exc)

    def save_state(self):
        if not self.checkpoint: return
        data={"cursor":self.cursor,"seen_event_ids":sorted(self.seen_event_ids),"bookings":self.bookings,"overlays":self.overlays,
              "waiting":self.waiting,"dirty_since":self.dirty_since,"cleaning":self.cleaning,
              "repairs":self.repairs,"active_repair":self.active_repair,"messages":self.messages,
              "replied":sorted(self.replied),"uncertain_replies":sorted(self.uncertain_replies),
              "assign_pending":self.assign_pending,"blocked_rooms":sorted(self.blocked_rooms),
              "blocked_floors":sorted(self.blocked_floors),"notices":self.notices,"relocations":sorted(self.relocations),"inspection_rooms":self.inspection_rooms}
        temp=self.checkpoint.with_suffix(".tmp")
        temp.write_text(json.dumps(data,indent=2),encoding="utf-8")
        temp.replace(self.checkpoint)

    def restore(self):
        data=json.loads(self.checkpoint.read_text(encoding="utf-8"))
        for key in ("cursor","bookings","overlays","waiting","active_repair","messages","assign_pending","notices"):
            setattr(self,key,data[key])
        self.inspection_rooms={int(k):v for k,v in data.get("inspection_rooms",{}).items()}
        self.seen_event_ids=set(data.get("seen_event_ids",[]))
        for key in ("dirty_since","cleaning","repairs"):
            setattr(self,key,{int(k):v for k,v in data[key].items()})
        for key in ("replied","uncertain_replies","blocked_rooms","blocked_floors","relocations"):
            setattr(self,key,set(data[key]))

    def tick(self):
        now=time.monotonic()
        if now-self.last_status>=6:
            try:
                status=self.api.get("status")
            except APIError as exc:
                if self.last_status>0 and "HTTP 409" in str(exc):
                    self.say("Simulation is not active (HTTP 409); check the simulator")
                    self.stop=True
                    return
                raise
            self.last_status=now
            if finished(status):
                self.say("SIMULATION FINISHED — review the simulation results")
                self.stop=True
                return
        unknown_waiting=any(norm(self.bookings.get(b,{}).get("room_type")) not in ("single","double","family") for b in self.waiting)
        if now-self.last_report>=(2 if unknown_waiting else 8):
            self.refresh_bookings()
            self.last_report=now
        self.poll_events()
        if self.last_report<0:
            self.refresh_bookings()
            self.last_report=time.monotonic()
        self.refresh_rooms()
        self.drain_commands()
        if not self.paused and not self.stop:
            self.inspection_update()
            self.relocate()
            self.schedule_cleaning()
            self.process_messages()
            self.allocate()
            self.schedule_repairs()
        self.save_state()
        if now-self.last_summary>=10:
            self.summary()
            self.last_summary=now

HELP = """
OPERATOR COMMANDS (type while the program continues running)
  status / rooms / bookings / messages / notices
  details BOOKING_ID double true "verified comment"  (only verified facts)
  block 304          | unblock 304
  block floor 3      | unblock floor 3
  relocate 304       | blocks room and moves its guest to a suitable free room
  relocate floor 3   | blocks floor and moves guests if suitable rooms exist
  move BOOKING_ID 205   (only use with a good reason)
  assign BOOKING_ID 205 (for an arriving guest)
  clean 304          | repair 304
  reply MESSAGE_ID "Your reply" room_problem,question
  retryreply MESSAGE_ID (ONLY after verifying uncertain reply did not go through)
  ack 1              | marks notice 1 reviewed LOCALLY, does not change server state
  pause / resume     | pause automation but continue reading events
  help / quit
"""

def read_console(commands):
    try:
        for line in sys.stdin:
            commands.put(line)
    except (OSError,KeyboardInterrupt):
        pass

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--resume",action="store_true",help="Resume the SAME ongoing day using local checkpoint")
    parser.add_argument("--check",action="store_true",help="Read status only; performs no writes (requires key)")
    args=parser.parse_args()
    logging.basicConfig(level=logging.INFO,format="%(message)s",handlers=[logging.StreamHandler(sys.stdout),logging.FileHandler(ROOT/"hotel.log",encoding="utf-8")])
    if hasattr(sys.stdout,"reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8",errors="replace")
    key=config_key()
    if not key:
        print("No key supplied. Exiting.")
        return 1
    api=HotelAPI(key)
    if args.check:
        try:
            print(api.get("status"))
            return 0
        except APIError as exc:
            print("Could not read status:",exc)
            return 1
    bot=HotelBot(api,ROOT/".hotel_state.json")
    if args.resume:
        try: bot.restore()
        except (OSError,ValueError,KeyError) as exc:
            print("Could not restore:",exc); return 1
        bot.say("Resuming SAME day from cursor %s",bot.cursor)
    print("Hotel automation running. Keep this terminal open. Type help for commands.",flush=True)
    print(HELP,flush=True)
    threading.Thread(target=read_console,args=(bot.commands,),daemon=True).start()
    try:
        while not bot.stop:
            try:
                bot.tick()
            except APIError as exc:
                bot.say("API unavailable or unexpected payload: %s. Continuing.",exc)
                bot.drain_commands()
                time.sleep(0.6)
            except OSError as exc:
                bot.say("Local file error: %s. Continuing.",exc)
            time.sleep(0.2)
    except KeyboardInterrupt:
        bot.say("Stopped by operator; use --resume only for the SAME day.")
    finally:
        try: bot.save_state()
        except OSError: pass
    return 0

if __name__=="__main__":
    sys.exit(main())
