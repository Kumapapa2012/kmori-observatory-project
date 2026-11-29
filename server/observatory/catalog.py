#!/usr/bin/env python3
"""天体の一覧（tools/build_catalog.py が作る data/catalog.json）と、今見える天体の計算。"""
import json
import math
import unicodedata
from functools import lru_cache
from pathlib import Path

import numpy as np
from skyfield.api import Star
from skyfield.magnitudelib import planetary_magnitude

from . import plate

CATALOG_FILE = Path(__file__).resolve().parents[2] / "data" / "catalog.json"
# 一覧に出す太陽系の天体。(キー, 名前, 天体暦の名前)
PLANETS = [("moon", "月", "moon"), ("mercury", "水星", "mercury"), ("venus", "金星", "venus"),
           ("mars", "火星", "mars"), ("jupiter", "木星", "jupiter barycenter"),
           ("saturn", "土星", "saturn barycenter"), ("uranus", "天王星", "uranus barycenter"),
           ("neptune", "海王星", "neptune barycenter")]


def normalize(text):
    """名前の照合用。全角と半角、大文字と小文字、空白の違いを無視する。"""
    return "".join(unicodedata.normalize("NFKC", str(text)).lower().split())


@lru_cache(maxsize=4)
def load(path=CATALOG_FILE):
    """(天体の一覧, 名前から引く辞書)。ファイルがなければ両方とも空。"""
    try:
        objects = json.loads(Path(path).read_text(encoding="utf-8"))["objects"]
    except FileNotFoundError:
        return [], {}
    index = {}
    # 同じ名前を持つ天体は、明るい方を引く
    for o in sorted(objects, key=lambda o: 99 if o["mag"] is None else o["mag"]):
        for name in [o["key"], o["label"], *o["aliases"]]:
            index.setdefault(normalize(name), o)
    return objects, index


def find(name):
    return load()[1].get(normalize(name))


def _row(entry, az, alt, kind):
    return {"key": entry["key"], "label": entry["label"], "type": kind, "mag": entry.get("mag"),
            "az": round(float(az), 1), "alt": round(float(alt), 1), "messier": entry.get("messier", False),
            "sep": entry.get("sep"), "size": entry.get("size"), "names": " ".join(entry.get("aliases", []))}


def visible_objects(sky, mask, max_alt, time=None):
    """見えている空の範囲（方位の扇と高度の下限）と、導入できる高度の上限に入る天体。"""
    time = sky.now() if time is None else time
    observer = sky.site.at(time)

    def inside(az, alt):
        return mask["min_alt"] <= alt <= max_alt and plate.visible(mask, az)

    rows = []
    for key, label, body in PLANETS:
        apparent = observer.observe(sky.ephemeris[body]).apparent()
        alt, az, _ = apparent.altaz(temperature_C=10.0, pressure_mbar=1013.25)
        if not inside(float(az.degrees), float(alt.degrees)):
            continue
        mag = None
        if key != "moon":
            value = float(planetary_magnitude(apparent))
            mag = None if math.isnan(value) else round(value, 1)
        rows.append(_row({"key": key, "label": label, "mag": mag}, az.degrees, alt.degrees, "planet"))
    objects = load()[0]
    if objects:
        stars = Star(ra_hours=np.array([o["ra"] / 15.0 for o in objects]),
                     dec_degrees=np.array([o["dec"] for o in objects]))
        alt, az, _ = observer.observe(stars).apparent().altaz(temperature_C=10.0, pressure_mbar=1013.25)
        rows += [_row(o, a, h, o["type"]) for o, a, h in zip(objects, az.degrees, alt.degrees) if inside(a, h)]
    return rows
