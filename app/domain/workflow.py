from .ledger import frame_ref, merge, positive


def build(event, source, policy):
    if not isinstance(event, dict) or set(event) - {"id","sequence","withdraw","frame","heading","reason"}:
        raise ValueError("malformed corrigendum")
    sequence = positive(event.get("sequence"), "upstream sequence", 1000000)
    refresh = event.get("withdraw", False)
    if type(refresh) is not bool:
        raise ValueError("withdraw must be boolean")
    canonical = {"sequence":sequence, "withdraw":refresh}
    if refresh:
        reason = event.get("reason")
        if not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 150 or "frame" in event or "heading" in event:
            raise ValueError("withdrawal requires only an edition correction reason")
        canonical["reason"] = reason.strip()
        update = {**source, "state":"withdrawn", "heading":"", "withdrawal":canonical["reason"]}
    else:
        frame_ref(event.get("frame"), policy)
        heading = event.get("heading")
        if not isinstance(heading, str) or not 1 <= len(heading.strip()) <= 120:
            raise ValueError("corrected heading required")
        canonical.update(frame=event["frame"], heading=heading.strip())
        update = {**source, "state":"indexed", "frame":event["frame"], "heading":heading.strip()}
        update.pop("withdrawal", None)
    previous = source["sequence"]
    if sequence < previous:
        return "stale", None
    if sequence == previous:
        if source.get("corrigendum") != canonical:
            raise ValueError("source sequence describes inconsistent frame changes")
        return "replayed", None
    if source.get("state") == "withdrawn" and not refresh:
        raise ValueError("a retired slot requires a new archive ID")
    return "accepted", {**update, "sequence":sequence, "corrigendum":canonical}


def apply(command, payload, records, policy, context):
    if command == "withdraw_frame":
        entries = [{**payload, "withdraw":True}]
    elif command == "apply_corrigenda":
        entries = payload.get("entries")
    else:
        raise ValueError("unknown archive operation")
    if not isinstance(entries, list) or not 1 <= len(entries) <= 25:
        raise ValueError("submit 1–25 frame corrections")
    live = {row["id"]:row for row in records if row.get("kind") == "page"}
    staged, evidence = {}, []
    for event in entries:
        key = event.get("id") if isinstance(event, dict) else None
        if not isinstance(key, str) or key not in live:
            raise ValueError("unknown archive slot")
        result, replacement = build(event, staged.get(key, live[key]), policy)
        if replacement:
            staged[key] = replacement
        evidence.append({"id":key,"result":result})
    merge(records, staged, policy)
    return {"changes":list(staged.values()), "response":{"entries":evidence,"changed":len(staged)}}
