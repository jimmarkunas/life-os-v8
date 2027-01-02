import importlib.util
import unittest
from pathlib import Path

PATH = Path(__file__).parents[1] / "gateway/files/lifeos/platform/job_receipts.py"
SPEC = importlib.util.spec_from_file_location("gateway_job_receipts", PATH)
job_receipts = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(job_receipts)


EXPECTED = {
    "task": "review-1",
    "ticket": "LOS8-24",
    "recipient": "vsc-cc2",
    "session": "session-1",
}


def receipt(state, event_id=None, **changes):
    return {
        **EXPECTED,
        "event_id": event_id or state.lower(),
        "state": state,
        "at": 100.0,
        **changes,
    }


def add(history, event):
    return job_receipts.apply(history, event, **{
        "task": EXPECTED["task"],
        "ticket": EXPECTED["ticket"],
        "recipient": EXPECTED["recipient"],
        "session": EXPECTED["session"],
    })


class JobReceipts(unittest.TestCase):
    def test_each_state_is_a_distinct_ordered_receipt(self):
        history = []
        for state in job_receipts.SEQUENCE:
            history, outcome = add(history, receipt(state))
            self.assertEqual(outcome, "accepted")
            self.assertEqual(job_receipts.state(history), state)
        self.assertEqual([one["state"] for one in history], list(job_receipts.SEQUENCE))

    def test_sent_alone_does_not_count_as_started(self):
        history, outcome = add([], receipt("SENT"))
        self.assertEqual((outcome, job_receipts.state(history)), ("accepted", "SENT"))

    def test_out_of_order_started_does_not_advance(self):
        history, _ = add([], receipt("SENT"))
        before = list(history)
        after, outcome = add(history, receipt("STARTED"))
        self.assertEqual((after, outcome), (before, "out_of_order"))

    def test_earlier_observation_time_does_not_advance(self):
        history, _ = add([], receipt("SENT", at=100.0))
        after, outcome = add(history, receipt("DELIVERED", at=99.0))
        self.assertEqual((after, outcome), (history, "out_of_order"))

    def test_wrong_task_ticket_recipient_or_session_does_not_advance(self):
        for field, value in (("task", "other-task"), ("ticket", "LOS8-25"),
                             ("recipient", "vsc-cc1"), ("session", "other-session")):
            with self.subTest(field=field):
                history, outcome = add([], receipt("SENT", **{field: value}))
                self.assertEqual((history, outcome), ([], "wrong_identity"))

    def test_exact_duplicate_is_idempotent_but_reused_id_is_rejected(self):
        event = receipt("SENT", "event-1")
        history, outcome = add([], event)
        self.assertEqual(outcome, "accepted")
        duplicate, outcome = add(history, dict(event))
        self.assertEqual((duplicate, outcome), (history, "duplicate"))
        changed, outcome = add(history, receipt("DELIVERED", "event-1"))
        self.assertEqual((changed, outcome), (history, "event_id_conflict"))

    def test_same_state_with_a_new_event_id_is_not_a_second_advance(self):
        history, _ = add([], receipt("SENT", "event-1"))
        after, outcome = add(history, receipt("SENT", "event-2"))
        self.assertEqual((after, outcome), (history, "out_of_order"))

    def test_failed_is_terminal_after_a_dispatch_receipt(self):
        history, _ = add([], receipt("SENT"))
        history, outcome = add(history, receipt("FAILED"))
        self.assertEqual((outcome, job_receipts.state(history)), ("accepted", "FAILED"))
        after, outcome = add(history, receipt("DELIVERED"))
        self.assertEqual((after, outcome), (history, "out_of_order"))

    def test_failed_cannot_precede_sent_or_follow_completion(self):
        self.assertEqual(add([], receipt("FAILED"))[1], "out_of_order")
        history = [receipt(state) for state in job_receipts.SEQUENCE]
        after, outcome = add(history, receipt("FAILED", "after-completion"))
        self.assertEqual((after, outcome), (history, "out_of_order"))

    def test_corrupt_history_is_not_used_to_advance(self):
        history = [receipt("SENT"), receipt("STARTED")]
        after, outcome = add(history, receipt("COMPLETED"))
        self.assertEqual((after, outcome), (history, "invalid_history"))

    def test_malformed_receipt_is_rejected(self):
        for changes in ({"state": "UNKNOWN"}, {"at": float("nan")}, {"at": True},
                        {"event_id": ""}, {"event_id": "event\ntext"}):
            with self.subTest(changes=changes):
                event = receipt("SENT")
                event.update(changes)
                history, outcome = add([], event)
                self.assertEqual((history, outcome), ([], "invalid_receipt"))

if __name__ == "__main__":
    unittest.main()
