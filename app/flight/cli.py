"""``python3 -m app flight ...`` 子命令处理。"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from app.domain import flight as fl
from app.errors import BusinessError
from app.flight.demo import run_narrative_demo
from app.flight.desk import FlightDesk
from app.jsoncodec import MAX_BODY, load


def read_json(path: str) -> Any:
    if path == "-":
        raw = sys.stdin.buffer.read(MAX_BODY + 1)
    else:
        with Path(path).open("rb") as handle:
            raw = handle.read(MAX_BODY + 1)
    if len(raw) > MAX_BODY:
        raise BusinessError("JSON input exceeds 1 MiB")
    try:
        return load(raw)
    except BusinessError:
        raise
    except (ValueError, UnicodeError) as error:
        raise BusinessError(f"Malformed JSON: {error}") from error


def _payload_object(value: Any) -> dict[str, Any]:
    if type(value) is not dict:
        raise BusinessError("输入必须是 JSON 对象")
    return value


def handle_flight(args: Any) -> dict[str, Any]:
    action = args.flight_action
    if action == "demo":
        return run_narrative_demo()

    desk = FlightDesk(args.flight_db)
    try:
        if action == "seed":
            return desk.ensure_issue(args.issue, actor="cli-seed")

        if action == "issues":
            return {"issues": desk.list_issues(), "active_issue": desk.active_issue()}

        if action == "activate":
            return desk.set_active_issue(args.issue)

        if action == "catalog":
            frames = desk.live_frames(args.issue)
            return {"issue": args.issue, "count": len(frames),
                    "frames": [fl.frame_evidence(frame, frame.catalog_title) for frame in frames]}

        if action == "proofs":
            frames = desk.live_frames(args.issue)
            return {"issue": args.issue, "count": len(frames),
                    "proofs": [proof.to_dict() for proof in fl.build_proofs(frames, args.issue)]}

        if action == "verify":
            report = fl.verify_all(args.issue, workers=args.workers)
            latency = fl.measure_set_latency(args.issue, rounds=args.rounds, workers=args.workers)
            return {
                "issue": args.issue,
                "verification": {k: v for k, v in report.items() if k != "results"},
                "latency": {k: v for k, v in latency.items() if k != "durations_ms" and k != "last_report"},
                "proof_results": report["results"],
            }

        if action == "query":
            payload = _payload_object(read_json(args.input))
            issue = payload.get("issue") or payload.get("期") or args.issue
            desk.ensure_issue(issue)
            return desk.query(payload)

        if action == "slip":
            payload = read_json(args.input)
            if isinstance(payload, dict):
                issue = payload.get("issue") or payload.get("期") or args.issue
            else:
                _, _, issue, _ = fl.parse_slip_request(payload)
            desk.ensure_issue(issue)
            return desk.slip(payload)

        if action == "stage":
            payload = _payload_object(read_json(args.input))
            issue = payload.get("issue") or payload.get("期") or args.issue
            change = payload.get("change") if isinstance(payload.get("change"), dict) else payload
            return desk.stage_title_change(issue, change, actor=getattr(args, "actor", "editor"))

        if action == "publish":
            payload = _payload_object(read_json(args.input))
            issue = payload.get("issue") or payload.get("期") or args.issue
            receipt_no = payload.get("receipt_no") or payload.get("回执号")
            if not receipt_no:
                raise BusinessError("publish 需要 receipt_no（换目录回执号）")
            return desk.publish_drafts(issue, str(receipt_no),
                                        actor=getattr(args, "actor", "publisher"))

        if action == "receipts":
            return {"receipts": desk.list_receipts(args.issue)}

        raise BusinessError(f"未知 flight 子命令: {action}")
    finally:
        desk.close()
