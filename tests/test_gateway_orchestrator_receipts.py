"""Receipt persistence through the real gateway dispatch record and reply path."""

import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).parents[1]
PLATFORM = ROOT / "gateway/files/lifeos/platform"


def load_orchestrator():
    names = ("lifeos", "lifeos.platform", "lifeos.platform.inbox", "lifeos.platform.jira")
    fake = {name: types.ModuleType(name) for name in names}
    helper_spec = importlib.util.spec_from_file_location("gateway_receipt_helper", PLATFORM / "job_receipts.py")
    helper = importlib.util.module_from_spec(helper_spec)
    helper_spec.loader.exec_module(helper)
    fake["lifeos.platform"].agent_start = types.SimpleNamespace()
    fake["lifeos.platform"].ct_stamp = types.SimpleNamespace()
    fake["lifeos.platform"].job_receipts = helper
    fake["lifeos.platform"].native_first = types.SimpleNamespace()
    fake["lifeos.platform.inbox"].inbox_send = None
    fake["lifeos.platform.jira"].ticket_check = None
    spec = importlib.util.spec_from_file_location("gateway_orchestrator_receipts", PLATFORM / "orchestrator.py")
    module = importlib.util.module_from_spec(spec)
    with mock.patch.dict(sys.modules, fake):
        spec.loader.exec_module(module)
    return module


orchestrator = load_orchestrator()


class GatewayReceiptWiring(unittest.TestCase):
    def test_dispatch_persists_exact_live_row_in_existing_seen_record(self):
        seen = {}
        session = {"agent": "vsc-cc2", "ticket": "LOS8-24", "key": "review-1",
                   "id": "7", "screen": "working"}
        state = {"mac": types.SimpleNamespace(sessions=lambda: {"sessions": [session]})}
        out = {"agent": "vsc-cc2", "ticket": "LOS8-24", "state": "started"}
        record = orchestrator._remember_dispatch(seen, "review-1", "LOS8-24", "vsc-cc2", out, state)
        self.assertIs(record, seen["review-1"])
        self.assertEqual([one["state"] for one in record["receipts"]],
                         ["SENT", "DELIVERED", "ACKNOWLEDGED", "STARTED"])

    def test_dispatch_record_receipts_require_exact_session_and_replies_advance_it(self):
        record = {"ticket": "LOS8-24", "agent": "vsc-cc2"}
        session = {"agent": "vsc-cc2", "ticket": "LOS8-24", "key": "review-1",
                   "id": "session-1", "screen": "working"}
        self.assertTrue(orchestrator._append_job_receipts(record, "review-1", session, "working"))
        self.assertEqual([one["state"] for one in record["receipts"]],
                         ["SENT", "DELIVERED", "ACKNOWLEDGED", "STARTED"])
        before = list(record["receipts"])
        self.assertFalse(orchestrator._append_job_receipts(record, "review-1", {**session, "key": "other"}, "replied"))
        self.assertEqual(record["receipts"], before)
        self.assertTrue(orchestrator._append_job_receipts(record, "review-1", session, "replied"))
        self.assertEqual(record["job_state"], "COMPLETED")

    def test_agent_reply_updates_the_existing_dispatch_record(self):
        mac = mock.Mock()
        mac.reply.return_value = {
            "state": "replied", "agent": "vsc-cc2", "ticket": "LOS8-24",
            "key": "review-1", "id": "7", "text": "Done", "at": "now",
        }
        record = {"ticket": "LOS8-24", "agent": "vsc-cc2"}
        state = {"mac": mac, "seen": {"review-1": record}}
        args = {"agent": "vsc-cc2", "dispatch_key": "review-1", "window": "7", "wait_seconds": 0}
        answer = orchestrator._reply(args, state)
        self.assertEqual(answer["state"], "replied")
        self.assertEqual(record["job_state"], "COMPLETED")
        self.assertEqual([one["state"] for one in answer["receipts"]],
                         ["SENT", "DELIVERED", "ACKNOWLEDGED", "STARTED", "COMPLETED"])

    def reply(self, record, request_agent="vsc-cc2", session_agent=None, **said):
        session_agent = session_agent or request_agent
        mac = mock.Mock()
        mac.reply.return_value = {"state": "replied", "agent": session_agent, "ticket": "LOS8-24",
                                  "key": "review-1", "id": "7", "text": "Done", "at": "now", **said}
        state = {"mac": mac, "seen": {"review-1": record} if record is not None else {}}
        args = {"agent": request_agent, "dispatch_key": "review-1", "window": "7", "wait_seconds": 0}
        return orchestrator._reply(args, state)

    def test_agent_reply_wrong_session_does_not_advance_record(self):
        for said in ("replied", "working"):
            record = {"ticket": "LOS8-24", "agent": "vsc-cc2"}
            answer = self.reply(record, state=said, key="other-key")
            self.assertEqual((answer["state"], answer["reason"]), ("refused", "receipt_unconfirmed"), said)
            self.assertNotIn("text", answer)
            self.assertNotIn("receipts", answer)
            self.assertNotIn("receipts", record)

    def test_agent_reply_the_reducer_rejects_is_refused_not_replied(self):
        record = {"ticket": "LOS8-24", "agent": "vsc-cc2"}
        session = {"agent": "vsc-cc2", "ticket": "LOS8-24", "key": "review-1", "id": "7", "screen": "working"}
        self.assertTrue(orchestrator._append_job_receipts(record, "review-1", session, "working"))
        self.assertTrue(orchestrator._append_job_receipts(record, "review-1", session, "failed_x"))
        self.assertEqual(record["job_state"], "FAILED")
        for said in ("replied", "working"):  # a finished-and-failed dispatch cannot be answered or still working
            answer = self.reply(record, state=said)
            self.assertEqual((answer["state"], answer["reason"]), ("refused", "receipt_unconfirmed"), said)
            self.assertNotIn("text", answer)
        self.assertEqual(record["job_state"], "FAILED")

    def test_agent_reply_without_a_dispatch_record_or_another_ticket_is_refused(self):
        self.assertEqual(self.reply(None)["reason"], "receipt_unconfirmed")
        self.assertEqual(self.reply({"ticket": "LOS8-99", "agent": "vsc-cc2"})["reason"], "receipt_unconfirmed")

    def test_agent_reply_from_wrong_dispatch_recipient_is_refused(self):
        record = {"ticket": "LOS8-24", "agent": "vsc-cc2"}  # receiptless named dispatch
        answer = self.reply(record, request_agent="vsc-cc3", session_agent="vsc-cc3")
        self.assertEqual((answer["state"], answer["reason"]), ("refused", "receipt_mismatch"))
        self.assertNotIn("text", answer)
        self.assertNotIn("receipts", answer)
        self.assertNotIn("receipts", record)

    def test_agent_reply_no_reply_yet_and_a_failed_dispatch_still_pass_through(self):
        record = {"ticket": "LOS8-24", "agent": "vsc-cc2"}
        self.assertEqual(self.reply(record, state="no_reply_yet")["state"], "no_reply_yet")
        self.assertEqual(self.reply(record, state="failed_ssh_timeout")["state"], "failed")


if __name__ == "__main__":
    unittest.main()
