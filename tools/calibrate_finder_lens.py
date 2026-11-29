#!/usr/bin/env python3
"""ファインダーのレンズの歪みの係数を、星を撮った画像と ASTAP の星表（w08）から求める。

    python3 tools/calibrate_finder_lens.py var/plate/*/point*.png var/plate/*/center*.png
渡すのは歪みを直す前の画像（_undist の付くものは飛ばす）。星の多い画像を、向きを変えて 5 枚以上使う。
結果は config/observatory.toml の [plate_solve] distortion に書き写す形で表示する（設定は書き換えない）。
架台もサーバーも使わない。

各画像を歪みを直さずに ASTAP で解いて初めの向きにし、星表の星と対応づけながら、画像ごとの向きと
回転、共通の画素の尺度と歪み（plate.Distortion の式）を最小二乗で合わせる。内側の星から始めて
外側へ広げる。像が裏返らないカメラ（ASTAP の CD の行列式が負）を前提にする。
"""
import math
import shutil
import sys
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "server"), str(ROOT / "tools")]

from observatory import plate  # noqa: E402
from observatory.config import load  # noqa: E402
from compare_finder_stack import blur  # noqa: E402

MAG_LIMIT = 8.0
LENS = ("scale", "k1", "k2", "cx", "cy")
STEP = {"scale": 1e-6, "k1": 1e-4, "k2": 1e-4, "cx": 0.1, "cy": 0.1}


def read_catalog(path):
    """w08 は先頭 4 バイトのあと、星ごとに float32 の等級×10、赤経（rad）、赤緯（rad）。"""
    raw = np.fromfile(path, np.float32, offset=4).reshape(-1, 3)
    ra, dec = raw[:, 1].astype(float), raw[:, 2].astype(float)
    vectors = np.stack([np.cos(dec) * np.cos(ra), np.cos(dec) * np.sin(ra), np.sin(dec)], 1)
    return vectors[raw[:, 0] / 10 <= MAG_LIMIT]


def detect(path, limit=150):
    """星の位置（画像の中心からの画素、y は下向き）を明るい順に返す。"""
    data = np.asarray(Image.open(path), dtype=np.float32)
    gauss = np.exp(-0.5 * np.arange(-3, 4) ** 2)
    flat = blur(data, gauss / gauss.sum()) - blur(data, np.full(31, 1 / 31))
    noise = 1.4826 * float(np.median(np.abs(flat - np.median(flat))))
    peak = flat > 5 * noise
    for dy in range(-3, 4):
        for dx in range(-3, 4):
            if dx or dy:
                other = np.roll(flat, (dy, dx), (0, 1))
                peak &= flat > other if (dy, dx) > (0, 0) else flat >= other
    height, width = data.shape
    found = []
    yy, xx = np.mgrid[-3:4, -3:4]
    for y, x in zip(*np.nonzero(peak)):
        if 5 < y < height - 6 and 5 < x < width - 6:
            w = np.clip(flat[y - 3:y + 4, x - 3:x + 4], 0, None)
            found.append((flat[y, x], x + (w * xx).sum() / w.sum() - (width - 1) / 2,
                          y + (w * yy).sum() / w.sum() - (height - 1) / 2))
    found.sort(reverse=True)
    return np.array([f[1:] for f in found[:limit]]).reshape(-1, 2)


def project(vectors, ra, dec):
    """(ra, dec)（rad）を中心にした接平面（度）。"""
    c = np.array([math.cos(dec) * math.cos(ra), math.cos(dec) * math.sin(ra), math.sin(dec)])
    e = np.array([-math.sin(ra), math.cos(ra), 0.0])
    n = np.cross(c, e)
    z = vectors @ c
    return np.degrees(np.stack([vectors @ e / z, vectors @ n / z], -1))


def predict(stars, roll, lens):
    """画素を接平面（度）に直す。歪みの式は plate.Distortion と同じ。"""
    q = stars - [lens["cx"], lens["cy"]]
    r2 = (q ** 2).sum(-1, keepdims=True) / 1e6
    v = -(q * (1 + lens["k1"] * r2 + lens["k2"] * r2 ** 2) + [lens["cx"], lens["cy"]])
    c, s = math.cos(roll), math.sin(roll)
    return lens["scale"] * np.stack([c * v[:, 0] - s * v[:, 1], s * v[:, 0] + c * v[:, 1]], -1)


def match(image, lens, radius, tolerance):
    """互いに最も近い星の組（画像側の番号、星表側の番号）。"""
    sky = project(image["catalog"], image["pose"][0], image["pose"][1])
    got = predict(image["stars"], image["pose"][2], lens)
    distance = np.linalg.norm(got[:, None] - sky[None], axis=2) / lens["scale"]
    i = np.arange(len(got))
    j = distance.argmin(1)
    ok = (distance[i, j] < tolerance) & (np.linalg.norm(image["stars"], axis=1) < radius)
    ok &= distance.argmin(0)[j] == i
    return i[ok], j[ok]


def residuals(image, pose, lens, pairs):
    i, j = pairs
    sky = project(image["catalog"][j], pose[0], pose[1])
    return ((predict(image["stars"][i], pose[2], lens) - sky) / lens["scale"]).ravel()


def fit(images, lens, free, radius, tolerance, rounds):
    """対応づけと最小二乗を rounds 回繰り返す。外れた組は重みを下げる。"""
    for _ in range(rounds):
        pairs = [match(image, lens, radius, tolerance) for image in images]
        for _ in range(8):
            n = 3 * len(images)
            rows, values = [], []
            for k, (image, pair) in enumerate(zip(images, pairs)):
                base = residuals(image, image["pose"], lens, pair)
                jac = np.zeros((len(base), n + len(free)))
                for a in range(3):
                    pose = list(image["pose"])
                    pose[a] += 1e-5
                    jac[:, 3 * k + a] = (residuals(image, pose, lens, pair) - base) / 1e-5
                for g, name in enumerate(free):
                    moved = {**lens, name: lens[name] + STEP[name]}
                    jac[:, n + g] = (residuals(image, image["pose"], moved, pair) - base) / STEP[name]
                weight = 1 / np.maximum(1, np.repeat(np.hypot(*base.reshape(-1, 2).T), 2) / 1.5)
                rows.append(jac * weight[:, None])
                values.append(base * weight)
            jac, value = np.vstack(rows), np.concatenate(values)
            norm = np.linalg.norm(jac, axis=0)
            norm[norm == 0] = 1
            step = -np.linalg.lstsq(jac / norm, value, rcond=1e-10)[0] / norm
            for k, image in enumerate(images):
                image["pose"] = [a + b for a, b in zip(image["pose"], step[3 * k:3 * k + 3])]
            for g, name in enumerate(free):
                lens[name] += step[n + g]
    return [match(image, lens, radius, tolerance) for image in images]


def main():
    paths = [Path(p) for p in sys.argv[1:] if not Path(p).stem.endswith("_undist")]
    if not paths:
        sys.exit(__doc__)
    settings = load("config/observatory.toml")["plate_solve"]
    solver = plate.Solver({**settings, "distortion": None})
    if not solver.available():
        sys.exit(f"{solver.astap} がありません")
    catalog = read_catalog(Path(solver.database_dir) / f"{solver.database}_0101.001")
    images, size, scales = [], None, []
    with tempfile.TemporaryDirectory() as folder:
        for path in paths:
            copy = Path(folder) / "image.png"
            shutil.copy(path, copy)
            # 前に解いた結果があれば、位置のヒントにする
            hint = None
            for ini in (path.with_name(path.stem + "_undist.ini"), path.with_suffix(".ini")):
                values = plate.parse_ini(ini)
                if values.get("PLTSOLVD") == "T":
                    hint = (float(values["CRVAL1"]) / 15, float(values["CRVAL2"]))
                    break
            if solver.solve(copy, hint, 10 if hint else None) is None:
                print(f"解けないので飛ばします: {path}", flush=True)
                continue
            values = plate.parse_ini(copy.with_suffix(".ini"))
            with Image.open(path) as image:
                if size and image.size != size:
                    sys.exit(f"画像の大きさが混ざっています: {path}")
                size = image.size
            ra, dec = math.radians(float(values["CRVAL1"])), math.radians(float(values["CRVAL2"]))
            centre = np.array([math.cos(dec) * math.cos(ra), math.cos(dec) * math.sin(ra), math.sin(dec)])
            diagonal = math.radians(math.hypot(*size) / 2 * abs(float(values["CDELT2"])) + 1)
            images.append({"pose": [ra, dec, math.atan2(-float(values["CD2_1"]), -float(values["CD1_1"]))],
                           "stars": detect(path), "catalog": catalog[catalog @ centre > math.cos(diagonal)]})
            scales.append(abs(float(values["CDELT2"])))
            print(f"解けました: {path}（星 {len(images[-1]['stars'])}）", flush=True)
    if len(images) < 3:
        sys.exit("解けた画像が 3 枚未満です")
    lens = {"scale": float(np.median(scales)), "k1": 0.0, "k2": 0.0, "cx": 0.0, "cy": 0.0}
    corner = math.hypot(*size) / 2 + 1
    fit(images, lens, LENS[:1], 250, 14, 3)
    fit(images, lens, LENS[:2], 400, 10, 3)
    fit(images, lens, LENS[:3], 600, 8, 3)
    fit(images, lens, LENS, corner, 8, 3)
    pairs = fit(images, lens, LENS, corner, 4, 4)
    error = np.concatenate([np.hypot(*residuals(im, im["pose"], lens, p).reshape(-1, 2).T)
                            for im, p in zip(images, pairs)])
    print(f"対応した星 {len(error)}、残り 中央値 {np.median(error):.2f}px、90% {np.percentile(error, 90):.2f}px"
          f"（中央値が 1px を超えるときは使わない）、尺度 {lens['scale'] * 3600:.3f}″/px")
    print(f"distortion = {{ k1 = {lens['k1']:.4f}, k2 = {lens['k2']:.4f}, cx = {lens['cx']:.1f}, "
          f"cy = {lens['cy']:.1f}, size = [{size[0]}, {size[1]}] }}")


if __name__ == "__main__":
    main()
