#!/usr/bin/env python3
"""ファインダーの同じ空を、配信（H.264）とカメラの MJPEG の両方で同時に重ねて撮り、解けるかを比べる。

架台を止め、observatory と mediamtx が動いている状態で実行する。架台は動かさない。
    python3 tools/compare_finder_stack.py [回数]
画像は var/plate/compare-日時/ に残る。「星の数」は背景より明るい点を数えた目安で、ASTAP の数とは違う。
"""
import sys
import threading
import time
from pathlib import Path

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))

from observatory import plate  # noqa: E402
from observatory.app import FINDER_JPEG, FINDER_RTSP  # noqa: E402
from observatory.config import load, resolve  # noqa: E402


def blur(data, kernel):
    """縦と横に順に畳み込む。端は端の値を延ばす。Pillow のフィルターは 16 ビットや実数の画像を扱えない。"""
    r = len(kernel) // 2
    for axis in (0, 1):
        pad = [(r, r) if a == axis else (0, 0) for a in (0, 1)]
        padded = np.pad(data, pad, mode="edge")
        data = sum(w * np.take(padded, range(i, i + data.shape[axis]), axis) for i, w in enumerate(kernel))
    return data


def count_stars(path, sigma=5.0):
    """なだらかな背景を引き、ばらつきの sigma 倍を超える極大の数を数える。"""
    data = np.asarray(Image.open(path), dtype=np.float32)
    gauss = np.exp(-0.5 * np.arange(-3, 4) ** 2)
    flat = blur(data, gauss / gauss.sum()) - blur(data, np.full(31, 1 / 31))
    noise = 1.4826 * float(np.median(np.abs(flat - np.median(flat)))) or 1.0
    peak = flat > sigma * noise
    for dy in (-2, -1, 0, 1, 2):
        for dx in (-2, -1, 0, 1, 2):
            if dx or dy:
                other = np.roll(flat, (dy, dx), (0, 1))
                peak &= flat > other if (dy, dx) > (0, 0) else flat >= other
    return int(peak.sum()), noise


def main():
    rounds = int(sys.argv[1]) if len(sys.argv) > 1 else 3
    cfg = load("config/observatory.toml")
    settings = cfg["plate_solve"]
    crop = int(settings.get("crop_x", 160))
    width, height = settings.get("finder_size", [1920, 1080])
    stack = int(settings.get("stack", 8))
    solver = plate.Solver(settings)
    folder = resolve(settings.get("workdir", "var/plate")) / ("compare-" + time.strftime("%Y%m%d-%H%M%S"))
    folder.mkdir(parents=True, exist_ok=True)
    sources = {"stream": (plate.grab_finder_stack, FINDER_RTSP), "mjpeg": (plate.grab_finder_stack_mjpeg, FINDER_JPEG)}
    # 露出の切り替わりは「コマ間の差が 3.0 を超えたか」で見分ける。合わないときの手がかりに差を出す
    frames = [f.astype(np.int16) for f in plate.jpeg_frames(FINDER_JPEG, crop, width, height, timeout=3)]
    diffs = [float(np.abs(b[::4, ::4] - a[::4, ::4]).mean()) for a, b in zip(frames, frames[1:])]
    if diffs:
        print("MJPEG のコマ間の差（小さい順の 50% / 90% / 最大）: "
              + " / ".join(f"{v:.2f}" for v in (*np.percentile(diffs, (50, 90)), max(diffs))))
    for n in range(1, rounds + 1):
        used = {}

        def grab(name):
            function, source = sources[name]
            used[name] = function(source, folder / f"{n}-{name}.png", stack, crop, width, height)

        threads = [threading.Thread(target=grab, args=(name,)) for name in sources]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        for name in sources:
            path = folder / f"{n}-{name}.png"
            if not used.get(name):
                print(f"{n} {name:6} 撮れませんでした（露出ごとの変化がないか、配信が止まっています）")
                continue
            stars, noise = count_stars(path)
            solved = solver.solve(path) if solver.available() else None
            result = f"解けた {solved['seconds']:.1f} 秒" if solved else "解けない"
            print(f"{n} {name:6} {used[name]} 枚  星の数 {stars:4d}  ざらつき {noise:.0f}  {result}", flush=True)
    print(f"画像: {folder}")


if __name__ == "__main__":
    main()
