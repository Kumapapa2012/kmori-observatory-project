#!/usr/bin/env python3
"""ホスト再起動の API を、サーバーを起動せずに確かめる。再起動も架台への接続もしない。"""
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))

from fastapi.responses import JSONResponse

from observatory import host
from observatory.app import create_app
from observatory.config import load


def request(content_type="application/json"):
    return SimpleNamespace(headers={"content-type": content_type}, client=None)


class RebootApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cfg = load("config/observatory.toml")
        cfg["server"]["state_file"] = str(Path(cls.tmp.name) / "state.json")
        cfg["capture"]["root"] = cls.tmp.name
        cfg["capture"]["preview_dir"] = cls.tmp.name
        cfg["mount"]["port"] = "/dev/null-not-a-mount"
        app = create_app(cfg)
        cls.reboot, cls.restart = (next(r.endpoint for r in app.routes if getattr(r, "path", None) == path)
                                   for path in ("/api/host/reboot", "/api/host/restart-app"))

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def call(self, body, req=None, allowed=True):
        with mock.patch.object(host, "can_reboot", return_value=allowed), \
             mock.patch.object(host, "reboot_later") as later:
            result = type(self).reboot(req or request(), body)
        status = result.status_code if isinstance(result, JSONResponse) else 200
        return status, later.called

    def test_reboots_when_confirmed(self):
        self.assertEqual(self.call({"confirm": True}), (200, True))

    def test_needs_confirmation_and_json(self):
        self.assertEqual(self.call({}), (400, False))
        self.assertEqual(self.call({"confirm": "true"}), (400, False))
        self.assertEqual(self.call({"confirm": True}, request("text/plain")), (400, False))

    def test_refuses_without_permission(self):
        self.assertEqual(self.call({"confirm": True}, allowed=False), (503, False))

    def test_restarts_app(self):
        for body, started, expected in (({"confirm": True}, True, 200), ({"confirm": True}, False, 503), ({}, True, 400)):
            with mock.patch.object(host, "restart_app_later", return_value=started) as later:
                result = type(self).restart(request(), body)
            status = result.status_code if isinstance(result, JSONResponse) else 200
            self.assertEqual((status, later.called), (expected, expected != 400))


if __name__ == "__main__":
    unittest.main()
