import json
from pathlib import Path
import tempfile
import unittest

from src.harness.control_center.auto_run_api import _live_activity, _turn_log


class TurnLogCursorTests(unittest.TestCase):
    def test_cursor_reads_appended_events_and_waits_for_complete_line(self):
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / "request.jsonl"
            started = {"type": "item.started", "item": {"id": "same", "type": "command_execution", "command": "test"}}
            completed = {"type": "item.completed", "item": {"id": "same", "type": "command_execution", "exit_code": 0}}
            log.write_text(json.dumps(started) + "\n")
            position = {}
            first = _live_activity(log, "request", cursor=0, position=position)
            self.assertEqual(first[0]["status"], "running")
            cursor = position["cursor"]
            with log.open("a") as stream:
                stream.write(json.dumps(completed))
            self.assertEqual(_live_activity(log, "request", cursor=cursor, position=position), [])
            self.assertEqual(position["cursor"], cursor)
            with log.open("a") as stream:
                stream.write("\n" + json.dumps({"type": "turn.completed", "usage": {"input_tokens": 42}}) + "\n")
            usage = {}
            result = _live_activity(log, "request", usage, cursor=cursor, position=position)
            self.assertEqual(len(result), 1)
            self.assertEqual(result[0]["raw"]["id"], "same")
            self.assertEqual(result[0]["status"], "completed")
            self.assertEqual(usage["input_tokens"], 42)
            self.assertEqual(_live_activity(log, "request", cursor=position["cursor"], position={}), [])

    def test_legacy_extraction_is_scoped_and_reused(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "session.log"
            records = [
                {"type": "harness.auto_run.turn_started", "request_id": "a"},
                {"type": "item.completed", "item": {"id": "a", "type": "agent_message", "text": "first"}},
                {"type": "harness.auto_run.turn_started", "request_id": "b"},
                {"type": "item.completed", "item": {"id": "b", "type": "agent_message", "text": "second"}},
            ]
            source.write_text("\n".join(map(json.dumps, records)) + "\n")
            target = _turn_log(root, "session", "a", True)
            result = _live_activity(target, "a", position={})
            self.assertEqual([item["text"] for item in result], ["first"])
            source.unlink()
            self.assertEqual(_turn_log(root, "session", "a", True), target)
            self.assertFalse(_turn_log(root, "session", "live", False).exists())
