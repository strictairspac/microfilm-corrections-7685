from .ledger import FrameSlot, frame_ref, positive
from .flight import title_matches


def evaluate(query, records, policy, context):
    wanted = FrameSlot.parse(query, policy)
    needle = query.get("heading")
    if needle is not None and (not isinstance(needle, str) or not needle.strip() or len(needle) > 90):
        raise ValueError("invalid heading fragment")
    candidates, malformed, retired = [], 0, 0
    for row in records:
        if row.get("kind") != "page" or any(row.get(field) != getattr(wanted, field) for field in ("paper","issue","edition","page")):
            continue
        if row.get("state") == "withdrawn":
            retired += 1
            continue
        if row.get("state") != "indexed":
            continue
        try:
            reel, index = frame_ref(row.get("frame"), policy)
            priority = positive(row.get("priority"), "copy quality rank", 9)
            sequence = positive(row.get("sequence"), "correction sequence", 1000000)
            title = row.get("heading")
            if not isinstance(title, str) or not title.strip():
                raise ValueError("missing heading")
        except ValueError:
            malformed += 1
            continue
        if needle is not None and not title_matches(needle.strip(), title):
            continue
        evidence = {"id":row["id"], "frame":row["frame"], "reel":reel, "frame_index":index, "sequence":sequence,
                    "heading":title, "previous_frame":f"{reel}-{index-1:03d}" if index > 1 else None,
                    "next_frame":f"{reel}-{index+1:03d}" if index < policy["reels"][reel] else None}
        candidates.append((priority, -sequence, row["id"], evidence))
    candidates.sort(key=lambda row: row[:3])
    return {"items":[row[-1] for row in candidates[:policy["max_candidates"]]], "invalid_frames":malformed,
            "withdrawn_slots":retired, "issue":wanted.issue}
