"""按期换目录的航班目录工作台（SQLite WAL 持久化）。

状态模型（每个报期一份 ``IssueBook`` JSON）：

* ``frames``        工作区帧（含已暂存的改题草稿）；
* ``published``      当前线上目录快照（库员查题/核校以它为准）；
* ``version``       该期目录版次，只有“新内容的换目录”才 +1；
* ``draft_changes`` 未核、未换版的别期/本期改题，留在草稿；
* ``proofs``        48 张校样的核对状态与所绑定的目录摘要；
* ``generations``   换目录版次流水（回执号、摘要、操作人）。

换目录回执存于 ``flight_receipts`` 表，以回执号为主键：回执丢失后用同号重试，
内容指纹一致就原样读回首次回执，绝不新增版次；同号换内容则按冲突拒绝。
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict
import sqlite3
import threading
from pathlib import Path
from typing import Any, Iterator

from app.domain.flight import (
    DEFAULT_ISSUE,
    FlightFrame,
    build_catalog,
    build_index,
    build_proofs,
    resolve_borrow_slip,
    verify_proof_set,
)
from app.errors import BusinessError, Conflict, Missing
from app.jsoncodec import digest, dump, load, text

SCHEMA = """
CREATE TABLE IF NOT EXISTS flight_state (
    issue TEXT PRIMARY KEY,
    state TEXT NOT NULL,
    updated TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS flight_receipts (
    receipt_no TEXT PRIMARY KEY,
    issue TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    version INTEGER NOT NULL,
    response TEXT NOT NULL,
    created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS flight_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def catalog_digest(frames: list[FlightFrame]) -> str:
    """目录题名快照摘要：题名一变，摘要即变，旧校样绑定随之失效。"""
    return digest([[frame.frame_id, frame.page, frame.variant, frame.catalog_title]
                    for frame in frames])


def _frames_from_dicts(rows: list[dict[str, Any]]) -> list[FlightFrame]:
    return [FlightFrame(**row) for row in rows]


class FlightDesk:
    def __init__(self, path: str = "data/flight.sqlite3"):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.db = sqlite3.connect(self.path, isolation_level=None, check_same_thread=False,
                                  timeout=4)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA busy_timeout=4000")
        if self.path != ":memory:":
            self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)

    def close(self) -> None:
        with self._lock:
            self.db.close()

    def __enter__(self) -> "FlightDesk":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    @contextmanager
    def _transaction(self, write: bool = False) -> Iterator[sqlite3.Connection]:
        with self._lock:
            try:
                self.db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield self.db
                self.db.commit()
            except Exception:
                self.db.rollback()
                raise

    # -- 基础状态 -----------------------------------------------------------

    def _load_book(self, db: sqlite3.Connection, issue: str) -> dict[str, Any] | None:
        row = db.execute("SELECT state FROM flight_state WHERE issue=?", (issue,)).fetchone()
        return load(row["state"]) if row else None

    def _save_book(self, db: sqlite3.Connection, book: dict[str, Any]) -> None:
        db.execute(
            "INSERT INTO flight_state(issue,state) VALUES(?,?) "
            "ON CONFLICT(issue) DO UPDATE SET state=excluded.state, updated=CURRENT_TIMESTAMP",
            (book["issue"], dump(book)),
        )

    def ensure_issue(self, issue: str = DEFAULT_ISSUE, *, pages: int = 24,
                      batches: int = 4, actor: str = "seed") -> dict[str, Any]:
        """载入（或首次建立）某报期的 48 帧目录，当前线上版次记为 1。"""
        issue = text(issue, "issue", 40)
        with self._transaction(write=True) as db:
            book = self._load_book(db, issue)
            created = book is None
            if created:
                frames = build_catalog(issue, pages=pages, batches=batches)
                snapshot = [asdict(frame) for frame in frames]
                book = {
                    "issue": issue,
                    "frames": snapshot,
                    "published": [dict(row) for row in snapshot],
                    "version": 1,
                    "proofs": {},
                    "draft_changes": [],
                    "generations": [{
                        "version": 1, "receipt_no": None, "actor": actor,
                        "digest": catalog_digest(frames), "reason": "initial-catalog",
                    }],
                }
                self._save_book(db, book)
                db.execute("INSERT OR IGNORE INTO flight_meta(key,value) VALUES('active_issue',?)",
                           (issue,))
            return {"issue": issue, "created": created, "version": book["version"],
                    "frames": len(book["frames"]),
                    "draft_changes": len(book["draft_changes"])}

    def list_issues(self) -> list[dict[str, Any]]:
        with self._transaction() as db:
            active = db.execute("SELECT value FROM flight_meta WHERE key='active_issue'").fetchone()
            rows = db.execute("SELECT issue,state,updated FROM flight_state ORDER BY issue").fetchall()
            result = []
            for row in rows:
                book = load(row["state"])
                result.append({
                    "issue": row["issue"], "updated": row["updated"],
                    "version": book["version"], "frames": len(book["frames"]),
                    "published_frames": len(book["published"] or []),
                    "draft_changes": len(book["draft_changes"]),
                    "verified_proofs": sum(1 for p in book["proofs"].values()
                                           if p.get("status") == "verified"),
                    "invalid_proofs": sum(1 for p in book["proofs"].values()
                                          if p.get("status") == "invalid"),
                    "active": active is not None and active["value"] == row["issue"],
                })
            return result

    def set_active_issue(self, issue: str) -> dict[str, Any]:
        issue = text(issue, "issue", 40)
        with self._transaction(write=True) as db:
            if self._load_book(db, issue) is None:
                raise Missing(f"报期 {issue} 尚未建目录")
            db.execute(
                "INSERT INTO flight_meta(key,value) VALUES('active_issue',?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (issue,))
        return {"active_issue": issue}

    def active_issue(self) -> str | None:
        with self._transaction() as db:
            row = db.execute("SELECT value FROM flight_meta WHERE key='active_issue'").fetchone()
            return row["value"] if row else None

    # -- 帧读取（线上快照） -------------------------------------------------

    def live_frames(self, issue: str) -> list[FlightFrame]:
        with self._transaction() as db:
            book = self._load_book(db, text(issue, "issue", 40))
        if book is None:
            raise Missing(f"报期 {issue} 尚未建目录")
        return _frames_from_dicts(book["published"] or book["frames"])

    def head_frames(self, issue: str) -> list[FlightFrame]:
        with self._transaction() as db:
            book = self._load_book(db, text(issue, "issue", 40))
        if book is None:
            raise Missing(f"报期 {issue} 尚未建目录")
        return _frames_from_dicts(book["frames"])

    def book_snapshot(self, issue: str) -> dict[str, Any]:
        with self._transaction() as db:
            book = self._load_book(db, text(issue, "issue", 40))
        if book is None:
            raise Missing(f"报期 {issue} 尚未建目录")
        return book

    # -- 草稿改题（别期未核的改题留草稿） ----------------------------------

    def stage_title_change(self, issue: str, change: dict[str, Any], *,
                           actor: str = "editor") -> dict[str, Any]:
        issue = text(issue, "issue", 40)
        if not isinstance(change, dict):
            raise BusinessError("改题必须是对象")
        page = change.get("page", change.get("版面"))
        variant = change.get("variant") or change.get("edition_variant")
        if change.get("edition") in ("flight-regular", "regular"):
            variant = "regular"
        elif change.get("edition") in ("flight-supplement", "supplement"):
            variant = "supplement"
        if type(page) is not int or not 1 <= page <= 24:
            raise BusinessError("改题版面必须是 1–24 的整数")
        if variant not in ("regular", "supplement"):
            raise BusinessError("改题必须指定 variant=regular(正刊) 或 supplement(增刊)")
        new_title = change.get("new_title", change.get("newTitle", change.get("题名")))
        new_title = text(new_title, "新题名", 120)
        change_id = change.get("change_id") or change.get("id") or f"CHG-{issue}-P{page:02d}-{variant}"
        change_id = text(change_id, "change_id", 96)
        with self._transaction(write=True) as db:
            book = self._load_book(db, issue)
            if book is None:
                book = self._new_book(issue)
            target = next((row for row in book["frames"]
                           if row["page"] == page and row["variant"] == variant), None)
            if target is None:
                raise Missing(f"{issue} 第{page}版没有{variant}底片")
            old_title = target["catalog_title"]
            record = {"change_id": change_id, "page": page, "variant": variant,
                      "edition_label": "正刊" if variant == "regular" else "增刊",
                      "old_title": old_title, "new_title": new_title, "actor": actor}
            if old_title == new_title:
                return {"issue": issue, "change": record, "status": "unchanged",
                        "draft_changes": len(book["draft_changes"])}
            if any(c["change_id"] == change_id for c in book["draft_changes"]):
                raise Conflict(f"改题号 {change_id} 已在草稿中")
            target["catalog_title"] = new_title
            book["draft_changes"].append(record)
            self._save_book(db, book)
        return {"issue": issue, "change": record, "status": "draft",
                "draft_changes": len(book["draft_changes"]),
                "note": "改题已留在草稿；未换版前线上查题仍用旧目录。"}

    def _new_book(self, issue: str) -> dict[str, Any]:
        frames = build_catalog(issue)
        snapshot = [asdict(frame) for frame in frames]
        return {"issue": issue, "frames": snapshot, "published": [dict(r) for r in snapshot],
                "version": 1, "proofs": {}, "draft_changes": [],
                "generations": [{"version": 1, "receipt_no": None, "actor": "seed",
                                  "digest": catalog_digest(frames), "reason": "initial-catalog"}]}

    # -- 校样核对与题名绑定 -------------------------------------------------

    def verify_issue(self, issue: str = DEFAULT_ISSUE, *, workers: int = 4) -> dict[str, Any]:
        """对线上目录并发核对 48 张校样，并把核对结果绑定到当前目录摘要。"""
        issue = text(issue, "issue", 40)
        with self._transaction() as db:
            book = self._load_book(db, issue)
            if book is None:
                book = self._new_book(issue)
                self._save_book(db, book)
            published = _frames_from_dicts(book["published"] or book["frames"])
            digest = catalog_digest(published)
        proofs = build_proofs(published, issue)
        report = verify_proof_set(proofs, build_index(published), workers=workers)
        checked_at = _now()
        with self._transaction(write=True) as db:
            book = self._load_book(db, issue) or book
            for result in report["results"]:
                book["proofs"][result["proof_id"]] = {
                    "status": "verified" if result["ok"] else "failed",
                    "binding_digest": digest,
                    "frame_id": result.get("frame_id"),
                    "reel": result.get("reel"),
                    "title_match": result.get("title_match"),
                    "checked_at": checked_at,
                    "reason": result.get("reason"),
                }
            book["proof_binding_digest"] = digest
            self._save_book(db, book)
        return {k: v for k, v in report.items() if k != "results"} | {
            "issue": issue, "binding_digest": digest, "checked_at": checked_at,
            "proofs": report["results"],
        }

    # -- 换目录：回执幂等、按报期单独换版 ----------------------------------

    def publish_drafts(self, issue: str, receipt_no: str, *, actor: str = "publisher") -> dict[str, Any]:
        """把某一期的草稿改题单独换成线上新版目录，并出具（可幂等重放的）回执。

        * 同号回执 + 同内容重试：原样返回首次回执，不新增版次；
        * 同号回执 + 不同内容：Conflict；
        * 新回执且目录确有变化：该期 version+1，旧校样因题名摘要变化全部失效；
        * 草稿为空（目录无变化）：不新增版次。
        """
        issue = text(issue, "issue", 40)
        receipt_no = text(receipt_no, "receipt_no", 96)
        with self._transaction(write=True) as db:
            existing = db.execute("SELECT * FROM flight_receipts WHERE receipt_no=?",
                                  (receipt_no,)).fetchone()
            book = self._load_book(db, issue)
            if book is None:
                book = self._new_book(issue)
            head = _frames_from_dicts(book["frames"])
            fingerprint = digest({"issue": issue, "receipt_no": receipt_no,
                                   "catalog": [[f.frame_id, f.catalog_title] for f in head]})
            if existing is not None:
                if existing["fingerprint"] != fingerprint or existing["issue"] != issue:
                    raise Conflict("换目录回执号已用于不同内容，同号重试必须携带相同换目录内容",
                                   details={"receipt_no": receipt_no,
                                            "previous_issue": existing["issue"]})
                return load(existing["response"])

            head_digest = catalog_digest(head)
            published = _frames_from_dicts(book["published"] or book["frames"])
            published_digest = catalog_digest(published)
            changed = head_digest != published_digest
            previous_version = book["version"]
            invalidated = 0
            if changed:
                for proof in book["proofs"].values():
                    if proof.get("status") == "verified" and proof.get("binding_digest") != head_digest:
                        proof["status"] = "invalid"
                        proof["invalidated_at"] = _now()
                        invalidated += 1
                new_version = previous_version + 1
                book["published"] = [asdict(f) for f in head]
                book["version"] = new_version
                book["proof_binding_digest"] = head_digest
                applied = len(book["draft_changes"])
                book["draft_changes"] = []
                book["generations"].append({
                    "version": new_version, "receipt_no": receipt_no, "actor": actor,
                    "digest": head_digest, "reason": "catalog-swap", "applied_changes": applied,
                    "invalidated_proofs": invalidated, "at": _now(),
                })
                response = {
                    "issue": issue, "receipt_no": receipt_no, "version": new_version,
                    "created": True, "version_incremented": True,
                    "changed": True, "applied_draft_changes": applied,
                    "invalidated_old_proofs": invalidated,
                    "digest": head_digest, "actor": actor,
                    "message": "本期目录已单独换上；题名变化后旧校样已失效，需重新核校。",
                }
            else:
                response = {
                    "issue": issue, "receipt_no": receipt_no, "version": previous_version,
                    "created": True, "version_incremented": False,
                    "changed": False, "applied_draft_changes": 0,
                    "invalidated_old_proofs": 0, "digest": head_digest, "actor": actor,
                    "message": "目录内容无变化，不新增版次。",
                }
            db.execute(
                "INSERT INTO flight_receipts(receipt_no,issue,fingerprint,version,response) "
                "VALUES (?,?,?,?,?)",
                (receipt_no, issue, fingerprint, response["version"], dump(response)))
            self._save_book(db, book)
            return response

    def get_receipt(self, receipt_no: str) -> dict[str, Any]:
        receipt_no = text(receipt_no, "receipt_no", 96)
        with self._transaction() as db:
            row = db.execute("SELECT * FROM flight_receipts WHERE receipt_no=?",
                             (receipt_no,)).fetchone()
        if row is None:
            raise Missing(f"回执 {receipt_no} 不存在（可能尚未出具）")
        return {"receipt_no": row["receipt_no"], "issue": row["issue"],
                "version": row["version"], "fingerprint": row["fingerprint"],
                "created": row["created"], "response": load(row["response"])}

    def list_receipts(self, issue: str | None = None) -> list[dict[str, Any]]:
        with self._transaction() as db:
            if issue is None:
                rows = db.execute("SELECT receipt_no,issue,version,created FROM flight_receipts "
                                  "ORDER BY rowid").fetchall()
            else:
                rows = db.execute("SELECT receipt_no,issue,version,created FROM flight_receipts "
                                  "WHERE issue=? ORDER BY rowid", (text(issue, "issue", 40),)).fetchall()
            return [dict(row) for row in rows]

    # -- 查询与借阅签（读线上快照） ----------------------------------------

    def query(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise BusinessError("查询必须是 JSON 对象")
        issue = payload.get("issue") or payload.get("期") or self.active_issue() or DEFAULT_ISSUE
        title = payload.get("title") or payload.get("heading") or payload.get("题名")
        if title is None and isinstance(payload.get("query"), str):
            title = payload["query"]
        if not isinstance(title, str) or not title.strip():
            raise BusinessError("查询缺少 title/heading 题名")
        page = payload.get("page", payload.get("版面"))
        if page is not None and (type(page) is not int or not 1 <= page <= 24):
            raise BusinessError("版面必须是 1–24 的整数")
        frames = self.live_frames(issue)
        from app.domain.flight import query_titles
        return query_titles(title, frames, issue=issue, page=page,
                            edition=payload.get("edition"))

    def slip(self, payload: Any) -> dict[str, Any]:
        raw, page, issue, slip_id = _slip_fields(payload)
        frames = self.live_frames(issue)
        result = resolve_borrow_slip(
            {"raw": raw, "page": page, "issue": issue, "slip_id": slip_id}, frames)
        result["catalog_version"] = self.book_snapshot(issue)["version"]
        return result


def _slip_fields(payload: Any) -> tuple[str, int | None, str, str | None]:
    # 延迟复用领域层解析，保持单一解析规则。
    from app.domain.flight import parse_slip_request
    return parse_slip_request(payload)


def _now() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
