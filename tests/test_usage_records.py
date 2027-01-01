"""Synthetic usage metadata. The dashboard must never surface transcript text."""
import json
import tempfile
import unittest
from pathlib import Path

from aihub.usage_records import parse_usage


def codex(key="one", model="example-1", **extra):
    usage = dict(input_tokens=100, cached_input_tokens=90, output_tokens=7,
                 reasoning_output_tokens=4, cache_write_input_tokens=2)
    usage.update(extra)
    return dict(type="token_usage_record", timestamp="2026-02-01T01:00:00+01:00",
                payload=dict(response_id=key, model=model, usage=usage,
                             turn_token_usage={"input_tokens": 800}, thread_token_usage={"input_tokens": 900}))


def snapshot(total, **extra):
    last = dict(input_tokens=100, cached_input_tokens=90, output_tokens=7)
    last.update(extra)
    return dict(type="event_msg", timestamp="2026-02-01T00:00:01Z",
                payload=dict(type="token_count", info=dict(last_token_usage=last,
                                                          total_token_usage={"total_tokens": total})))


def claude(key="a", **extra):
    usage = dict(input_tokens=5, cache_creation_input_tokens=10, cache_read_input_tokens=80, output_tokens=2)
    usage.update(extra)
    return dict(type="assistant", timestamp="2026-02-01T00:00:02Z",
                message=dict(id=key, model="claude-example[1m]", usage=usage, content="test text"))


def agy(index, **extra):
    step = dict(type="PLANNER_RESPONSE", source="MODEL", step_index=index, status="DONE",
                created_at="2026-02-01T00:00:03Z", model="gemini-example", input_tokens=5,
                cache_read_tokens=95, output_tokens=12, content="test text", thinking="excluded")
    step.update(extra)
    return step


class UsageRecords(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "test.jsonl"

    def read(self, agent, *events):
        with self.path.open("wb") as out:
            for event in events:
                out.write(json.dumps(event).encode() + b"\n")
            out.write(b"bad line\n{")
        return parse_usage(self.path, agent)

    def test_codex_uses_response_records_instead_of_mirrored_snapshots(self):
        rows = self.read("codex", codex(), snapshot(107), snapshot(107), codex(),
                         codex("two", output_tokens=9), snapshot(107, input_tokens=0, output_tokens=0))
        self.assertEqual(rows, [
            dict(ts=1769904000, model="example-1", input=100, cached=90, output=7),
            dict(ts=1769904000, model="example-1", input=100, cached=90, output=9),
        ])

    def test_codex_legacy_repeated_totals_and_changed_model(self):
        context = {"type": "turn_context", "payload": {"model": "example-2"}}
        rows = self.read("codex_desktop", snapshot(10007), snapshot(10007), context,
                         snapshot(10114), snapshot(10221, cached_input_tokens=0))
        self.assertEqual([r["model"] for r in rows], ["", "example-2", "example-2"])
        self.assertEqual([r["input"] for r in rows], [100, 100, 100])
        self.assertEqual([r["cached"] for r in rows], [90, 90, 0])

    def test_claude_shared_message_or_request_id_counted_once(self):
        rows = self.read("claude", claude(), claude(), dict(claude("b"), requestId="r"),
                         dict(claude("c", output_tokens=6), requestId="r"),
                         dict(claude("d"), type="user"))
        self.assertEqual(rows, [
            dict(ts=1769904002, model="claude-example[1m]", input=95, cached=80, output=2),
            dict(ts=1769904002, model="claude-example[1m]", input=95, cached=80, output=6),
        ])

    def test_gemini_separate_cache_and_replaced_steps(self):
        summary = agy(8, type="CHECKPOINT", source="SYSTEM", input_tokens=12)
        del summary["model"]
        rows = self.read("agy", agy(2), agy(2, output_tokens=4), agy(3), agy(3, type="USER_INPUT"),
                         agy(4, status="STREAMING"), agy(5, type="GENERIC"), agy(6, source="SYSTEM"),
                         agy(7, type="CHECKPOINT"), summary, agy(-1))
        self.assertEqual(rows, [
            dict(ts=1769904003, model="gemini-example", input=100, cached=95, output=4),
            dict(ts=1769904003, model="", input=107, cached=95, output=12),
        ])

    def test_unknown_cache_and_output_are_not_zero(self):
        row = codex()
        row["payload"]["usage"] = {"input_tokens": 50}
        self.assertEqual(self.read("codex", row), [
            dict(ts=1769904000, model="example-1", input=50, cached=None, output=None)
        ])

    def test_invalid_counts_and_untrusted_fields_are_discarded(self):
        self.assertFalse(self.read("codex", None, {}, [], codex(input_tokens="100"), codex(output_tokens=False),
                                   codex(cached_input_tokens=[]), codex(cached_input_tokens=101), codex(input_tokens=-1),
                                   codex(input_tokens=2**53), dict(codex(), timestamp="invalid")))
        self.assertFalse(self.read("claude", claude(cache_creation_input_tokens=-2),
                                   claude(cache_read_input_tokens=0, input_tokens=0,
                                          cache_creation_input_tokens=0, output_tokens=0)))
        self.assertFalse(self.read("agy", agy(1, cache_read_tokens=-1), agy(True), agy(3, output_tokens={})))
        examples = ["folder/file", "key=value", "Bearer sample", "a" * 32, "key-token", "https://invalid",
                    "html<tag>", "x\nmodel", "sample@example.invalid", ["bad"]]
        rows = self.read("agy", *(agy(i, model=m) for i, m in enumerate(examples)))
        self.assertEqual([r["model"] for r in rows], [""] * len(examples))
        self.assertNotIn("test text", str(rows))

    def test_symlink_is_not_followed(self):
        self.read("codex", codex())
        link = self.path.with_suffix(".link")
        link.symlink_to(self.path)
        with self.assertRaises(OSError):
            parse_usage(link, "codex")
