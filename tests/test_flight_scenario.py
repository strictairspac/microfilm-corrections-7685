"""航班栏重录任务的验收测试。

覆盖任务叙述中的全部硬性约定：
1. 宽字“航班７”宽度归并仍取正刊帧，带圈“航班⑦”严格只认增刊帧；
2. 48 张原题校样查对数从 48 跌到 24 的演进，修复后恒为 48；
3. 借阅签“航班7（外圈不清）”给出今天唯一可执行的正刊卷，不待核、不多开；
4. 四人并发核 48 张校样，整套耗时 p95 ≤ 60ms；
5. 按期换目录：别期改题留草稿、本期单独换版、题名变旧校样失效、同号回执幂等；
6. 现有 CLI/HTTP 入口与主检索引擎端到端可用。
"""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Thread
import http.client
import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from app.access import Actor
from app.domain import flight as fl
from app.domain.contracts import FLIGHT_EXPECTED, FLIGHT_QUERIES, FLIGHT_RECORDS, POLICY
from app.domain.engine import evaluate
from app.errors import Conflict
from app.flight.desk import FlightDesk
from app.http_api import create_server
from app.service import CatalogService

ROOT = Path(__file__).resolve().parents[1]
VIEW_TOKEN = "flight-fixture-viewer-token-0001"
EDIT_TOKEN = "flight-fixture-editor-token-0002"
PUBLISH_TOKEN = "flight-fixture-publisher-token-0003"


class TitleNormalizationTests(unittest.TestCase):
    def test_width_fold_keeps_circled_digit_distinct(self):
        self.assertEqual(fl.fold_width("航班７"), "航班7")
        self.assertEqual(fl.fold_width("航班7"), "航班7")
        # 带圈数字不在全角 ASCII 宽度区，必须原样保留（NFKC 会错误折叠它）。
        self.assertEqual(fl.fold_width("航班⑦"), "航班⑦")
        self.assertNotEqual(fl.title_key("航班7"), fl.title_key("航班⑦"))
        self.assertEqual(fl.title_key("航班７"), fl.title_key("航班7"))

    def test_nfkc_is_the_trap_we_do_not_use(self):
        import unicodedata
        # 复现任务中的陷阱：NFKC 会把 ⑦ 也折成 7，导致两类题名串用。
        self.assertEqual(unicodedata.normalize("NFKC", "航班⑦"), "航班7")
        self.assertTrue(fl.title_matches("航班7", "航班７"))
        self.assertFalse(fl.title_matches("航班7", "航班⑦"))
        self.assertFalse(fl.title_matches("航班⑦", "航班７"))

    def test_parse_borrow_slip_annotation(self):
        parsed = fl.parse_slip_text("航班7（外圈不清）")
        self.assertEqual(parsed.base_title, "航班7")
        self.assertEqual(parsed.annotation, "外圈不清")
        self.assertTrue(parsed.circle_unclear)
        self.assertEqual(fl.parse_slip_text("航班7").base_title, "航班7")
        half = fl.parse_slip_text("航班⑦(圈痕模糊)")
        self.assertEqual(half.base_title, "航班⑦")
        self.assertTrue(half.circle_unclear)
        with self.assertRaises(ValueError):
            fl.parse_slip_text("（外圈不清）")


class CatalogAndProgressionTests(unittest.TestCase):
    def test_catalog_shape_24_pages_two_editions_four_batches(self):
        frames = fl.build_catalog()
        self.assertEqual(len(frames), 48)
        regular = [f for f in frames if f.variant == "regular"]
        supplement = [f for f in frames if f.variant == "supplement"]
        self.assertEqual(len(regular), 24)
        self.assertEqual(len(supplement), 24)
        self.assertEqual({f.page for f in frames}, set(range(1, 25)))
        # 正刊四批，每批 6 版；改录后题名全部为宽字。
        for batch in range(1, 5):
            group = [f for f in regular if f.batch == batch]
            self.assertEqual(len(group), 6)
            self.assertTrue(all(f.catalog_title == fl.WIDE_REGULAR_TITLE for f in group))
        # 增刊题名始终带圈。
        self.assertTrue(all(f.catalog_title == fl.SUPPLEMENT_TITLE for f in supplement))
        # 卷号稳定且同版两卷相邻：第 7 版正刊 R707 / 增刊 R807。
        by_page = {(f.page, f.variant): f for f in frames}
        self.assertEqual(by_page[(7, "regular")].reel, "R707")
        self.assertEqual(by_page[(7, "supplement")].reel, "R807")
        self.assertEqual(by_page[(7, "regular")].volume_no, 13)
        self.assertEqual(by_page[(7, "supplement")].volume_no, 14)

    def test_proofs_are_48_original_titles(self):
        proofs = fl.build_proofs()
        self.assertEqual(len(proofs), 48)
        self.assertEqual(sum(p.title == fl.REGULAR_TITLE for p in proofs), 24)
        self.assertEqual(sum(p.title == fl.SUPPLEMENT_TITLE for p in proofs), 24)
        for proof in proofs:
            self.assertEqual(proof.expected_frame_id,
                             f"FLT-{fl.DEFAULT_ISSUE.replace('-', '')}-P{proof.page:02d}-"
                             f"{'REG' if proof.variant == 'regular' else 'SUP'}")

    def test_naive_match_decays_48_to_24_but_fixed_stays_48(self):
        stages = fl.match_progression()
        self.assertEqual([s["batch_done"] for s in stages], [0, 1, 2, 3, 4])
        self.assertEqual([s["naive_matched"] for s in stages], [48, 42, 36, 30, 24])
        self.assertTrue(all(s["fixed_matched"] == 48 for s in stages))
        self.assertEqual(stages[-1]["naive_shortfall"], 24)


class TitleLookupRulesTests(unittest.TestCase):
    def test_plain_original_title_finds_only_regular_frames(self):
        report = fl.query_titles(fl.REGULAR_TITLE)
        self.assertEqual(report["count"], 24)
        self.assertEqual({i["variant"] for i in report["items"]}, {"regular"})
        self.assertTrue(all(i["catalog_title"] == fl.WIDE_REGULAR_TITLE for i in report["items"]))
        page7 = fl.query_titles(fl.REGULAR_TITLE, page=7)["items"]
        self.assertEqual([i["reel"] for i in page7], ["R707"])
        self.assertEqual(page7[0]["title_match"], "width_fold")

    def test_circled_original_title_recognizes_only_supplement_frames(self):
        report = fl.query_titles(fl.SUPPLEMENT_TITLE)
        self.assertEqual(report["count"], 24)
        self.assertEqual({i["variant"] for i in report["items"]}, {"supplement"})
        page7 = fl.query_titles(fl.SUPPLEMENT_TITLE, page=7)["items"]
        self.assertEqual([i["reel"] for i in page7], ["R807"])
        self.assertEqual(page7[0]["title_match"], "exact")

    def test_shared_engine_evaluate_serves_flight_queries(self):
        for query, expected_id in zip(FLIGHT_QUERIES, FLIGHT_EXPECTED):
            with self.subTest(query=query["heading"], edition=query["edition"]):
                result = evaluate(query, FLIGHT_RECORDS, POLICY, {})
                self.assertEqual(result["items"][0]["id"], expected_id)
        # 交叉串题必须查空：带圈原题放到正刊版位、裸 7 放到增刊版位。
        cross_regular = evaluate({**FLIGHT_QUERIES[0], "edition": "flight-supplement"},
                                 FLIGHT_RECORDS, POLICY, {})
        self.assertEqual(cross_regular["items"], [])
        cross_supplement = evaluate({**FLIGHT_QUERIES[1], "edition": "flight-regular"},
                                    FLIGHT_RECORDS, POLICY, {})
        self.assertEqual(cross_supplement["items"], [])


class ConcurrentVerificationPerformanceTests(unittest.TestCase):
    def test_all_48_proofs_verified_by_four_workers(self):
        report = fl.verify_all(workers=4)
        self.assertEqual((report["total"], report["passed"], report["failed"]), (48, 48, 0))
        self.assertEqual((report["regular_total"], report["regular_passed"]), (24, 24))
        self.assertEqual((report["supplement_total"], report["supplement_passed"]), (24, 24))
        self.assertTrue(all(r["ok"] for r in report["results"]))

    def test_four_people_partition_same_issue_within_60ms(self):
        frames = fl.build_catalog()
        proofs = fl.build_proofs(frames)
        index = fl.build_index(frames)
        chunks = [proofs[i::4] for i in range(4)]
        self.assertEqual(sorted(len(chunk) for chunk in chunks), [12, 12, 12, 12])
        gate = Barrier(4)

        def worker(chunk):
            gate.wait(timeout=5)
            return [fl.verify_proof(index, proof) for proof in chunk]

        started = time.perf_counter()
        with ThreadPoolExecutor(max_workers=4) as pool:
            parts = list(pool.map(worker, chunks))
        elapsed_ms = (time.perf_counter() - started) * 1000
        results = [result for part in parts for result in part]
        self.assertEqual(len(results), 48)
        self.assertTrue(all(result["ok"] for result in results))
        self.assertLess(elapsed_ms, 60.0, f"整套核对耗时 {elapsed_ms:.2f}ms 超过 60ms")

    def test_p95_of_whole_set_is_at_most_60ms(self):
        stats = fl.measure_set_latency(rounds=201, workers=4)
        self.assertEqual(stats["proofs"], 48)
        self.assertLessEqual(stats["p95_ms"], 60.0,
                             f"p95={stats['p95_ms']}ms max={stats['max_ms']}ms")
        self.assertTrue(stats["within_limit"])


class BorrowSlipDecisionTests(unittest.TestCase):
    def setUp(self):
        self.slip = {"slip_id": "J-20261210-P07", "issue": fl.DEFAULT_ISSUE, "page": 7,
                     "raw": "航班7（外圈不清）"}

    def test_slip_resolves_to_exactly_one_regular_volume_today(self):
        plan = fl.resolve_borrow_slip(self.slip)
        self.assertEqual(plan["status"], fl.READY_STATUS)
        self.assertEqual(plan["decision"], "pull")
        self.assertFalse(plan["defer"])
        self.assertFalse(plan["pending"])
        self.assertEqual(plan["volumes"], ["R707"])
        self.assertEqual(plan["volume_count"], 1)
        self.assertEqual([item["edition_label"] for item in plan["pull"]], ["正刊"])
        self.assertEqual(plan["pull"][0]["title_match"], "width_fold")
        # 同版增刊卷在备选里显式列出，但今天不调。
        alternatives = plan["alternatives_not_pulled"]
        self.assertEqual([a["reel"] for a in alternatives], ["R807"])
        self.assertNotIn("R807", plan["volumes"])
        self.assertTrue(plan["circle_unclear"])
        self.assertEqual(plan["circle_authentication"]["verifiable_after"], "tonight")
        self.assertFalse(plan["circle_authentication"]["blocks_today"])
        self.assertTrue(any("外圈不清" in warning for warning in plan["warnings"]))
        self.assertIn("R707", plan["action_hint"])

    def test_slip_accepts_plain_raw_string(self):
        plan = fl.resolve_borrow_slip("航班7（外圈不清）")
        self.assertTrue(plan["circle_unclear"])
        # 未注版面时按期返回 24 个正刊卷，绝不混入增刊。
        self.assertEqual(len(plan["volumes"]), 24)
        self.assertEqual(set(plan["volumes"]), {f"R7{p:02d}" for p in range(1, 25)})

    def test_circled_slip_text_goes_to_supplement_only(self):
        plan = fl.resolve_borrow_slip({"page": 7, "raw": "航班⑦"})
        self.assertEqual(plan["volumes"], ["R807"])
        self.assertEqual(plan["pull"][0]["edition_label"], "增刊")


class FlightDeskGovernanceTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory(prefix="flight-desk-test-")
        self.addCleanup(self.folder.cleanup)
        self.db_path = str(Path(self.folder.name) / "flight.sqlite3")
        self.desk = FlightDesk(self.db_path)

    def tearDown(self):
        self.desk.close()

    def test_draft_isolation_per_issue_and_invalidation_and_receipt_idempotency(self):
        issue_a = fl.DEFAULT_ISSUE
        issue_b = "2026-12-11"
        self.desk.ensure_issue(issue_a)
        self.desk.ensure_issue(issue_b)

        checked = self.desk.verify_issue(issue_a, workers=4)
        self.assertEqual(checked["passed"], 48)
        binding = checked["binding_digest"]
        self.assertEqual(sum(p["status"] == "verified" for p in self.desk.book_snapshot(issue_a)["proofs"].values()), 48)

        # 别期改题只进草稿：B 期线上题名与版次不变。
        stage_b = self.desk.stage_title_change(
            issue_b, {"page": 3, "variant": "regular", "new_title": "航班７（早班）",
                      "change_id": "CHG-B-1"})
        self.assertEqual(stage_b["status"], "draft")
        b_live = next(f for f in self.desk.live_frames(issue_b) if f.page == 3 and f.variant == "regular")
        self.assertEqual(b_live.catalog_title, fl.WIDE_REGULAR_TITLE)
        self.assertEqual(self.desk.book_snapshot(issue_b)["version"], 1)

        # 本期题名变化并凭回执单独换版：版次 1 -> 2，48 张旧校样全部失效。
        self.desk.stage_title_change(
            issue_a, {"page": 1, "variant": "regular", "new_title": "航班７（首班）",
                      "change_id": "CHG-A-1"})
        receipt = "RCPT-20261210-A-001"
        first = self.desk.publish_drafts(issue_a, receipt, actor="publisher")
        self.assertEqual(first["version"], 2)
        self.assertTrue(first["version_incremented"])
        self.assertEqual(first["invalidated_old_proofs"], 48)
        book_a = self.desk.book_snapshot(issue_a)
        self.assertEqual(book_a["version"], 2)
        self.assertEqual(sum(p["status"] == "invalid" for p in book_a["proofs"].values()), 48)
        self.assertNotEqual(book_a["proof_binding_digest"], binding)

        # 回执丢失：同实例同号重试读回原回执，不新增版次。
        replay = self.desk.publish_drafts(issue_a, receipt)
        self.assertEqual(replay, first)
        self.assertEqual(self.desk.book_snapshot(issue_a)["version"], 2)
        self.assertEqual(len(self.desk.list_receipts(issue_a)), 1)

        # 重开工作台（模拟换进程/回执库重新挂载）后同号重试仍然幂等。
        self.desk.close()
        self.desk = FlightDesk(self.db_path)
        replay2 = self.desk.publish_drafts(issue_a, receipt)
        self.assertEqual(replay2, first)
        self.assertEqual(self.desk.book_snapshot(issue_a)["version"], 2)
        self.assertEqual(len(self.desk.list_receipts(issue_a)), 1)

        # 同号换内容必须冲突。
        self.desk.stage_title_change(
            issue_a, {"page": 2, "variant": "regular", "new_title": "航班７（二班）",
                      "change_id": "CHG-A-2"})
        with self.assertRaises(Conflict):
            self.desk.publish_drafts(issue_a, receipt)

        # 重新核校本期：新目录下 48 张再次全部查对（旧校样失效后重新核）。
        rechecked = self.desk.verify_issue(issue_a, workers=4)
        self.assertEqual(rechecked["passed"], 48)

        # 别期 B 的未核改题仍留在草稿、版次仍是 1、线上仍是旧宽字题名。
        book_b = self.desk.book_snapshot(issue_b)
        self.assertEqual(len(book_b["draft_changes"]), 1)
        self.assertEqual(book_b["version"], 1)
        b_live_again = next(f for f in self.desk.live_frames(issue_b) if f.page == 3 and f.variant == "regular")
        self.assertEqual(b_live_again.catalog_title, fl.WIDE_REGULAR_TITLE)

        # 借阅签经持久化工作台解析，今天仍只调 R707。
        plan = self.desk.slip({"page": 7, "raw": "航班7（外圈不清）"})
        self.assertEqual(plan["volumes"], ["R707"])
        self.assertEqual(plan["status"], "ready")

    def test_identical_publish_does_not_bump_version(self):
        self.desk.ensure_issue(fl.DEFAULT_ISSUE)
        response = self.desk.publish_drafts(fl.DEFAULT_ISSUE, "RCPT-NOOP-1")
        self.assertFalse(response["version_incremented"])
        self.assertEqual(response["version"], 1)
        self.assertEqual(self.desk.book_snapshot(fl.DEFAULT_ISSUE)["version"], 1)

    def test_active_issue_switch(self):
        self.desk.ensure_issue("2026-12-10")
        self.desk.ensure_issue("2026-12-11")
        self.assertEqual(self.desk.active_issue(), "2026-12-10")
        self.desk.set_active_issue("2026-12-11")
        self.assertEqual(self.desk.active_issue(), "2026-12-11")
        issues = {row["issue"]: row for row in self.desk.list_issues()}
        self.assertTrue(issues["2026-12-11"]["active"])
        self.assertFalse(issues["2026-12-10"]["active"])


class FlightCliTests(unittest.TestCase):
    def run_cli(self, *args, db=None, input_json=None):
        cmd = [sys.executable, "-m", "app"]
        if db is not None:
            cmd += ["--flight-db", str(db)]
        cmd += list(args)
        return subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True,
                               input=json.dumps(input_json) if input_json is not None else None,
                               timeout=30)

    def test_demo_command_reports_all_checks_passed(self):
        result = self.run_cli("flight", "demo")
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertTrue(report["all_checks_passed"], json.dumps(report["catalog_governance"], ensure_ascii=False))

    def test_slip_example_file_via_cli(self):
        with tempfile.TemporaryDirectory(prefix="flight-cli-") as folder:
            db = Path(folder) / "flight.sqlite3"
            result = self.run_cli("flight", "slip", str(ROOT / "examples/flight/slip.json"), db=db)
            self.assertEqual(result.returncode, 0, result.stderr)
            plan = json.loads(result.stdout)
            self.assertEqual(plan["status"], "ready")
            self.assertEqual(plan["volumes"], ["R707"])
            self.assertFalse(plan["defer"])

    def test_main_search_serves_flight_examples_after_seed(self):
        with tempfile.TemporaryDirectory(prefix="flight-search-cli-") as folder:
            catalog_db = Path(folder) / "catalog.sqlite3"
            seed = subprocess.run([sys.executable, "-m", "app", "--db", str(catalog_db), "seed"],
                                  cwd=str(ROOT), capture_output=True, text=True, timeout=30)
            self.assertEqual(seed.returncode, 0, seed.stderr)
            for example, expected in (("examples/flight/query-regular.json", "FLT-20261210-P07-REG"),
                                      ("examples/flight/query-supplement.json", "FLT-20261210-P07-SUP")):
                run = subprocess.run(
                    [sys.executable, "-m", "app", "--db", str(catalog_db),
                     "--actor", "demo-viewer", "--role", "viewer", "search",
                     str(ROOT / example)],
                    cwd=str(ROOT), capture_output=True, text=True, timeout=30)
                self.assertEqual(run.returncode, 0, run.stderr)
                body = json.loads(run.stdout)
                self.assertEqual(body["items"][0]["id"], expected)


class FlightHttpTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory(prefix="flight-http-")
        self.addCleanup(self.folder.cleanup)
        self.catalog = CatalogService(Path(self.folder.name) / "catalog.sqlite3")
        self.catalog.seed()
        tokens = {VIEW_TOKEN: Actor("flight-viewer", "viewer"),
                  EDIT_TOKEN: Actor("flight-editor", "editor"),
                  PUBLISH_TOKEN: Actor("flight-publisher", "publisher")}
        self.server = create_server(("127.0.0.1", 0), self.catalog, tokens)
        self.thread = Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self.thread.start()
        self.addCleanup(self.close_server)

    def close_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(2)

    def request(self, path, token=None, body=None):
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        client = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            client.request("POST", path, json.dumps(body or {}), headers)
            response = client.getresponse()
            return response.status, json.loads(response.read())
        finally:
            client.close()

    def test_viewer_slip_and_demo(self):
        status, plan = self.request("/v1/flight/slip", VIEW_TOKEN,
                                    {"page": 7, "raw": "航班7（外圈不清）"})
        self.assertEqual(status, 200)
        self.assertEqual(plan["volumes"], ["R707"])
        self.assertEqual(plan["status"], "ready")
        status, demo = self.request("/v1/flight/demo", VIEW_TOKEN, {})
        self.assertEqual(status, 200)
        self.assertTrue(demo["all_checks_passed"])

    def test_role_gates_verify_and_publish_flow(self):
        status, _ = self.request("/v1/flight/verify", VIEW_TOKEN, {"issue": fl.DEFAULT_ISSUE})
        self.assertEqual(status, 403)
        status, report = self.request("/v1/flight/verify", EDIT_TOKEN, {"issue": fl.DEFAULT_ISSUE})
        self.assertEqual(status, 200, report)
        self.assertEqual(report["passed"], 48)
        status, staged = self.request("/v1/flight/stage", EDIT_TOKEN, {
            "issue": fl.DEFAULT_ISSUE, "page": 9, "variant": "regular",
            "new_title": "航班７（加印）", "change_id": "CHG-HTTP-1"})
        self.assertEqual(status, 200, staged)
        status, denied = self.request("/v1/flight/publish", EDIT_TOKEN, {
            "issue": fl.DEFAULT_ISSUE, "receipt_no": "RCPT-HTTP-1"})
        self.assertEqual(status, 403)
        status, published = self.request("/v1/flight/publish", PUBLISH_TOKEN, {
            "issue": fl.DEFAULT_ISSUE, "receipt_no": "RCPT-HTTP-1"})
        self.assertEqual(status, 200, published)
        self.assertEqual(published["version"], 2)
        self.assertEqual(published["invalidated_old_proofs"], 48)
        # 同号重试幂等。
        status, replay = self.request("/v1/flight/publish", PUBLISH_TOKEN, {
            "issue": fl.DEFAULT_ISSUE, "receipt_no": "RCPT-HTTP-1"})
        self.assertEqual(status, 200)
        self.assertEqual(replay["version"], 2)


if __name__ == "__main__":
    unittest.main()
