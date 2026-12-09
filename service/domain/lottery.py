"""Lottery plate arrangement for equally likely draft-pair lot draws.

The catalog holds two length classes (e.g. five-word and six-word drafts) and two
topics (transport and services), so a short/long plate can be paired in four
ways. Six lots are grouped three plates to a page and each plate takes two lots,
which always leaves one of the four pairings unused. Withdrawals do not rewrite
history: a lot keeps its original pair, and an alternate active plate can carry
the surviving draft when the page is redeemed.
"""
import json
import secrets
import sqlite3

from ..codec import encode
from ..errors import ServiceError
from . import feeds

LOTS_PER_PLATE = 2
TARGET_LOTS_PER_DRAFT = 3
PLATE_COUNT = 3
LOT_COUNT = PLATE_COUNT * LOTS_PER_PLATE
MAX_WORDS = 10000
LIST_LIMIT = 50

ROLE_SHORT = "short"
ROLE_LONG = "long"
TOPIC_TRANSPORT = "transport"
TOPIC_SERVICES = "services"
TOPICS = (TOPIC_TRANSPORT, TOPIC_SERVICES)


def configure(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS lottery_layouts (
            layout_id TEXT PRIMARY KEY, spec TEXT NOT NULL, short_words INTEGER NOT NULL,
            long_words INTEGER NOT NULL, plate_words INTEGER NOT NULL, lots_per_plate INTEGER NOT NULL,
            target_lots_per_draft INTEGER NOT NULL, created_by TEXT NOT NULL, created_at INTEGER NOT NULL
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS lottery_drafts (
            layout_id TEXT NOT NULL REFERENCES lottery_layouts(layout_id), draft_id TEXT NOT NULL,
            topic TEXT NOT NULL, length_role TEXT NOT NULL, words INTEGER NOT NULL,
            PRIMARY KEY(layout_id, draft_id)
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS lottery_plates (
            layout_id TEXT NOT NULL REFERENCES lottery_layouts(layout_id), plate_id TEXT NOT NULL,
            plate_index INTEGER NOT NULL, short_draft TEXT NOT NULL, long_draft TEXT NOT NULL,
            PRIMARY KEY(layout_id, plate_id), UNIQUE(layout_id, plate_index),
            UNIQUE(layout_id, short_draft, long_draft)
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS lottery_lots (
            layout_id TEXT NOT NULL REFERENCES lottery_layouts(layout_id), lot_number INTEGER NOT NULL,
            plate_id TEXT NOT NULL, short_draft TEXT NOT NULL, long_draft TEXT NOT NULL,
            PRIMARY KEY(layout_id, lot_number), UNIQUE(layout_id, plate_id, lot_number)
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS lottery_draws (
            layout_id TEXT PRIMARY KEY REFERENCES lottery_layouts(layout_id),
            lot_number INTEGER NOT NULL, drawn_by TEXT NOT NULL, drawn_at INTEGER NOT NULL,
            FOREIGN KEY(layout_id, lot_number) REFERENCES lottery_lots(layout_id, lot_number)
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS lottery_withdrawals (
            layout_id TEXT NOT NULL, draft_id TEXT NOT NULL, recorded_by TEXT NOT NULL,
            recorded_at INTEGER NOT NULL, note TEXT NOT NULL,
            PRIMARY KEY(layout_id, draft_id),
            FOREIGN KEY(layout_id, draft_id) REFERENCES lottery_drafts(layout_id, draft_id)
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS lottery_redemptions (
            layout_id TEXT NOT NULL, lot_number INTEGER NOT NULL, redeemed_by TEXT NOT NULL,
            redeemed_at INTEGER NOT NULL, printed INTEGER NOT NULL, reason TEXT NOT NULL,
            plate_id TEXT NOT NULL, short_draft TEXT NOT NULL, long_draft TEXT NOT NULL,
            substituted INTEGER NOT NULL, original_short TEXT NOT NULL, original_long TEXT NOT NULL,
            note TEXT NOT NULL,
            PRIMARY KEY(layout_id, lot_number),
            FOREIGN KEY(layout_id, lot_number) REFERENCES lottery_lots(layout_id, lot_number)
        )
    """)


def parse_drafts(data):
    incoming = data.get("drafts")
    if not isinstance(incoming, list) or len(incoming) != 4:
        raise ValueError("drafts must name exactly four draft records")
    parsed = []
    seen_ids, seen_topics = set(), set()
    for item in incoming:
        if not isinstance(item, dict):
            raise ValueError("each draft must be an object")
        identity = feeds.token(item.get("draft_id"), "draft_id")
        if identity in seen_ids:
            raise ValueError(f"duplicate draft_id {identity}")
        seen_ids.add(identity)
        topic = item.get("topic")
        if topic not in TOPICS:
            raise ValueError("topic must be transport or services")
        role = item.get("length_role")
        if role not in (ROLE_SHORT, ROLE_LONG):
            raise ValueError("length_role must be short or long")
        words = feeds.number(item.get("words"), "words", 1, MAX_WORDS)
        topic_role = (topic, role)
        if topic_role in seen_topics:
            raise ValueError(f"topic {topic} already has a {role} draft")
        seen_topics.add(topic_role)
        parsed.append({"draft_id": identity, "topic": topic, "length_role": role, "words": words})
    shorts = sorted((item for item in parsed if item["length_role"] == ROLE_SHORT),
                    key=lambda item: item["draft_id"])
    longs = sorted((item for item in parsed if item["length_role"] == ROLE_LONG),
                   key=lambda item: item["draft_id"])
    if len(shorts) != 2 or len(longs) != 2:
        raise ValueError("each length class needs exactly two drafts")
    short_words = {item["words"] for item in shorts}
    long_words = {item["words"] for item in longs}
    if len(short_words) != 1 or len(long_words) != 1:
        raise ValueError("the two drafts of a length class must share one word count")
    if next(iter(long_words)) <= next(iter(short_words)):
        raise ValueError("long drafts must carry more words than short drafts")
    return parsed, shorts, longs, next(iter(short_words)), next(iter(long_words))


def resolve_excluded(data, shorts, longs):
    short_ids = [item["draft_id"] for item in shorts]
    long_ids = [item["draft_id"] for item in longs]
    if "excluded_pair" not in data or data["excluded_pair"] is None:
        return short_ids[0], long_ids[0], True
    pair = data["excluded_pair"]
    if not isinstance(pair, list) or len(pair) != 2 or not all(isinstance(x, str) for x in pair):
        raise ValueError("excluded_pair must hold one short and one long draft identifier")
    short_id, long_id = pair
    if short_id not in short_ids:
        raise ValueError("excluded_pair must start with a short draft identifier")
    if long_id not in long_ids:
        raise ValueError("excluded_pair must end with a long draft identifier")
    return short_id, long_id, False


def plan_layout(drafts, excluded_short, excluded_long):
    shorts = sorted((item for item in drafts if item["length_role"] == ROLE_SHORT),
                    key=lambda item: item["draft_id"])
    longs = sorted((item for item in drafts if item["length_role"] == ROLE_LONG),
                   key=lambda item: item["draft_id"])
    pairings = sorted((s["draft_id"], l["draft_id"]) for s in shorts for l in longs)
    pairings = [pair for pair in pairings if pair != (excluded_short, excluded_long)]
    if len(pairings) != PLATE_COUNT:
        raise ValueError("the lottery requires exactly three plates and one excluded pairing")
    plates, lots = [], []
    lot_number = 1
    for index, (short_id, long_id) in enumerate(pairings, 1):
        plate_id = f"plate-{index}"
        plates.append({"plate_id": plate_id, "plate_index": index,
                       "short_draft": short_id, "long_draft": long_id,
                       "lot_numbers": [lot_number, lot_number + 1]})
        for offset in range(LOTS_PER_PLATE):
            lots.append({"lot_number": lot_number + offset, "plate_id": plate_id,
                         "short_draft": short_id, "long_draft": long_id})
        lot_number += LOTS_PER_PLATE
    appearances = {item["draft_id"]: 0 for item in drafts}
    for lot in lots:
        appearances[lot["short_draft"]] += 1
        appearances[lot["long_draft"]] += 1
    draft_report = []
    for item in sorted(drafts, key=lambda entry: entry["draft_id"]):
        used = appearances[item["draft_id"]]
        draft_report.append({**item, "lots_held": used,
                             "target_lots": TARGET_LOTS_PER_DRAFT,
                             "short_lots": max(0, TARGET_LOTS_PER_DRAFT - used),
                             "surplus_lots": max(0, used - TARGET_LOTS_PER_DRAFT)})
    return {
        "plates": plates,
        "lots": lots,
        "drafts": draft_report,
        "excluded_pair": {"short_draft": excluded_short, "long_draft": excluded_long},
    }


def get_layout(db, layout_id):
    row = db.execute("SELECT * FROM lottery_layouts WHERE layout_id=?", (layout_id,)).fetchone()
    if not row:
        raise ServiceError(404, "lottery_layout_unknown", "No lottery layout with this identifier")
    return row


def arrange(db, data):
    feeds.fields(data, ("layout_id", "drafts", "actor", "at"), ("excluded_pair",))
    layout_id = feeds.token(data["layout_id"], "layout_id")
    actor = feeds.token(data["actor"], "actor")
    at = feeds.timestamp(data["at"], "at")
    drafts, shorts, longs, short_words, long_words = parse_drafts(data)
    excluded_short, excluded_long, defaulted = resolve_excluded(data, shorts, longs)
    plan = plan_layout(drafts, excluded_short, excluded_long)
    existing = db.execute("SELECT * FROM lottery_layouts WHERE layout_id=?", (layout_id,)).fetchone()
    if existing:
        if existing["spec"] != encode(data):
            raise ServiceError(409, "lottery_layout_conflict",
                               "Layout identifier already names a different arrangement")
        stored_spec = json.loads(existing["spec"])
        return present_layout(db, existing) | {
            "excluded_pair_defaulted": "excluded_pair" not in stored_spec}
    db.execute("""
        INSERT INTO lottery_layouts VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (layout_id, encode(data), short_words, long_words, short_words + long_words,
          LOTS_PER_PLATE, TARGET_LOTS_PER_DRAFT, actor, at))
    db.executemany("INSERT INTO lottery_drafts VALUES (?, ?, ?, ?, ?)",
                   [(layout_id, item["draft_id"], item["topic"], item["length_role"], item["words"])
                    for item in sorted(drafts, key=lambda entry: entry["draft_id"])])
    db.executemany("INSERT INTO lottery_plates VALUES (?, ?, ?, ?, ?)",
                   [(layout_id, item["plate_id"], item["plate_index"], item["short_draft"],
                     item["long_draft"]) for item in plan["plates"]])
    db.executemany("INSERT INTO lottery_lots VALUES (?, ?, ?, ?, ?)",
                   [(layout_id, item["lot_number"], item["plate_id"], item["short_draft"],
                     item["long_draft"]) for item in plan["lots"]])
    return present_layout(db, get_layout(db, layout_id)) | {
        "excluded_pair_defaulted": defaulted}


def withdrawn_set(db, layout_id):
    return {row["draft_id"] for row in db.execute(
        "SELECT draft_id FROM lottery_withdrawals WHERE layout_id=?", (layout_id,))}


def present_layout(db, layout):
    layout_id = layout["layout_id"]
    drafts = [dict(row) for row in db.execute(
        "SELECT * FROM lottery_drafts WHERE layout_id=? ORDER BY draft_id", (layout_id,))]
    plates = [dict(row) for row in db.execute(
        "SELECT * FROM lottery_plates WHERE layout_id=? ORDER BY plate_index", (layout_id,))]
    lots = [dict(row) for row in db.execute(
        "SELECT * FROM lottery_lots WHERE layout_id=? ORDER BY lot_number", (layout_id,))]
    withdrawn = withdrawn_set(db, layout_id)
    appearances = {item["draft_id"]: 0 for item in drafts}
    for lot in lots:
        appearances[lot["short_draft"]] += 1
        appearances[lot["long_draft"]] += 1
    active_pairs = {(item["short_draft"], item["long_draft"]) for item in plates}
    all_pairs = {(s["draft_id"], l["draft_id"])
                 for s in drafts if s["length_role"] == ROLE_SHORT
                 for l in drafts if l["length_role"] == ROLE_LONG}
    excluded = next(iter(all_pairs - active_pairs))
    for item in drafts:
        used = appearances[item["draft_id"]]
        item["lots_held"] = used
        item["target_lots"] = TARGET_LOTS_PER_DRAFT
        item["short_lots"] = max(0, TARGET_LOTS_PER_DRAFT - used)
        item["surplus_lots"] = max(0, used - TARGET_LOTS_PER_DRAFT)
        item["withdrawn"] = item["draft_id"] in withdrawn
    for plate in plates:
        plate["lot_numbers"] = [lot["lot_number"] for lot in lots if lot["plate_id"] == plate["plate_id"]]
    draw = db.execute("SELECT * FROM lottery_draws WHERE layout_id=?", (layout_id,)).fetchone()
    redemptions = db.execute(
        "SELECT lot_number FROM lottery_redemptions WHERE layout_id=? AND printed=1", (layout_id,))
    return {
        "layout_id": layout_id,
        "short_words": layout["short_words"],
        "long_words": layout["long_words"],
        "plate_words": layout["plate_words"],
        "lots_per_plate": layout["lots_per_plate"],
        "target_lots_per_draft": layout["target_lots_per_draft"],
        "created_by": layout["created_by"],
        "created_at": layout["created_at"],
        "drafts": drafts,
        "plates": plates,
        "lots": lots,
        "excluded_pair": {"short_draft": excluded[0], "long_draft": excluded[1]},
        "drawn_lot_number": draw["lot_number"] if draw else None,
        "printed_lot_numbers": [row["lot_number"] for row in redemptions],
    }


def draw(db, data):
    feeds.fields(data, ("layout_id", "actor", "at"))
    layout_id = feeds.token(data["layout_id"], "layout_id")
    actor = feeds.token(data["actor"], "actor")
    at = feeds.timestamp(data["at"], "at")
    layout = get_layout(db, layout_id)
    if at < layout["created_at"]:
        raise ValueError("a draw cannot predate the arrangement")
    previous = db.execute("SELECT * FROM lottery_draws WHERE layout_id=?", (layout_id,)).fetchone()
    if previous:
        if (previous["drawn_by"], previous["drawn_at"]) != (actor, at):
            raise ServiceError(409, "lottery_drawn", "This layout already has a recorded draw")
        lot_number = previous["lot_number"]
    else:
        lot_number = 1 + secrets.randbelow(LOT_COUNT)
        db.execute("INSERT INTO lottery_draws VALUES (?, ?, ?, ?)",
                   (layout_id, lot_number, actor, at))
    lot = db.execute("SELECT * FROM lottery_lots WHERE layout_id=? AND lot_number=?",
                     (layout_id, lot_number)).fetchone()
    return {"layout_id": layout_id, "lot_number": lot_number, "plate_id": lot["plate_id"],
            "short_draft": lot["short_draft"], "long_draft": lot["long_draft"],
            "drawn_by": actor, "drawn_at": at}


def require_draft(db, layout_id, draft_id):
    row = db.execute("SELECT * FROM lottery_drafts WHERE layout_id=? AND draft_id=?",
                     (layout_id, draft_id)).fetchone()
    if not row:
        raise ServiceError(404, "lottery_draft_unknown", "No draft with this identifier in the layout")
    return row


def withdraw(db, data):
    feeds.fields(data, ("layout_id", "draft_id", "actor", "recorded_at", "note"))
    layout_id = feeds.token(data["layout_id"], "layout_id")
    draft_id = feeds.token(data["draft_id"], "draft_id")
    actor = feeds.token(data["actor"], "actor")
    recorded_at = feeds.timestamp(data["recorded_at"], "recorded_at")
    note = feeds.text(data["note"], "note", 200)
    layout = get_layout(db, layout_id)
    require_draft(db, layout_id, draft_id)
    if recorded_at < layout["created_at"]:
        raise ValueError("a withdrawal cannot predate the arrangement")
    claimed = db.execute("""
        SELECT 1 FROM lottery_redemptions r JOIN lottery_lots l
          ON r.layout_id=l.layout_id AND r.lot_number=l.lot_number
        WHERE r.layout_id=? AND r.printed=1 AND (? IN (l.short_draft, l.long_draft))
        LIMIT 1
    """, (layout_id, draft_id)).fetchone()
    if claimed:
        raise ServiceError(409, "lottery_draft_printed",
                           "A printed page already used this draft and cannot be withdrawn")
    previous = db.execute("SELECT * FROM lottery_withdrawals WHERE layout_id=? AND draft_id=?",
                          (layout_id, draft_id)).fetchone()
    if previous:
        if (previous["recorded_by"], previous["recorded_at"], previous["note"]) != (actor, recorded_at, note):
            raise ServiceError(409, "lottery_withdrawal_conflict",
                               "The draft already has a different withdrawal record")
        return {"layout_id": layout_id, "draft_id": draft_id, "recorded_by": actor,
                "recorded_at": recorded_at, "note": note}
    db.execute("INSERT INTO lottery_withdrawals VALUES (?, ?, ?, ?, ?)",
               (layout_id, draft_id, actor, recorded_at, note))
    return {"layout_id": layout_id, "draft_id": draft_id, "recorded_by": actor,
            "recorded_at": recorded_at, "note": note}


def active_plates(db, layout_id):
    withdrawn = withdrawn_set(db, layout_id)
    plates = db.execute("SELECT * FROM lottery_plates WHERE layout_id=? ORDER BY plate_index",
                        (layout_id,)).fetchall()
    return [dict(plate) for plate in plates
            if plate["short_draft"] not in withdrawn and plate["long_draft"] not in withdrawn]


def redemption_payload(db, layout_id, lot_number, actor, at, note):
    lot = db.execute("SELECT * FROM lottery_lots WHERE layout_id=? AND lot_number=?",
                     (layout_id, lot_number)).fetchone()
    if not lot:
        raise ServiceError(404, "lottery_lot_unknown", "No lot with this number in the layout")
    withdrawn = withdrawn_set(db, layout_id)
    original_short, original_long = lot["short_draft"], lot["long_draft"]
    short_gone = original_short in withdrawn
    long_gone = original_long in withdrawn
    if not short_gone and not long_gone:
        return {
            "printed": True, "reason": "original_pair", "substituted": False,
            "plate_id": lot["plate_id"], "short_draft": original_short, "long_draft": original_long,
            "original_short": original_short, "original_long": original_long,
        }
    available = active_plates(db, layout_id)
    replacement = None
    if short_gone and not long_gone:
        replacement = next((plate for plate in available if plate["long_draft"] == original_long), None)
    elif long_gone and not short_gone:
        replacement = next((plate for plate in available if plate["short_draft"] == original_short), None)
    if replacement is None:
        return {
            "printed": False,
            "reason": "no_substitute" if (short_gone or long_gone) else "original_pair",
            "substituted": False, "plate_id": lot["plate_id"],
            "short_draft": original_short, "long_draft": original_long,
            "original_short": original_short, "original_long": original_long,
        }
    return {
        "printed": True, "reason": "substitute_pair", "substituted": True,
        "plate_id": replacement["plate_id"],
        "short_draft": replacement["short_draft"], "long_draft": replacement["long_draft"],
        "original_short": original_short, "original_long": original_long,
    }


def redeem(db, data):
    feeds.fields(data, ("layout_id", "lot_number", "actor", "at", "note"))
    layout_id = feeds.token(data["layout_id"], "layout_id")
    actor = feeds.token(data["actor"], "actor")
    at = feeds.timestamp(data["at"], "at")
    note = feeds.text(data["note"], "note", 200)
    lot_number = feeds.number(data["lot_number"], "lot_number", 1, LOT_COUNT)
    layout = get_layout(db, layout_id)
    if at < layout["created_at"]:
        raise ValueError("a redemption cannot predate the arrangement")
    previous = db.execute("SELECT * FROM lottery_redemptions WHERE layout_id=? AND lot_number=?",
                          (layout_id, lot_number)).fetchone()
    if previous:
        return redemption_response(previous, actor, at, note, already=True)
    outcome = redemption_payload(db, layout_id, lot_number, actor, at, note)
    try:
        db.execute("""
            INSERT INTO lottery_redemptions
            (layout_id, lot_number, redeemed_by, redeemed_at, printed, reason, plate_id,
             short_draft, long_draft, substituted, original_short, original_long, note)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (layout_id, lot_number, actor, at, int(outcome["printed"]), outcome["reason"],
              outcome["plate_id"], outcome["short_draft"], outcome["long_draft"],
              int(outcome["substituted"]), outcome["original_short"], outcome["original_long"], note))
    except sqlite3.IntegrityError:
        # BEGIN IMMEDIATE serializes writers; a racing redemption wins the primary key.
        winner = db.execute("SELECT * FROM lottery_redemptions WHERE layout_id=? AND lot_number=?",
                            (layout_id, lot_number)).fetchone()
        if winner:
            return redemption_response(winner, actor, at, note, already=True)
        raise
    saved = db.execute("SELECT * FROM lottery_redemptions WHERE layout_id=? AND lot_number=?",
                       (layout_id, lot_number)).fetchone()
    # A blocked attempt is still a committed, single redemption record so later retries
    # and withdrawal checks observe the same immutable outcome without a second print.
    return redemption_response(saved, actor, at, note, already=False)

def redemption_response(row, actor, at, note, already):
    return {
        "layout_id": row["layout_id"], "lot_number": row["lot_number"],
        "redeemed_by": row["redeemed_by"], "redeemed_at": row["redeemed_at"],
        "printed": bool(row["printed"]), "reason": row["reason"], "plate_id": row["plate_id"],
        "short_draft": row["short_draft"], "long_draft": row["long_draft"],
        "substituted": bool(row["substituted"]),
        "original_pair": {"short_draft": row["original_short"], "long_draft": row["original_long"]},
        "already_redeemed": already, "note": row["note"],
    }


def inspect(db, data):
    feeds.fields(data, ("layout_id",))
    layout_id = feeds.token(data["layout_id"], "layout_id")
    layout = get_layout(db, layout_id)
    result = present_layout(db, layout)
    withdrawn = withdrawn_set(db, layout_id)
    result["withdrawn_drafts"] = sorted(withdrawn)
    result["withdrawals"] = [dict(row) for row in db.execute(
        "SELECT layout_id, draft_id, recorded_by, recorded_at, note FROM lottery_withdrawals "
        "WHERE layout_id=? ORDER BY recorded_at, draft_id", (layout_id,))]
    result["redemptions"] = [redemption_response(row, row["redeemed_by"], row["redeemed_at"],
                                                 row["note"], already=False)
                             for row in db.execute(
        "SELECT * FROM lottery_redemptions WHERE layout_id=? ORDER BY lot_number", (layout_id,))]
    for lot in result["lots"]:
        lot["withdrawn_drafts"] = sorted(name for name in (lot["short_draft"], lot["long_draft"])
                                         if name in withdrawn)
    draw = db.execute("SELECT * FROM lottery_draws WHERE layout_id=?", (layout_id,)).fetchone()
    result["draw"] = dict(draw) if draw else None
    return result


def list_layouts(db, data):
    feeds.fields(data, (), ("limit",))
    limit = feeds.number(data.get("limit", 20), "limit", 1, LIST_LIMIT)
    rows = db.execute("""
        SELECT layout_id, short_words, long_words, plate_words, lots_per_plate,
               target_lots_per_draft, created_by, created_at
        FROM lottery_layouts ORDER BY created_at DESC, layout_id LIMIT ?
    """, (limit,))
    layouts = [dict(row) for row in rows]
    for item in layouts:
        item["drawn"] = bool(db.execute(
            "SELECT 1 FROM lottery_draws WHERE layout_id=?", (item["layout_id"],)).fetchone())
        item["printed_lots"] = db.execute(
            "SELECT COUNT(*) FROM lottery_redemptions WHERE layout_id=? AND printed=1",
            (item["layout_id"],)).fetchone()[0]
    return {"layouts": layouts, "limit": limit}
