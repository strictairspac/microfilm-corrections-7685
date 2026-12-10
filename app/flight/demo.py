"""把任务叙述完整跑一遍的可核验演示（``python3 -m app flight demo``）。

演示使用临时 SQLite 文件，因此还能验证“换目录回执丢失后重开工作台、同号重试
不新增版次”的持久化语义。
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

from app.domain import flight as fl
from app.flight.desk import FlightDesk


def run_narrative_demo() -> dict[str, Any]:
    report: dict[str, Any] = {}

    # 1) 数据规模与四批改录的查对数量演进：48 -> 24（旧匹配），修复后恒为 48。
    progression = fl.match_progression()
    report["catalog"] = {
        "paper": fl.PAPER, "issue": fl.DEFAULT_ISSUE,
        "pages": fl.PAGE_COUNT, "batches": fl.BATCH_COUNT, "batch_size": fl.BATCH_SIZE,
        "frames": fl.PAGE_COUNT * 2, "proofs": fl.PAGE_COUNT * 2,
        "regular_original_title": fl.REGULAR_TITLE,
        "supplement_original_title": fl.SUPPLEMENT_TITLE,
        "rerecorded_regular_title": fl.WIDE_REGULAR_TITLE,
        "progression": progression,
        "naive_final_matched": progression[-1]["naive_matched"],
        "fixed_final_matched": progression[-1]["fixed_matched"],
    }

    # 2) 四人并发核同一期 48 张校样，并统计整套耗时 p95。
    verification = fl.verify_all(fl.DEFAULT_ISSUE, workers=4)
    latency = fl.measure_set_latency(fl.DEFAULT_ISSUE, rounds=101, workers=4)
    report["proof_verification"] = {
        "workers": verification["workers"], "total": verification["total"],
        "passed": verification["passed"], "failed": verification["failed"],
        "regular_passed": verification["regular_passed"],
        "supplement_passed": verification["supplement_passed"],
        "single_round_elapsed_ms": verification["elapsed_ms"],
        "latency_p95_ms": latency["p95_ms"], "latency_max_ms": latency["max_ms"],
        "limit_ms": latency["limit_ms"], "within_60ms": latency["within_limit"],
        "failures": verification["failures"],
    }

    # 3) 查题铁律：原题“航班7”只取正刊帧；带圈“航班⑦”只认增刊帧。
    plain = fl.query_titles(fl.REGULAR_TITLE)
    circled = fl.query_titles(fl.SUPPLEMENT_TITLE)
    page7_plain = fl.query_titles(fl.REGULAR_TITLE, page=7)
    page7_circled = fl.query_titles(fl.SUPPLEMENT_TITLE, page=7)
    report["title_lookup"] = {
        "plain_title": fl.REGULAR_TITLE,
        "plain_matches": plain["count"],
        "plain_variants": sorted({i["variant"] for i in plain["items"]}),
        "circled_title": fl.SUPPLEMENT_TITLE,
        "circled_matches": circled["count"],
        "circled_variants": sorted({i["variant"] for i in circled["items"]}),
        "page7_plain": [{k: i[k] for k in ("frame_id", "edition_label", "reel", "title_match")}
                        for i in page7_plain["items"]],
        "page7_circled": [{k: i[k] for k in ("frame_id", "edition_label", "reel", "title_match")}
                          for i in page7_circled["items"]],
        "strict_rule_holds": (
            plain["count"] == 24 and all(i["variant"] == "regular" for i in plain["items"])
            and circled["count"] == 24 and all(i["variant"] == "supplement" for i in circled["items"])
            and page7_plain["items"][0]["reel"] == "R707"
            and page7_circled["items"][0]["reel"] == "R807"),
    }

    # 4) 借阅签“航班7（外圈不清）”：今天只调正刊一卷，不待核、不多开。
    slip_payload = {"slip_id": "J-20261210-P07", "issue": fl.DEFAULT_ISSUE, "page": 7,
                    "raw": "航班7（外圈不清）"}
    slip = fl.resolve_borrow_slip(slip_payload)
    report["borrow_slip"] = {
        "input": slip_payload["raw"],
        "parsed_title": slip["parsed_title"],
        "circle_unclear": slip["circle_unclear"],
        "status": slip["status"], "decision": slip["decision"],
        "defer": slip["defer"], "pending": slip["pending"],
        "volumes_today": slip["volumes"], "volume_count": slip["volume_count"],
        "pull": [{k: p[k] for k in ("frame_id", "edition_label", "reel", "volume_no",
                                    "catalog_title", "title_match")} for p in slip["pull"]],
        "alternative_not_pulled": [{k: a[k] for k in ("frame_id", "edition_label", "reel",
                                                       "not_pulled_reason")}
                                   for a in slip["alternatives_not_pulled"]],
        "warnings": slip["warnings"], "action_hint": slip["action_hint"],
        "correct_today_pull": slip["status"] == "ready" and slip["volumes"] == ["R707"]
                              and not slip["defer"] and len(slip["alternatives_not_pulled"]) == 1,
    }

    # 5) 按期换目录：草稿隔离、本期单独换上、题名变旧校样失效、回执同号幂等。
    with tempfile.TemporaryDirectory(prefix="flight-demo-") as folder:
        db_path = str(Path(folder) / "flight.sqlite3")
        desk = FlightDesk(db_path)
        try:
            desk.ensure_issue(fl.DEFAULT_ISSUE, actor="seed")
            desk.ensure_issue("2026-12-11", actor="seed")  # 别期
            checked_a = desk.verify_issue(fl.DEFAULT_ISSUE, workers=4)
            binding_before = checked_a["binding_digest"]

            # 别期改题：未核，留在 B 期草稿，不影响 A 期线上目录与版次。
            b_change = desk.stage_title_change(
                "2026-12-11", {"page": 3, "variant": "regular",
                               "new_title": "航班７（早班）", "change_id": "CHG-B-001"},
                actor="editor")
            b_live_p3 = next(f for f in desk.live_frames("2026-12-11") if f.page == 3
                             and f.variant == "regular")
            b_book = desk.book_snapshot("2026-12-11")

            # 本期 A 题名变化并凭回执单独换版 -> 旧校样全部失效。
            a_change = desk.stage_title_change(
                fl.DEFAULT_ISSUE, {"page": 1, "variant": "regular",
                                   "new_title": "航班７（首班）", "change_id": "CHG-A-001"},
                actor="editor")
            receipt_no = "RCPT-20261210-A-001"
            first_swap = desk.publish_drafts(fl.DEFAULT_ISSUE, receipt_no, actor="publisher")
            a_book = desk.book_snapshot(fl.DEFAULT_ISSUE)
            invalid_count = sum(1 for p in a_book["proofs"].values() if p["status"] == "invalid")

            # 回执丢失：重开工作台，用同号重试 -> 读回原回执，不新增版次。
            desk.close()
            desk = FlightDesk(db_path)
            replay = desk.publish_drafts(fl.DEFAULT_ISSUE, receipt_no, actor="publisher")
            a_book_after_replay = desk.book_snapshot(fl.DEFAULT_ISSUE)
            receipts = desk.list_receipts(fl.DEFAULT_ISSUE)

            # 同号换内容必须冲突。
            conflict = None
            try:
                desk.publish_drafts(fl.DEFAULT_ISSUE, receipt_no,
                                    actor="publisher")  # 同内容仍幂等
                # 构造同号不同指纹：直接改 A 期草稿后用同号发布。
                desk.stage_title_change(fl.DEFAULT_ISSUE,
                                        {"page": 2, "variant": "regular",
                                         "new_title": "航班７（二班）", "change_id": "CHG-A-002"})
                desk.publish_drafts(fl.DEFAULT_ISSUE, receipt_no, actor="publisher")
            except Exception as error:  # noqa: BLE001 - 演示需收集结构化冲突
                conflict = {"type": type(error).__name__, "message": str(error)}

            # 重新核校本期 -> 新目录下 48 张再次全部查对。
            rechecked = desk.verify_issue(fl.DEFAULT_ISSUE, workers=4)

            # 别期 B 的改题仍在草稿、版次未动。
            b_book_final = desk.book_snapshot("2026-12-11")
            b_live_p3_final = next(f for f in desk.live_frames("2026-12-11") if f.page == 3
                                   and f.variant == "regular")
            slip_via_desk = desk.slip(slip_payload)
        finally:
            desk.close()

    report["catalog_governance"] = {
        "issue_a": fl.DEFAULT_ISSUE, "issue_b": "2026-12-11",
        "a_verified_before_change": checked_a["passed"],
        "binding_digest_before": binding_before,
        "b_draft_change_status": b_change["status"],
        "b_live_title_unchanged": b_live_p3.catalog_title == fl.WIDE_REGULAR_TITLE,
        "b_version_after_draft": b_book["version"],
        "a_stage_status": a_change["status"],
        "first_swap": {k: first_swap[k] for k in
                       ("version", "version_incremented", "changed", "applied_draft_changes",
                        "invalidated_old_proofs", "receipt_no")},
        "a_version_after_swap": a_book["version"],
        "invalidated_old_proofs": invalid_count,
        "receipt_replay_same_response": replay == first_swap,
        "a_version_after_replay": a_book_after_replay["version"],
        "receipt_rows_for_a": len(receipts),
        "same_number_different_content_conflict": conflict,
        "a_reverified_passed": rechecked["passed"],
        "a_reverified_total": rechecked["total"],
        "b_still_draft_changes": len(b_book_final["draft_changes"]),
        "b_version_final": b_book_final["version"],
        "b_live_title_still_original_wide": b_live_p3_final.catalog_title == fl.WIDE_REGULAR_TITLE,
        "slip_via_persistent_desk_volumes": slip_via_desk["volumes"],
        "governance_holds": (
            first_swap["version"] == 2 and first_swap["invalidated_old_proofs"] == 48
            and invalid_count == 48 and replay == first_swap
            and a_book_after_replay["version"] == 2 and len(receipts) == 1
            and conflict is not None and rechecked["passed"] == 48
            and len(b_book_final["draft_changes"]) == 1 and b_book_final["version"] == 1
            and b_live_p3_final.catalog_title == fl.WIDE_REGULAR_TITLE
            and slip_via_desk["volumes"] == ["R707"]),
    }

    report["all_checks_passed"] = bool(
        report["catalog"]["fixed_final_matched"] == 48
        and report["catalog"]["naive_final_matched"] == 24
        and report["proof_verification"]["passed"] == 48
        and report["proof_verification"]["within_60ms"]
        and report["title_lookup"]["strict_rule_holds"]
        and report["borrow_slip"]["correct_today_pull"]
        and report["catalog_governance"]["governance_holds"])
    return report
