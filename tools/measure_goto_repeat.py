#!/usr/bin/env python3
"""同じ点へ違う向きから何度も導入して撮り、ファインダーで解いて、方位の位置決めの再現性を測る。

    python3 tools/measure_goto_repeat.py                 計画と条件の確認だけ（架台は動かさない）
    python3 tools/measure_goto_repeat.py --run           架台を動かして測る
    python3 tools/measure_goto_repeat.py --run --az 100 --alt 40 --rounds 5

**--run は架台が動く。立ち会って実行する。** 止めるときは画面の停止ボタンか Ctrl+C。
observatory と mediamtx が動いていて、アラインメントが済み、星が写る空が必要。架台はサーバーの
導入 API で動かすので、サーバーの安全装置がそのまま働く。測る間は架台や三脚に触れない。

近づけ方は 3 通り。導入はどれも最後は + 向きに動いて止まる。
    左から  方位が --offset だけ小さい所から、+ 向きにそのまま動く
    右から  方位が --offset だけ大きい所から戻り、手前から近づけ直す
    小戻り  方位が 0.4° だけ大きい所から戻る（2026-11-29 に 19′ずれた M42 の導入と同じ動き）
設定の [mount.direct.backlash] az_approach が 0 より大きいときは、導入の側で毎回同じ近づけ方に
そろえるので、3 通りの差が小さくなることの確認に使う。
高度は変えない。結果は「解いた向き − 軸の読み取りにアラインメントを当てた向き」なので、
アラインメントの一定の誤差は同じになり、近づけ方や回ごとの違いが位置決めのばらつきになる。
画像と results.csv は var/plate/repeat-日時/ に残る。
"""
import argparse
import csv
import json
import math
import ssl
import statistics
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))

from observatory import alignment as alignment_model  # noqa: E402
from observatory import plate  # noqa: E402
from observatory.config import load, resolve  # noqa: E402

SMALL_BACK = 0.4  # 小戻りで戻る量（度）
SETTLE = 2.0  # 止まってから撮るまで（秒）。アラインメントと同じ


class Abort(Exception):
    pass


class Server:
    def __init__(self, url):
        self.url = url.rstrip("/")
        # 手元（127.0.0.1）の自己署名の証明書
        self.context = ssl._create_unverified_context() if url.startswith("https") else None

    def call(self, path, body=None):
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(self.url + path, data=data, headers={"Content-Type": "application/json"},
                                         method="GET" if body is None else "POST")
        try:
            with urllib.request.urlopen(request, timeout=20, context=self.context) as response:
                return json.load(response)
        except urllib.error.HTTPError as e:
            try:
                reason = json.load(e).get("error")
            except ValueError:
                reason = None
            raise Abort(f"{path}: {reason or e}")
        except OSError as e:
            raise Abort(f"{path}: サーバーにつながりません（{e}）")


def starts(az, offset):
    """近づけ方ごとの、出発する方位。"""
    return {"左から": az - offset, "右から": az + offset, "小戻り": az + SMALL_BACK}


def refusal(status):
    """今の状態で動かしてはいけない理由。なければ None。"""
    mount = status.get("mount") or {}
    if not mount:
        return "架台に接続していません"
    if mount.get("fault"):
        return f"見張りが止めた状態です（{mount['fault']}）"
    if not mount.get("referenced"):
        return "向きの基準がありません"
    if mount.get("goto") or mount.get("moving"):
        return "架台が動いています"
    if status.get("capture") or (status.get("recording") or {}).get("kind", "none") != "none":
        return "撮影中です"
    for key, name in (("plate_alignment", "アラインメント"), ("centering", "導入の寄せ")):
        if (status.get(key) or {}).get("state") == "running":
            return f"{name}の途中です"
    return None


def goto(server, sky, az, alt, sleep=time.sleep, timeout=240):
    """本当の方位・高度へ、寄せも追尾もせずに導入し、終わるまで待つ。"""
    ra_hours, dec = sky.radec_of(az % 360, alt)
    plan = server.call("/api/goto/plan", {"target": f"{ra_hours * 15:.6f}, {dec:+.6f}"})
    server.call("/api/goto", {"plan_id": plan["plan_id"], "center": False})
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        sleep(0.5)
        mount = server.call("/api/status").get("mount") or {}
        if mount.get("fault"):
            raise Abort(f"見張りが止めました: {mount['fault']}")
        if not mount.get("goto"):
            result = mount.get("goto_result") or {}
            if not result.get("ok"):
                raise Abort(result.get("message") or "導入が終わりませんでした")
            return mount["raw"]
    raise Abort("導入が時間内に終わりません")


def measure(server, sky, az, alt, offset, rounds, shoot, report, sleep=time.sleep):
    """近づけ方を順に繰り返して測る。shoot(名前, 軸の角度) は (方位の差′, 高度の差′) か None。
    途中でやめるときは、必ず架台を止める。"""
    rows = []
    try:
        for n in range(1, rounds + 1):
            for way, start in starts(az, offset).items():
                goto(server, sky, start, alt, sleep)
                raw = goto(server, sky, az, alt, sleep)
                sleep(SETTLE)
                error = shoot(f"{n}-{len(rows) % 3 + 1}", raw)
                rows.append({"round": n, "way": way, "raw_az": raw["az"], "raw_alt": raw["alt"],
                             "d_az": error and error[0], "d_alt": error and error[1]})
                report(rows[-1])
    except BaseException:
        try:
            server.call("/api/mount/stop", {})
        except Abort as e:
            print(f"停止を送れませんでした。画面の停止ボタンで止めてください: {e}", flush=True)
        raise
    return rows


def summary(rows):
    lines = []
    for way in dict.fromkeys(r["way"] for r in rows):
        got = [r for r in rows if r["way"] == way and r["d_az"] is not None]
        if not got:
            lines.append(f"{way}: 解けた回がありません")
            continue
        text = [f"{way}: {len(got)} 回"]
        for key, name in (("d_az", "方位"), ("d_alt", "高度")):
            values = [r[key] for r in got]
            text.append(f"{name} 平均 {statistics.mean(values):+.1f}′（幅 {max(values) - min(values):.1f}′）")
        lines.append("  ".join(text))
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--run", action="store_true", help="架台を動かして測る")
    parser.add_argument("--az", type=float, help="測る点の本当の方位（度）。省くと今の向き")
    parser.add_argument("--alt", type=float, help="測る点の本当の高度（度）。省くと今の向き")
    parser.add_argument("--offset", type=float, default=10.0, help="左右から近づける距離（度、既定 10）")
    parser.add_argument("--rounds", type=int, default=5, help="3 通りを繰り返す回数（既定 5）")
    parser.add_argument("--url", default="https://127.0.0.1:8080")
    args = parser.parse_args()
    if not 1 <= args.offset <= 40 or not 1 <= args.rounds <= 20:
        sys.exit("--offset は 1〜40、--rounds は 1〜20 です")

    from observatory.app import FINDER_JPEG, PLATE_MAX_SUN_ALT
    from observatory.sky import Sky
    cfg = load("config/observatory.toml")
    settings = cfg["plate_solve"]
    state = json.loads(resolve("var/state.json").read_text())
    current, site = state.get("alignment"), state.get("site") or cfg["site"]
    if not current:
        sys.exit("アラインメントがありません。先に済ませてください")
    sky = Sky(site["latitude"], site["longitude"], site.get("elevation_m", 0.0))
    server = Server(args.url)
    try:
        status = server.call("/api/status")
    except Abort as e:
        sys.exit(str(e))
    why = refusal(status)
    if why:
        sys.exit(why)
    here = alignment_model.sky_of(current, status["mount"]["raw"])
    az = here["az"] if args.az is None else args.az
    alt = here["alt"] if args.alt is None else args.alt
    mask = state.get("sky_mask") or plate.DEFAULT_SKY_MASK
    print(f"測る点: 方位 {az:.1f}°、高度 {alt:.1f}°。方位 {az - args.offset:.1f}〜{az + args.offset:.1f}° を "
          f"{args.rounds} 回ずつ、3 通りで往復します（導入 {args.rounds * 6} 回、数分）")
    if not plate.visible(mask, az) or alt < mask["min_alt"]:
        sys.exit("測る点が、見えている空の範囲の外です。--az と --alt で選んでください")
    if float(sky.altaz("sun")[1]) > PLATE_MAX_SUN_ALT:
        sys.exit("太陽が沈んで空が暗くなってから使えます")
    if not args.run:
        print("確認だけで終わります。動かすときは --run を付けてください")
        return

    width, height = settings.get("finder_size", [1920, 1080])
    crop = int(settings.get("crop_x", 160))
    point = (state["finder"]["x"] * width - crop, state["finder"]["y"] * height)
    solver = plate.Solver(settings)
    folder = resolve(settings.get("workdir", "var/plate")) / ("repeat-" + time.strftime("%Y%m%d-%H%M%S"))
    folder.mkdir(parents=True, exist_ok=True)

    def shoot(name, raw):
        path = folder / f"{name}.png"
        before = time.time()
        if not plate.grab_finder_stack_mjpeg(FINDER_JPEG, path, int(settings.get("stack", 8)), crop, width, height):
            return None
        when = sky.time_of((before + time.time()) / 2)
        model = alignment_model.sky_of(current, raw)
        solved = solver.solve(path, sky.radec_of(model["az"], model["alt"], when), 10, point)
        if not solved:
            return None
        got_az, got_alt = map(float, sky.altaz_of_radec(solved["ra_hours"], solved["dec"],
                                                        when.utc_datetime().timestamp()))
        return (alignment_model.wrap180(got_az - model["az"]) * math.cos(math.radians(got_alt)) * 60,
                (got_alt - model["alt"]) * 60)

    def report(row):
        result = "解けない" if row["d_az"] is None else f"方位 {row['d_az']:+6.1f}′  高度 {row['d_alt']:+6.1f}′"
        print(f"{row['round']:2d} {row['way']}  {result}", flush=True)
        with open(folder / "results.csv", "a", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=list(row))
            if f.tell() == 0:
                writer.writeheader()
            writer.writerow(row)

    try:
        rows = measure(server, sky, az, alt, args.offset, args.rounds, shoot, report)
    except KeyboardInterrupt:
        sys.exit("中止して、架台を止めました")
    except Abort as e:
        sys.exit(f"中止しました: {e}")
    print(summary(rows))
    print(f"画像と結果: {folder}")


if __name__ == "__main__":
    main()
