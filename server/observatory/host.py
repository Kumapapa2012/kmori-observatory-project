"""ホストとアプリの再起動。sudo は使わず、kmori の権限の範囲で行う。"""
import subprocess
import threading

# 応答を端末へ返してから再起動する
REBOOT_DELAY = 1.0
# 主鏡の配信（observatory）とファインダーの配信（mediamtx）は USB の帯域を取り合う。
# 主鏡を止めている間にファインダーを先に始めないと、ENOSPC で開けないことがある（2026-11-21）
FINDER_HEAD_START = 10
RESTART_APP_SCRIPT = (f"sleep {REBOOT_DELAY}; systemctl --user stop observatory; "
                      f"systemctl --user restart mediamtx; sleep {FINDER_HEAD_START}; "
                      "systemctl --user start observatory")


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


def restart_app_later():
    """observatory 自身を止めるので、別の一時ユニットで実行する。始められなければ False。"""
    try:
        result = subprocess.run(["systemd-run", "--user", "--collect", "--quiet", "--unit=observatory-restart",
                                 "/bin/sh", "-c", RESTART_APP_SCRIPT], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return False
    if result.returncode:
        print(f"app restart failed: {result.stderr.strip()}", flush=True)
    return result.returncode == 0
