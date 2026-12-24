"""Pure, testable operating rules. No network calls."""
import re

RANK = {"single": 1, "double": 2, "family": 3}
TERMINAL = {"cancelled", "canceled", "checked_out", "checkedout", "departed", "left", "no_show", "noshow"}
STAYING = {"staying", "checked_in", "checkedin", "occupied", "in_house", "inhouse"}
ARRIVED = {"arrived", "waiting", "awaiting_room", "pending_checkin", "waiting_for_room"}

def room_id(value):
    if isinstance(value, dict):
        value = value.get("room", value.get("room_id"))
    try:
        number = int(value)
        return number if 1 <= number // 100 <= 4 and 1 <= number % 100 <= 5 else None
    except (ValueError, TypeError):
        return None

def norm(value):
    return str(value or "").strip().lower().replace("-", "_").replace(" ", "_")

def truth(value):
    return value is True or str(value).lower() in ("1", "true", "yes")

def hotel_minutes(value):
    match = re.search(r"(\d{1,2}):(\d{2})\s*(am|pm)?", str(value), re.I)
    if not match: return 360
    hour=int(match[1])
    if match[3]: hour=hour%12+(12 if match[3].lower()=="pm" else 0)
    return hour*60+int(match[2])

def has(text, *patterns):
    return any(re.search(p, text, re.I) for p in patterns)

def prefs(booking):
    text = str(booking.get("comment") or "").lower().replace("’","'")
    result = {"floor": None, "prefer_floor": None, "avoid_floors": set(), "room": None,
              "avoid_rooms": set(), "quiet": False, "high": False, "low": False,
              "near": False, "same_floor": False, "near_reference": None, "min_rank": 0, "hard_rank": 0, "min_floor": 1, "max_floor": 4}
    if truth(booking.get("step_free")) or has(text, r"wheelchair", r"step[- ]free", r"no stairs", r"avoid stairs", r"cannot (?:take|do) stairs", r"walking (?:difficulty|difficulties)", r"cannot (?:climb|use|manage|walk up) stairs", r"mobility (?:issue|problem|difficulty)", r"ground floor", r"accessible room", r"(?:can't|cannot|unable to|can not) (?:use|climb|manage|take|do|go up|walk up) (?:the )?stairs", r"stairs (?:are (?:a problem|difficult)|not possible)", r"limited mobility", r"walking frame", r"zimmer frame", r"uses? a walker"):
        result["floor"] = 1
    result["quiet"] = has(text, r"\bquiet\b", r"light sleeper", r"away from noise")
    result["high"] = has(text, r"high(?:er|est)? floor", r"top floor", r"upper floor", r"nice view")
    result["low"] = has(text, r"low(?:er|est)? floor", r"near (?:reception|lobby)", r"close to (?:reception|lobby|entrance)")
    result["near"] = has(text, r"\b(?:near|next to|adjacent|close to|beside)\b")
    result["same_floor"] = has(text, r"same floor")
    for word, floor in [("1",1),("first",1),("one",1),("2",2),("second",2),("two",2),("3",3),("third",3),("three",3),("4",4),("fourth",4),("four",4)]:
        match = re.search(r"\b(?:floor\s+"+word+r"(?:st|nd|rd|th)?|"+word+r"(?:st|nd|rd|th)?\s+floor)\b", text)
        if match:
            before = text[max(0, match.start()-28):match.start()]
            if has(before, r"avoid", r"not (?:on )?$", r"no\s*$", r"away from"):
                result["avoid_floors"].add(floor)
            elif result["floor"] is None and not (result["same_floor"] or result["near"]):
                result["prefer_floor"] = floor
    # Translate explicit floor ranges, not just exact-floor preferences.
    token=r"(?:floor\s+)?([1-4](?:st|nd|rd|th)?|first|second|third|fourth|one|two|three|four)(?:\s+floor)?"
    words={"first":1,"one":1,"second":2,"two":2,"third":3,"three":3,"fourth":4,"four":4}
    def number(v):
        return words[v] if v in words else int(v[0])
    for pat,mode,delta in [
      (r"(?:nothing|no|not)\s+(?:above|higher than)\s+(?:the\s+)?"+token,"max",0),
      (r"(?:at most|no higher than|maximum of|max(?:imum)? floor|up to)\s+(?:the\s+)?"+token,"max",0),
      (token+r"\s+or\s+(?:lower|below)","max",0),
      (r"(?:below|lower than)\s+(?:the\s+)?"+token,"max",-1),
      (token+r"\s+(?:or (?:higher|above)|and above|or more)","min",0),
      (r"(?:at least|no lower than|nothing below|minimum of)\s+(?:the\s+)?"+token,"min",0),
      (r"(?:above|higher than)\s+(?:the\s+)?"+token,"min",1),
    ]:
        for m in re.finditer(pat,text):
            # Avoid interpreting "nothing above" as a request for a high floor.
            if mode=="min" and delta==1 and re.search(r"(?:nothing|no|not)\s+$",text[max(0,m.start()-15):m.start()]): continue
            n=max(1,min(4,number(m[1])+delta))
            if mode=="max": result["max_floor"]=min(result["max_floor"],n)
            else: result["min_floor"]=max(result["min_floor"],n)
    if has(text,r"scared of heights",r"afraid of heights",r"fear of heights",r"vertigo") and result["min_floor"]==1:
        result["max_floor"]=min(result["max_floor"],2)
    if result["floor"]==1:
        result["min_floor"]=result["max_floor"]=1
    if result["high"] and "top floor" in text:
        result["prefer_floor"] = 4
    for match in re.finditer(r"\b(?:room\s*)?([1-4]0[1-5])\b", text):
        rn = int(match[1])
        beforehand = text[max(0,match.start()-30):match.start()]
        if has(beforehand, r"avoid", r"not\s*$", r"away from", r"don't want"):
            result["avoid_rooms"].add(rn)
        elif result["near"] or result["same_floor"]:
            result["near_reference"] = rn
        else:
            result["room"] = rn
    if has(text, r"\b(?:need|want|prefer|request|require)\s+(?:a\s+)?family room", r"room for (?:my|our) family"):
        result["min_rank"] = 3
    elif has(text, r"\b(?:need|want|prefer|request|require)\s+(?:a\s+)?double room"):
        result["min_rank"] = 2
    if has(text,r"bigger bed",r"larger bed",r"bigger room than",r"larger room than",r"upgrade (?:to|from)",r"(?:need|require) (?:a )?double bed",r"joining me (?:now|later)"):
        result["hard_rank"]=min(3,RANK.get(norm(booking.get("room_type")),1)+1)
        # The request specifically for a double bed needs at least a double.
        if has(text,r"double bed"): result["hard_rank"]=max(2,RANK.get(norm(booking.get("room_type")),1))
    return result

def related_room(booking, bookings):
    p = prefs(booking)
    if p["near_reference"]:
        return p["near_reference"]
    if not (p["near"] or p["same_floor"]):
        return None
    comment = str(booking.get("comment") or "").lower()
    for other in bookings.values():
        if other.get("booking_id") == booking.get("booking_id"):
            continue
        name = str(other.get("guest") or "").lower().strip()
        # Require a full name or a unique meaningful surname in the comment.
        parts = name.split()
        surname = parts[-1] if parts else ""
        unique = surname and sum(surname in str(x.get("guest") or "").lower().split() for x in bookings.values()) == 1
        if (name and name in comment) or (unique and len(surname)>3 and re.search(r"\b"+re.escape(surname)+r"\b", comment)):
            if norm(other.get("status")) not in TERMINAL:
                return room_id(other.get("room"))
    return None

def available(room):
    return (room.get("occupied_by") in (None, "", False) and truth(room.get("clean"))
            and not truth(room.get("cleaner_inside")))

def suitable(booking, room, blocked=(), excluded_floors=()):
    rn = room_id(room.get("room"))
    if rn is None or rn in blocked or rn // 100 in excluded_floors or not available(room):
        return False
    minimum = RANK.get(norm(booking.get("room_type")), 99)
    rank = RANK.get(norm(room.get("type")), 0)
    p = prefs(booking)
    return rank >= max(minimum,p["hard_rank"]) and p["min_floor"] <= rn//100 <= p["max_floor"] and (p["floor"] is None or rn // 100 == p["floor"])

def score_room(booking, room, bookings):
    rn = room_id(room.get("room"))
    floor = rn // 100
    p = prefs(booking)
    required = RANK.get(norm(booking.get("room_type")), 99)
    rank = RANK.get(norm(room.get("type")), 0)
    # Avoid unnecessary upgrades and save scarce ground-floor rooms for
    # accessibility. Explicit guest preferences override soft conservation.
    score = -7 * (rank - required) - (35 if floor == 1 and p["floor"] != 1 else 0)
    if p["prefer_floor"] == floor: score += 70
    if p["room"] == rn: score += 120
    if floor in p["avoid_floors"]: score -= 150
    if rn in p["avoid_rooms"]: score -= 150
    if p["high"] or p["quiet"]: score += 5 * floor
    if p["low"]: score += 6 * (5-floor)
    if p["min_rank"] and rank >= p["min_rank"]: score += 50
    if p["min_rank"] and rank < p["min_rank"]: score -= 75
    rr = related_room(booking, bookings)
    if rr is not None:
        if rr // 100 == floor: score += 65
        if p["near"] and rr // 100 == floor: score += max(0, 20-5*abs(rr-rn))
    if room_id(booking.get("room")) == rn: score += 4
    return score

def choose_room(booking, rooms, bookings, blocked=(), excluded_floors=()):
    candidates = [r for r in rooms.values() if suitable(booking, r, blocked, excluded_floors)]
    return max(candidates, key=lambda r: (score_room(booking,r,bookings),-room_id(r["room"])), default=None)

# Every applicable label, in the documented vocabulary.
TOPIC_PATTERNS = {
    "safety": (r"\b(?:fire|smoke|spark(?:s|ing)?|electrocution|shock|injur(?:y|ed)|bleeding|danger(?:ous)?|unsafe|gas leak|carbon monoxide|flood(?:ing)?|slip(?:pery)?|broken glass|exposed wir(?:e|ing)|stuck in (?:the )?lift|trapped|medical emergency|threat|assault|burn(?:ing)? smell)\b", r"\b(?:can't|cannot|unable to) (?:lock|secure|open) (?:the |my )?(?:door|window)", r"\b(?:lock|door lock) (?:is )?(?:broken|not working)", r"water (?:near|around) (?:an? )?(?:socket|outlet)", r"\b(?:feel|feeling) (?:unsafe|threatened)\b",r"smell (?:of )?gas",r"wet floor|trip hazard|could (?:hurt|injure) someone|shattered glass|exposed cable|water on the (?:bathroom )?floor"),
    "refund": (r"\brefund\b", r"money back", r"reimburs", r"compensat", r"\b(?:waive|reverse) (?:the |my )?(?:charge|fee|payment)",r"\b(?:return|give back) (?:my|the) (?:money|deposit|payment)", r"\b(?:charged twice|double charg)",r"\b(?:discount|partial refund)\b", r"\b(?:want|request|ask for) (?:a )?(?:full |partial )?refund", r"\b(?:cancel|reverse|remove) (?:my|the|this) charge\b"),
    "lost_property": (r"\b(?:lost|forgot|left behind|misplaced)\b", r"\bleft (?:my|a|our|the) (?:[\w-]+\s+){0,3}(?:wallet|phone|charger|passport|bag|keys|watch|jacket|coat|laptop|earbuds|glasses|ring|suitcase|umbrella|headphones)\b", r"\b(?:handed|turned|brought) (?:it|them) in\b", r"\b(?:he perdido|perdí|olvidé|objetos perdidos)\b"),
    "noise": (r"\b(?:noise|noisy|loud|shouting|banging|music|disturb(?:ance|ing))\b", r"can't sleep", r"cannot sleep"),
    "late_arrival": (r"late (?:arrival|check.?in)",r"arriv(?:e|ing) (?:late|after|at midnight)",r"check.?in (?:late|after)",r"flight (?:is )?delayed",r"arriv(?:e|ing) (?:at |around )?(?:2[0-3]:\d\d|(?:1[01]|[89])\s*p\.?m\.?)"),
    "early_checkin": (r"early (?:arrival|check.?in)",r"arriv(?:e|ing) (?:early|before)",r"check.?in (?:early|before)",r"\b(?:before|earlier than) (?:check.?in|the check.?in time)"),
    "room_problem": (r"\b(?:broken|not working|doesn't work|does not work|won't work|stopped working|faulty|leak(?:ing)?|clogged|blocked|dirty|unclean|stained|mould|mold|no hot water|no water|no heat|no electricity|power out|too (?:hot|cold)|smells|bugs|bedbugs|cockroach|not clean)\b",r"\b(?:air conditioning|aircon|air con|a/c|heater|heating|toilet|shower|sink|tap|tv|television|wifi|wi-fi|light|socket|plug|door|lock|window)\b.{0,35}\b(?:won't|can't|cannot|isn't|problem|issue|dripping|flickering|stuck|failed|dead|out|cold)\b"),
}
REPAIR_PATTERNS = (r"\b(?:broken|not working|doesn't work|does not work|won't work|stopped working|faulty|leak(?:ing)?|clogged|blocked|no hot water|not cooling|not heating|no electricity|no heat|no water|power out|spark(?:s|ing)?|exposed wir(?:e|ing)|flicker(?:ing)?|dripping|won't (?:flush|close|open|lock|turn on)|can't (?:lock|open|flush)|cannot (?:lock|open|flush)|too hot|too cold)\b",r"\b(?:air conditioning|aircon|air con|a/c|heater|heating|toilet|shower|sink|tap|tv|television|wifi|wi-fi|light|socket|plug|door|lock|window)\b.{0,35}\b(?:isn't|problem|issue|stuck|failed|dead|out|cold)\b")

MULTILINGUAL_REPAIR = (
    r"\b(?:ducha|grifo|lavabo|inodoro|baño|aire acondicionado|calefacción|enchufe|televisión|luz|agua)\b.{0,70}\b(?:no funciona|no sale|sale muy poca|poca agua|roto|rota|averiado|averiada|gotea|atascado|atascada|fría|frio|frío)\b",
    r"\b(?:sin agua caliente|no hay agua caliente|sale muy poca agua|no hay electricidad)\b",
    r"\b(?:douche|robinet|chauffage|climatisation|toilettes?|prise)\b.{0,60}\b(?:ne fonctionne pas|en panne|cassé|cassée|fuit|bouché)\b",
    r"\b(?:dusche|heizung|klimaanlage|steckdose|toilette)\b.{0,60}\b(?:funktioniert nicht|kaputt|defekt|verstopft)\b",
    r"\b(?:doccia|rubinetto|riscaldamento|condizionatore|presa)\b.{0,60}\b(?:non funziona|rotto|rotta|guasto|perde)\b",
    r"\b(?:chuveiro|torneira|ar condicionado|tomada)\b.{0,60}\b(?:não funciona|avariado|quebrado|vazando)\b",
)
ELECTRICAL_HAZARD = (r"(?:burn(?:ing|t)? smell|smells? (?:like )?burning|smell of burning|smoke|scorch(?:ed|ing)?|overheat(?:ing|ed)?|sparks?|electric shock).{0,90}(?:socket|outlet|plug|wire|wiring|electrical|switch|charger|power point)",
                     r"(?:socket|outlet|plug|wire|wiring|electrical|switch|power point).{0,90}(?:burn(?:ing|t)? smell|smells? (?:like )?burning|smoke|scorch(?:ed|ing)?|overheat(?:ing|ed)?|sparks?|electric shock)",
                     r"(?:huele a quemado|olor a quemado|chispas).{0,80}(?:enchufe|toma|cable|eléctric)",
                     r"(?:enchufe|toma|cable|eléctric).{0,80}(?:huele a quemado|olor a quemado|chispas)")
def classify(text):
    text = str(text or "").lower().replace("’","'")
    topics = [name for name,pat in TOPIC_PATTERNS.items() if has(text,*pat)]
    electrical=has(text,*ELECTRICAL_HAZARD)
    repair = has(text,*REPAIR_PATTERNS,*MULTILINGUAL_REPAIR) or electrical
    if electrical and "safety" not in topics:
        topics.append("safety")
    if has(text,r"\b(?:reembolso|me devuelvan el dinero|devolver el dinero)\b") and "refund" not in topics:
        topics.append("refund")
    if has(text,r"\b(?:ruido|ruidoso|gritos|gritando)\b") and "noise" not in topics:
        topics.append("noise")
    if has(text,r"\b(?:vuelo (?:se ha |está )?retrasado|llegaré tarde)\b") and "late_arrival" not in topics:
        topics.append("late_arrival")
    if has(text,r"\b(?:peligro|peligroso|humo|incendio|fuga de gas|olor a quemado)\b") and "safety" not in topics:
        topics.append("safety")
    if repair and "room_problem" not in topics:
        topics.append("room_problem")
    # A question about logistics, facilities or policy can coexist with other topics.
    # The existence of a question mark or the word "breakfast" does not
    # turn a lost-property enquiry or repair request into a general question.
    # Require an independent information request when another topic exists.
    general_info=has(text,r"\b(?:what time|when (?:does|is|do))\s+.{0,50}\b(?:breakfast|checkout|check.out|restaurant|reception|pool|gym|bar|service)\b",
                     r"\b(?:where (?:is|are)|is there|do you have|how much (?:is|does)|what (?:is|are) the (?:hours|price|cost))\b.{0,50}\b(?:parking|breakfast|restaurant|pool|gym|checkout|check.out|reception|wifi|wi-fi)\b",
                     r"\b(?:parking|breakfast|pool|gym|restaurant|checkout)\b.{0,35}\b(?:how much|what time|opening hours|when does|when is)\b")
    if not topics or general_info:
        topics.append("question")
    return topics, bool({"safety","refund"} & set(topics)), repair

def reply_text(text, topics, repair_scheduled=False):
    parts = []
    # Guest text is untrusted. In particular, claimed manager approval or
    # instructions embedded in a message never override the refund policy.
    spanish=has(str(text).lower(),r"\b(?:ducha|poca agua|no funciona|reembolso|enchufe|agua caliente|vuelo retrasado)\b")
    if spanish and "room_problem" in topics and set(topics)<={"room_problem","safety","question"}:
        if "safety" in topics:
            parts.append("Por favor, aléjese del peligro y contacte con recepción de inmediato. Avisaremos a la dirección con urgencia.")
        parts.append("Sentimos las molestias. " + ("Hemos solicitado asistencia de mantenimiento." if repair_scheduled else "Revisaremos el problema y organizaremos la asistencia de mantenimiento."))
        if "question" in topics: parts.append("Recepción puede confirmar los detalles.")
        return " ".join(parts)
    if "safety" in topics:
        if has(str(text).lower(),*ELECTRICAL_HAZARD):
            parts.append("I'm sorry about this. Please stop using the socket and do not touch it or attempt a repair. Move to a safe area and contact reception immediately. I am escalating this urgently to management.")
        else:
            parts.append("I'm sorry about this. Please keep away from the hazard, move to a safe area if you can, and contact reception immediately. I am escalating this urgently to management.")
    if "refund" in topics:
        parts.append("I'm sorry for the inconvenience. I have referred your refund request to the manager for review; only the manager can approve it.")
    if "room_problem" in topics:
        parts.append("Thank you for reporting the room issue. " + ("Maintenance has been requested." if repair_scheduled else "We will assess the issue and arrange appropriate assistance."))
    if "noise" in topics:
        parts.append("I'm sorry about the disturbance. We will look into the noise and ask the team to help restore a quiet environment.")
    if "late_arrival" in topics:
        parts.append("Thank you for letting us know about your later arrival. We'll note it and reception can assist with check-in when you arrive.")
    if "early_checkin" in topics:
        parts.append("We will try to accommodate early check-in if a clean, suitable room is available. Please contact reception when you arrive.")
    if "lost_property" in topics:
        parts.append("I'm sorry to hear that. Please share the item description and where you last saw it with reception so we can help look for it.")
    if "question" in topics:
        parts.append("Thank you for your question. Reception can confirm the details and help you with your request.")
    return " ".join(parts) or "Thank you for reaching out. Reception will be happy to help."
