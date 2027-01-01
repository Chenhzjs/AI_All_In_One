"""Task-scoped routing metadata for the chat handoff map."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from aihub.collaboration import Collaboration


class FlowRoutes(unittest.TestCase):
    def setUp(self):
        data = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.relay = Collaboration(SimpleNamespace(root=data, task_chats=None), data)
        self.task = dict(id="T-0001", project="demo", created="today", title="Demo")

    @staticmethod
    def exchange(i):
        return dict(id=f"q{i:012x}", task="T-0001", born="today", project="demo",
                    sender=dict(id="a", agent="codex", binding="private", relay_link="private"),
                    recipient=dict(id="b", agent="codex", session="private", isolation_id="private"),
                    source="private", question="private", reply="private", from_handle="private",
                    status="delivered", detail="Reply delivered.", direction="reply",
                    created=i, updated=i+1, **{"from": "@lead", "to": "@reviewer"})

    def test_reply_keeps_original_member_ids_and_handles_after_rename(self):
        x = self.exchange(1)
        self.relay.items = [x]
        view = self.relay.view(dict(self.task, task_chat_labels={"a": "renamed"}))
        route, = view["exchanges"]
        self.assertEqual((route["sender_id"], route["recipient_id"]), ("a", "b"))
        self.assertEqual((route["sender_agent"], route["recipient_agent"]), ("codex", "codex"))
        self.assertEqual((route["from"], route["to"], route["direction"]), ("@lead", "@reviewer", "reply"))
        self.assertNotIn("private", str(view))
        self.assertNotIn("flow_exchanges", view)
        self.assertNotIn("sender_id", self.relay.handoffs([self.task])[0])

    def test_all_routes_without_detail_and_live_first_in_existing_controls(self):
        rows = [self.exchange(i) for i in range(30, 0, -1)]
        rows[-1].update(status="waiting", detail="Only the existing controls need this.")
        self.relay.items = rows
        view = self.relay.view(self.task)
        self.assertEqual(len(view["exchanges"]), 25)
        self.assertEqual(view["exchanges"][0]["id"], rows[-1]["id"])
        routes = view["flow_exchanges"]
        self.assertEqual([r["id"] for r in routes], [x["id"] for x in rows])
        for row in routes:
            self.assertEqual(set(row), {"id", "from", "to", "direction", "dismissed", "created", "updated",
                                        "status", "sender_id", "recipient_id", "sender_agent", "recipient_agent"})
        self.assertNotIn("private", str(routes))
        self.assertIn("detail", rows[-1])

    def test_no_cross_task_or_duplicate_routes_and_no_guess_for_legacy_members(self):
        old = self.exchange(1)
        old.pop("sender")
        old.pop("direction")
        old["recipient"] = {"agent": "agy"}
        self.relay.items = [dict(old, task="T-0002", to="@other"), old, dict(old, to="@duplicate"),
                            dict(self.exchange(2), born="yesterday"), dict(self.exchange(3), project="elsewhere")]
        row, = self.relay.view(self.task)["exchanges"]
        self.assertEqual((row["to"], row["direction"], row["recipient_agent"]), ("@reviewer", "reply", "agy"))
        self.assertFalse({"sender_id", "recipient_id", "sender_agent"} & row.keys())
        self.relay.items += [self.exchange(i) for i in range(4, 34)]
        self.assertEqual(self.relay.view(dict(self.task, context_sharing="off")),
                         {"exchanges": [], "claims": [], "conflicts": []})
