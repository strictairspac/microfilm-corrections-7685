from app import deltas, feedback, inventory, journal, observability, policies, release_checks, releases
from app.access import Actor
from app.db import Store
from app.domain.flight import DEFAULT_ISSUE
from app.domain.contracts import (
    COMMANDS,
    DEMOS,
    FLIGHT_QUERIES,
    FLIGHT_RECORDS,
    OTHER_POLICY,
    POLICY,
    PROFILE,
    RECORDS,
)
from app.errors import BusinessError
from app.jsoncodec import integer, object_value
import platform
from pathlib import Path
from app.mutations import operate
from app.search import live_search


class CatalogService:
    def __init__(self, database):
        self.store = Store(database)
        self.store.initialize()

    def seed(self):
        with self.store.transaction(write=True) as db:
            current = releases.active(db)
            if current is not None:
                return {"created": False, **current}
            inventory.ingest(db, [{"id": row["id"], "sequence": 1, "record": row}
                                  for row in (*RECORDS, *FLIGHT_RECORDS)])
            revision = policies.stage(db, POLICY, "seed")["revision"]
            alternate = policies.stage(db, OTHER_POLICY, "seed")["revision"]
            release = releases.publish(db, revision, 0, "seed", "seed")
            journal.append(db, "seed", "seed", release["generation"], {"alternate_revision": alternate})
            return {"created": True, **release}

    def profile(self):
        return {**PROFILE, "operations": COMMANDS, "sample_queries": [item[0] for item in DEMOS],
                "flight_queries": FLIGHT_QUERIES}

    def status(self):
        mode = self.store.check()
        with self.store.transaction() as db:
            release = releases.active(db)
        return {"status": "ok", "python": platform.python_version(), "journal_mode": mode, "generation": release["generation"] if release else 0}

    def info(self, actor):
        actor.require("preview")
        with self.store.transaction() as db:
            return {"current": releases.active(db), "policies": policies.inventory(db),
                    "releases": releases.all_releases(db), "input_high_water": inventory.change_number(db)}

    def search(self, actor, query, observe=False):
        actor.require("search")
        if type(observe) is not bool:
            raise BusinessError("observe must be boolean")
        with self.store.transaction(write=observe) as db:
            result = live_search(db, query, actor)
            if observe:
                result["impression_id"] = feedback.expose(db, actor.name, result["generation"], result)
            return result

    def preview(self, actor, payload):
        actor.require("preview")
        with self.store.transaction() as db:
            return release_checks.preview(db, actor, payload)

    def deltas(self, actor, after=0, ceiling=None, limit=25):
        actor.require("preview")
        with self.store.transaction() as db:
            return deltas.changes_page(db, after, ceiling, limit)

    def events(self, actor, after=0):
        actor.require("audit")
        with self.store.transaction() as db:
            return journal.recent(db, after)

    def measurements(self, actor, generation):
        actor.require("audit")
        with self.store.transaction() as db:
            return observability.measurements(db, generation)

    def add_feedback(self, actor, payload):
        actor.require("feedback")
        with self.store.transaction(write=True) as db:
            return feedback.record(db, actor.name, payload)

    def edit(self, actor, action, body, key):
        actor.require("publish" if action in {"publish", "rollback"} else
                      "workflow" if action == "operate" else "edit")
        body = object_value(body)
        with self.store.transaction(write=True) as db:
            def apply():
                if action == "ingest":
                    output = inventory.ingest(db, body.get("events"))
                elif action == "stage":
                    output = policies.stage(db, body.get("policy"), actor.name)
                elif action == "publish":
                    output = release_checks.publish(db, actor, body)
                elif action == "rollback":
                    current = releases.require_generation(db, body.get("expected_generation"))
                    if current is None:
                        raise BusinessError("No publication to roll back")
                    output = releases.publish(db, current["revision"], current["generation"], actor.name,
                                              "rollback", integer(body.get("target_generation"), "target_generation", 1))
                elif action == "operate":
                    output = operate(db, actor, body.get("command"), body.get("payload", {}),
                                     body.get("expected_generation"))
                else:
                    raise BusinessError("Unknown change operation")
                current = releases.active(db)
                journal.append(db, actor.name, action, current["generation"] if current else None,
                               {"result": {name: item for name, item in output.items() if name != "response"}})
                return output
            return journal.once(db, actor.name, key, action, body, apply)

    def demo(self):
        self.seed()
        actor = Actor("demo-viewer", "viewer")
        examples = []
        for query, expected in DEMOS:
            result = self.search(actor, query)
            actual = result["items"][0]["id"] if result["items"] else None
            examples.append({"query": query, "expected": expected, "actual": actual,
                             "pass": actual == expected, "generation": result["generation"]})
        return {"project": PROFILE["title"], "examples": examples,
                "passed": sum(example["pass"] for example in examples)}

    def flight_db_path(self):
        import os
        return os.environ.get("FLIGHT_DB") or str(Path(self.store.path).with_name("flight.sqlite3"))

    def flight_command(self, actor, action, payload):
        """航班栏查题/核校/借阅签/按期换目录的统一服务入口（HTTP 与 CLI 共用）。"""
        from app.flight.demo import run_narrative_demo
        from app.flight.desk import FlightDesk

        read_actions = {"query", "slip", "catalog", "proofs", "issues", "receipts", "demo"}
        edit_actions = {"verify", "stage", "activate", "seed"}
        if action in read_actions:
            actor.require("search")
        elif action in edit_actions:
            actor.require("edit")
        elif action == "publish":
            actor.require("publish")
        else:
            raise BusinessError(f"Unknown flight action: {action}")
        payload = object_value(payload, "flight payload") if payload is not None else {}

        if action == "demo":
            return run_narrative_demo()

        desk = FlightDesk(self.flight_db_path())
        try:
            if action == "seed":
                return desk.ensure_issue(payload.get("issue", DEFAULT_ISSUE),
                                          actor=actor.name)
            if action == "issues":
                return {"issues": desk.list_issues(), "active_issue": desk.active_issue()}
            if action == "activate":
                return desk.set_active_issue(payload.get("issue", DEFAULT_ISSUE))
            if action == "catalog":
                issue = payload.get("issue", DEFAULT_ISSUE)
                desk.ensure_issue(issue)
                frames = desk.live_frames(issue)
                from app.domain.flight import frame_evidence
                return {"issue": issue, "count": len(frames),
                        "frames": [frame_evidence(frame, frame.catalog_title) for frame in frames]}
            if action == "proofs":
                issue = payload.get("issue", DEFAULT_ISSUE)
                desk.ensure_issue(issue)
                frames = desk.live_frames(issue)
                from app.domain.flight import build_proofs
                return {"issue": issue, "count": len(frames),
                        "proofs": [proof.to_dict() for proof in build_proofs(frames, issue)]}
            if action == "verify":
                issue = payload.get("issue", DEFAULT_ISSUE)
                desk.ensure_issue(issue)
                workers = payload.get("workers", 4)
                if type(workers) is not int or not 1 <= workers <= 16:
                    raise BusinessError("workers must be an integer from 1 through 16")
                return desk.verify_issue(issue, workers=workers)
            if action == "query":
                issue = payload.get("issue") or payload.get("期") or DEFAULT_ISSUE
                desk.ensure_issue(issue)
                return desk.query(payload)
            if action == "slip":
                issue = payload.get("issue") or payload.get("期") or DEFAULT_ISSUE
                desk.ensure_issue(issue)
                return desk.slip(payload)
            if action == "stage":
                issue = payload.get("issue") or payload.get("期") or DEFAULT_ISSUE
                change = payload.get("change") if isinstance(payload.get("change"), dict) else payload
                return desk.stage_title_change(issue, change, actor=actor.name)
            if action == "publish":
                issue = payload.get("issue") or payload.get("期") or DEFAULT_ISSUE
                receipt_no = payload.get("receipt_no") or payload.get("回执号")
                if not receipt_no:
                    raise BusinessError("publish 需要 receipt_no（换目录回执号）")
                return desk.publish_drafts(issue, str(receipt_no), actor=actor.name)
            if action == "receipts":
                return {"receipts": desk.list_receipts(payload.get("issue"))}
            raise BusinessError(f"Unknown flight action: {action}")
        finally:
            desk.close()
