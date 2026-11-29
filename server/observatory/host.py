"""ホストの再起動。sudo は使わず、logind が kmori に許可している範囲で行う。"""
import subprocess
import threading

# 応答を端末へ返してから再起動する
REBOOT_DELAY = 1.0


def can_reboot():
    try:
        result = subprocess.run(["busctl", "call", "org.freedesktop.login1", "/org/freedesktop/login1",
                                 "org.freedesktop.login1.Manager", "CanReboot"],
                                capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.stdout.strip() == 's "yes"'


def _reboot():
    result = subprocess.run(["systemctl", "reboot", "--no-ask-password"], capture_output=True, text=True)
    if result.returncode:
        print(f"reboot failed: {result.stderr.strip()}", flush=True)


def reboot_later():
    threading.Timer(REBOOT_DELAY, _reboot).start()
