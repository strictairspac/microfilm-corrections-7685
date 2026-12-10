from unittest import TestCase

from app.domain.contracts import DEMOS, POLICY, Q, RECORDS
from app.domain.engine import evaluate
from app.domain.workflow import apply


class MicrofilmTests(TestCase):
    def run_event(self, *events, rows=RECORDS):
        return apply("apply_corrigenda", {"entries":list(events)}, rows, POLICY, {})

    def test_issue_and_edition_match(self):
        for q, expected in DEMOS:
            self.assertEqual(next(iter(evaluate(q, RECORDS, POLICY, {})["items"]), {}).get("id"), expected)

    def test_frame_neighbors_on_boundary(self):
        rows = [{**RECORDS[0], "frame":"R18-120"}]
        row = evaluate(Q, rows, POLICY, {})["items"][0]
        self.assertEqual(row["previous_frame"], "R18-119")
        self.assertIsNone(row["next_frame"])

    def test_damaged_frame_falls_back(self):
        rows = [{**RECORDS[0], "frame":"R18-121"}, *RECORDS[1:]]
        report = evaluate(Q, rows, POLICY, {})
        self.assertEqual((report["invalid_frames"],report["items"][0]["id"]),(1,"P-003B"))

    def test_frame_swap_allows_atomic_exchange(self):
        result = self.run_event({"id":"P-003", "sequence":13, "frame":"R18-053", "heading":"原帧"},
                                {"id":"P-004", "sequence":3, "frame":"R18-052", "heading":"次帧"})
        self.assertEqual([row["frame"] for row in result["changes"]], ["R18-053", "R18-052"])

    def test_single_correction_cannot_double_claim_frame(self):
        with self.assertRaisesRegex(ValueError, "physical frame"):
            self.run_event({"id":"P-003", "sequence":13, "frame":"R18-053", "heading":"原帧"})

    def test_withdrawal_replay_keeps_tombstone_and_other_copy(self):
        event = {"id":"P-003", "sequence":13, "withdraw":True,"reason":"double exposure"}
        new = self.run_event(event)["changes"][0]
        rows = [new, *RECORDS[1:]]
        self.assertEqual(self.run_event(event,rows=rows)["response"]["entries"][0]["result"],"replayed")
        self.assertEqual(evaluate(Q,rows,POLICY,{})["items"][0]["id"],"P-003B")
        prior = {"id":"P-003","sequence":12,"frame":"R18-052","heading":"原帧"}
        self.assertEqual(self.run_event(prior,rows=rows)["changes"],[])
        with self.assertRaisesRegex(ValueError,"new archive ID"):
            self.run_event({**prior,"sequence":14},rows=rows)

    def test_equal_sequences_conflict_entire_change_set(self):
        prior = {"id":"P-003","sequence":13,"frame":"R18-054","heading":"右页"}
        with self.assertRaisesRegex(ValueError,"inconsistent"):
            self.run_event(prior,{**prior,"frame":"R18-055"})
