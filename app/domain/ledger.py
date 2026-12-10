from dataclasses import dataclass
from datetime import date
import re


FRAME = re.compile(r"(R[1-9][0-9]{0,3})-([0-9]{3})")
DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def positive(value, field, maximum):
    if type(value) is not int or not 1 <= value <= maximum:
        raise ValueError(f"invalid {field}")
    return value


def issue_day(value):
    if not isinstance(value, str) or not DAY.fullmatch(value):
        raise ValueError("use an exact issue calendar day")
    return date.fromisoformat(value).isoformat()


def frame_ref(value, policy):
    match = FRAME.fullmatch(value) if isinstance(value, str) else None
    if not match:
        raise ValueError("frame reference is malformed")
    reel, raw_index = match.groups()
    index = positive(int(raw_index), "frame index", policy["reels"].get(reel, 0))
    return reel, index


@dataclass(frozen=True)
class FrameSlot:
    paper: str
    issue: str
    edition: str
    page: int

    @classmethod
    def parse(cls, row, policy):
        if row.get("paper") not in policy["papers"] or row.get("edition") not in policy["editions"]:
            raise ValueError("unknown paper or edition")
        return cls(row["paper"], issue_day(row.get("issue")), row["edition"], positive(row.get("page"), "page", 100))


def merge(records, staged, policy):
    final = {row["id"]: row for row in records if row.get("kind") == "page"}
    final.update(staged)
    claimed = {}
    for row in final.values():
        if row.get("state") == "withdrawn":
            continue
        try:
            stamp = frame_ref(row.get("frame"), policy)
        except ValueError:
            if row["id"] in staged:
                raise
            continue
        if stamp in claimed:
            raise ValueError(f"physical frame claimed by {claimed[stamp]} and {row['id']}")
        claimed[stamp] = row["id"]
    return final
