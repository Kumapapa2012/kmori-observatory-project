#!/usr/bin/env python3
"""天体の一覧と、今見える天体の検索。一覧は小さな作り物で、Stellarium は要らない。"""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))

from observatory import catalog
from observatory.sky import Sky, TargetError, resolve

OBJECTS = [
    {"key": "hip11767", "label": "北極星", "type": "star", "messier": False, "ra": 37.98, "dec": 89.264,
     "mag": 2.0, "sep": 18.0, "aliases": ["Polaris", "HIP 11767"]},
    {"key": "ngc869", "label": "NGC 869 二重星団", "type": "open", "messier": False, "ra": 34.75, "dec": 57.128,
     "mag": 3.8, "size": 30.0, "aliases": ["NGC 869", "二重星団"]},
]


class CatalogTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        path = Path(cls.tmp.name) / "catalog.json"
        path.write_text(json.dumps({"objects": OBJECTS}), encoding="utf-8")
        original = catalog.load
        cls.patch = mock.patch.object(catalog, "load", lambda: original(path))
        cls.patch.start()
        cls.sky = Sky(35.7333, 139.75)
        cls.time = cls.sky.timescale.utc(2026, 11, 29, 12)

    @classmethod
    def tearDownClass(cls):
        cls.patch.stop()
        cls.tmp.cleanup()

    def keys(self, bins, min_alt=20.0, max_alt=88.0):
        rows = catalog.visible_objects(self.sky, {"bins": bins, "min_alt": min_alt}, max_alt, self.time)
        json.dumps(rows)  # numpy の値が残っていると失敗する
        return {r["key"] for r in rows}

    def test_resolve_by_name(self):
        for query in ("NGC 869", "ngc869", "二重星団", "ＮＧＣ８６９"):
            with self.subTest(query=query):
                self.assertEqual(resolve(query)["key"], "ngc869")
        # 内蔵の名前が先で、赤経・赤緯の入力も変わらない
        self.assertEqual(resolve("polaris")["key"], "polaris")
        self.assertEqual(resolve("56.87 24.105")["kind"], "coords")
        with self.assertRaises(TargetError):
            resolve("nowhere")

    def test_sky_mask(self):
        self.assertIn("hip11767", self.keys([True] * 36))  # 北極星は高度約 36°
        north_closed = [not (i < 9 or i >= 27) for i in range(36)]
        self.assertNotIn("hip11767", self.keys(north_closed))
        self.assertNotIn("hip11767", self.keys([True] * 36, min_alt=50.0))
        self.assertNotIn("hip11767", self.keys([True] * 36, max_alt=30.0))

    def test_planets_have_no_sun(self):
        self.assertNotIn("sun", self.keys([True] * 36, min_alt=0.0, max_alt=90.0))


if __name__ == "__main__":
    unittest.main()
