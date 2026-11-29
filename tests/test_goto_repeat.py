#!/usr/bin/env python3
"""往復の試験ツール（tools/measure_goto_repeat.py）の動かし方を、サーバーを模して確かめる。架台は使わない。"""
import sys
import unittest
from pathlib import Path

root = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(root / "server"), str(root / "tools")]

import measure_goto_repeat as T  # noqa: E402


class FakeSky:
    def radec_of(self, az, alt, when=None):
        return az / 15.0, alt


class FakeServer:
    """赤経を方位、赤緯を高度とみなして、すぐに導入が終わるサーバー。"""

    def __init__(self, fail_at=None):
        self.targets, self.stops, self.centers, self.fail_at = [], 0, [], fail_at

    def call(self, path, body=None):
        if path == "/api/goto/plan":
            az, alt = (float(v) for v in body["target"].split(","))
            self.targets.append((round(az, 3), round(alt, 3)))
            return {"plan_id": "x"}
        if path == "/api/goto":
            self.centers.append(body["center"])
            return {"ok": True}
        if path == "/api/mount/stop":
            self.stops += 1
            return {}
        ok = len(self.targets) != self.fail_at
        return {"mount": {"goto": None, "fault": "", "raw": {"az": self.targets[-1][0], "alt": self.targets[-1][1]},
                          "goto_result": {"ok": ok, "message": "導入を中止: 停止命令"}}}


class RepeatTest(unittest.TestCase):
    def test_visits_point_from_each_side_without_centering(self):
        server, shots = FakeServer(), []
        rows = T.measure(server, FakeSky(), 100.0, 40.0, 10.0, 2, lambda name, raw: shots.append(name) or (1.0, 2.0),
                         lambda row: None, sleep=lambda s: None)
        self.assertEqual([t[0] for t in server.targets[:6]], [90.0, 100.0, 110.0, 100.0, 100.4, 100.0])
        self.assertEqual({t[1] for t in server.targets}, {40.0})
        self.assertEqual(set(server.centers), {False})
        self.assertEqual(shots, ["1-1", "1-2", "1-3", "2-1", "2-2", "2-3"])
        self.assertEqual(len(rows), 6)
        self.assertEqual(server.stops, 0)
        self.assertIn("右から: 2 回", T.summary(rows))

    def test_stops_when_goto_is_stopped(self):
        server = FakeServer(fail_at=3)
        with self.assertRaises(T.Abort):
            T.measure(server, FakeSky(), 100.0, 40.0, 10.0, 2, lambda n, r: None, lambda row: None, sleep=lambda s: None)
        self.assertEqual(server.stops, 1)
        self.assertEqual(len(server.targets), 3)

    def test_stops_on_interrupt(self):
        server = FakeServer()

        def interrupt(name, raw):
            raise KeyboardInterrupt

        with self.assertRaises(KeyboardInterrupt):
            T.measure(server, FakeSky(), 100.0, 40.0, 10.0, 1, interrupt, lambda row: None, sleep=lambda s: None)
        self.assertEqual(server.stops, 1)

    def test_refuses_busy_mount(self):
        idle = {"mount": {"referenced": True, "fault": "", "goto": None, "moving": {}}}
        self.assertIsNone(T.refusal(idle))
        self.assertIsNotNone(T.refusal({**idle, "plate_alignment": {"state": "running"}}))
        self.assertIsNotNone(T.refusal({"mount": {**idle["mount"], "moving": {"az": 1}}}))


if __name__ == "__main__":
    unittest.main()
