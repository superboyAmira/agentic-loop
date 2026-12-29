"""T3 turn accounting uses isolated, synthetic metrics only."""
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "t3code/hooks"))
import t3_usage as usage


class Usage(unittest.TestCase):
    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        env = patch.dict(os.environ, T3CODE_HOME=home.name)
        env.start()
        self.addCleanup(env.stop)
        self.db = Path(home.name) / "userdata/statev2.sqlite"
        self.db.parent.mkdir()
        self.mark = dict(type="mark", ts=1, thread="p", run_id="one", session="s", step="4", attempt=1)
        self.job = dict(type="t3_child", run_id="one", step="4", attempt=1, job="a",
                        childThreadId="c", inputTokens=None, outputTokens=None)

    def turn(self, thread, start, end, status="complete", count=12):
        with sqlite3.connect(self.db) as db:
            db.execute("CREATE TABLE IF NOT EXISTS orchestration_v2_projection_provider_turns "
                       "(provider_turn_id, thread_id, started_at, completed_at, payload_json)")
            stamp = lambda t: "1970-01-01T00:00:%02d.000Z" % t
            data = dict(model="fixture", tokenUsage={"inputTokens": 9000},
                        turnTokenUsage=dict(usageScope="main_agent", usageStatus=status,
                                            inputTokens=count, outputTokens=3))
            db.execute("INSERT INTO orchestration_v2_projection_provider_turns VALUES (?,?,?,?,?)",
                       (thread + str(start), thread, stamp(start), stamp(end), json.dumps(data)))

    def test_resume_attempts_boundary_late_and_offline(self):
        events = [self.mark, dict(self.mark, type="resume", ts=3),
                  dict(self.mark, ts=6, step="4.5", attempt=2),
                  dict(type="finished", ts=10, run_id="one")]
        self.turn("p", 0, 1)
        self.turn("p", 2, 4)
        self.turn("p", 5, 7)
        self.turn("p", 11, 12)
        rows = usage.parent_turns(events)
        self.assertEqual([(r["step"], r["attempt"]) for r in rows], [("4", 1), (None, None)])
        self.turn("p", 8, 9)
        events.append(dict(type="t3_usage", run_id="one", turns=rows))
        late = usage.parent_turns(events)
        self.assertEqual(len(late), 3)
        self.assertEqual(late[-1]["inputTokens"], 12)
        self.assertEqual(late[-1]["step"], "4.5")
        self.db.unlink()
        self.assertEqual(usage.parent_turns(events), rows)
        self.assertFalse(self.db.exists())

    def test_child_unknown_partial_zero_and_explicit_precedence(self):
        self.assertIsNone(usage.child(self.job)["inputTokens"])
        self.turn("c", 2, 3, count=0)
        self.assertEqual(usage.child(self.job)["inputTokens"], 0)
        self.assertEqual(usage.child(dict(self.job, outputTokens=0))["outputTokens"], 0)
        self.turn("c", 4, 5, "partial")
        self.assertIsNone(usage.child(self.job)["outputTokens"])
        self.db.unlink()
        self.db.write_bytes(b"not a database")
        self.assertIsNone(usage.child(self.job)["inputTokens"])

    def test_history_deduplication_and_reset(self):
        self.turn("p", 2, 3)
        self.turn("p", 6, 7)
        events = [self.mark, dict(type="loop_init", run_id="two", ts=4),
                  dict(self.mark, ts=5, run_id="two"), dict(type="finished", ts=8, run_id="two")]
        self.assertEqual([r["run_id"] for r in usage.parent_turns(events)], ["one", "two"])
        self.assertEqual(usage.for_run(events, "two"), events[1:])
