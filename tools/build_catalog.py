#!/usr/bin/env python3
"""Stellarium のデータファイルから、天体検索に使う data/catalog.json を作る。

Stellarium 本体は起動しない。`sudo apt install stellarium`（データだけなら stellarium-data）のあと、
このスクリプトを一度実行する。Stellarium を更新したときは作り直す。
データは Stellarium のもの（GPL-2+、星表ごとの出典あり）なので、作ったファイルはリポジトリに入れない。

ファイルの形式は Stellarium v25.4 の Nebula::readDSO と ZoneArray / Star1 に合わせている。
"""
import argparse
import gzip
import json
import math
import re
import struct
import time
from pathlib import Path

DSO_VERSION = "3.22"
STAR_EPOCH_JD = 2457389.0  # 恒星の位置の元期（J2016.0）
DSO_MAG_LIMIT = 11.0       # これより明るい星雲・星団・銀河と、メシエ天体を入れる
STAR_MAG_LIMIT = 5.0
DOUBLE_MAG_LIMIT = 6.0     # 二重星はこの等級まで入れる
DOUBLE_SEP = (2.0, 120.0)  # 二重星として扱う離角（秒角）。これより近いと分けにくく、遠いと別の星に見える

# Nebula::NebulaType の番号を、画面で使う種類にまとめる
DSO_TYPES = {"galaxy": (0, 1, 2, 3, 20, 21), "open": (5, 6, 8, 9, 16), "globular": (7,),
             "planetary": (11,), "nebula": (10, 12, 13, 14, 15, 17, 18, 19)}
TYPE_OF = {number: name for name, numbers in DSO_TYPES.items() for number in numbers}


def read_translations(path):
    """Qt の .qm から、原文を渡すと訳（なければ None）を返す関数を作る。"""
    if not path.exists():
        return lambda source: None
    data = path.read_bytes()
    position, sections = 16, {}
    while position < len(data):
        tag, length = struct.unpack_from(">BI", data, position)
        position += 5
        sections[tag] = data[position:position + length]
        position += length
    hashes, messages = sections[0x42], sections[0x69]
    offsets = {}
    for i in range(0, len(hashes), 8):
        key, offset = struct.unpack_from(">II", hashes, i)
        offsets.setdefault(key, []).append(offset)

    def elf_hash(text):
        value = 0
        for byte in text:
            value = ((value << 4) + byte) & 0xffffffff
            high = value & 0xf0000000
            value = (value ^ (high >> 24)) & ~high & 0xffffffff
        return value or 1

    def translate(source):
        for offset in offsets.get(elf_hash(source.encode()), []):
            position, translation, original = offset, None, None
            while position < len(messages):
                tag = messages[position]
                position += 1
                if tag == 1:  # 終わり
                    break
                length = struct.unpack_from(">I", messages, position)[0]
                position += 4
                value = messages[position:position + length]
                position += length
                if tag == 3:
                    translation = value.decode("utf-16-be")
                elif tag == 6:
                    original = value.decode("utf-8", "replace")
            if translation and original in (None, source):
                return translation
        return None

    return translate


class Reader:
    """QDataStream の読み取り（float は 8 バイト、文字列は長さつきの UTF-16BE）。"""

    def __init__(self, data):
        self.data, self.position = data, 0

    def _unpack(self, fmt):
        value = struct.unpack_from(fmt, self.data, self.position)[0]
        self.position += struct.calcsize(fmt)
        return value

    def uint(self):
        return self._unpack(">I")

    def double(self):
        return self._unpack(">d")

    def string(self):
        length = self.uint()
        if length == 0xffffffff:
            return ""
        value = self.data[self.position:self.position + length].decode("utf-16-be")
        self.position += length
        return value


def read_dso(path):
    reader = Reader(gzip.decompress(path.read_bytes()))
    version, _edition = reader.string(), reader.string()
    if version != DSO_VERSION:
        raise SystemExit(f"{path} の版 {version} には対応していません（対応は {DSO_VERSION}）")
    while reader.position < len(reader.data):
        reader.uint()
        ra, dec, bmag, vmag = (reader.double() for _ in range(4))
        kind = reader.uint()
        reader.string()
        major, minor = reader.double(), reader.double()
        reader.uint()
        for _ in range(6):
            reader.double()
        # NGC, IC, M, C, B, Sh2, VdB, RCW, LDN, LBN, Cr, Mel, PGC, UGC
        numbers = [reader.uint() for _ in range(14)]
        reader.string()
        reader.uint(), reader.uint()
        for _ in range(7):
            reader.string()
        for _ in range(5):
            reader.uint()
        yield {"ra": math.degrees(ra), "dec": math.degrees(dec), "bmag": bmag, "vmag": vmag, "kind": kind,
               "size": max(major, minor) * 60, "ngc": numbers[0], "ic": numbers[1], "m": numbers[2],
               "c": numbers[3], "mel": numbers[11]}


NAME_LINE = re.compile(r'_\("(.*?)"')


def read_dso_names(path):
    """names.dat の通称。{("M", "31"): ["Andromeda Galaxy", ...]}"""
    names = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        match = NAME_LINE.search(line)
        if line.startswith("#") or not match:
            continue
        names.setdefault((line[:5].strip(), line[5:20].strip()), []).append(match.group(1))
    return names


def build_dso(root, translate):
    names = read_dso_names(root / "nebulae/default/names.dat")
    objects = []
    for r in read_dso(root / "nebulae/default/catalog.dat"):
        mag = r["vmag"] if r["vmag"] < 30 else r["bmag"] if r["bmag"] < 30 else None
        ids = [(prefix, str(r[field])) for prefix, field in
               (("M", "m"), ("NGC", "ngc"), ("IC", "ic"), ("C", "c"), ("MEL", "mel")) if r[field]]
        if not ids or not (r["m"] or (mag is not None and mag <= DSO_MAG_LIMIT)):
            continue
        codes = [f"M{n}" if p == "M" else f"{'Mel' if p == 'MEL' else p} {n}" for p, n in ids]
        english = [name for i in ids for name in names.get((i[0], i[1]), [])]
        # 訳のある通称を先に探す
        common = next((t for t in map(translate, english) if t), english[0] if english else None)
        aliases = codes + english + [t for t in map(translate, english) if t]
        objects.append({
            "key": codes[0].lower().replace(" ", ""), "label": f"{codes[0]} {common}" if common else codes[0],
            "type": TYPE_OF.get(r["kind"], "other"), "messier": bool(r["m"]),
            "ra": round(r["ra"], 5), "dec": round(r["dec"], 5),
            "mag": None if mag is None else round(mag, 2), "size": round(r["size"], 1) or None,
            "aliases": sorted(set(aliases))})
    return objects


def read_hip_stars(path):
    """stars_0 の Hipparcos の星（48 バイトの Star1）。固有運動は今の年まで進める。"""
    data = path.read_bytes()
    magic, kind, major, _minor, level, _mag_min, epoch = struct.unpack_from("<6If", data, 0)
    if magic != 0x835f040a or kind != 0 or major != 0 or abs(epoch - STAR_EPOCH_JD) > 1:
        raise SystemExit(f"{path} の形式には対応していません")
    zones = 20 * 4 ** level + 1
    counts = struct.unpack_from(f"<{zones}I", data, 28)
    start = 28 + 4 * zones
    if start + 48 * sum(counts) != len(data):
        raise SystemExit(f"{path} の大きさが形式と合いません")
    years = (time.time() / 86400 + 2440587.5 - STAR_EPOCH_JD) / 365.25
    uas = math.radians(1 / 3600e6)
    for offset in range(start, len(data), 48):
        x = struct.unpack_from("<3i", data, offset + 8)
        dx = struct.unpack_from("<3i", data, offset + 20)
        vmag = struct.unpack_from("<h", data, offset + 34)[0] / 1000
        hip = int.from_bytes(data[offset + 45:offset + 48], "little") >> 5
        if not hip:
            continue
        v = [a / 2e9 + b * uas * years for a, b in zip(x, dx)]
        norm = math.sqrt(sum(c * c for c in v))
        yield hip, math.degrees(math.atan2(v[1], v[0])) % 360, math.degrees(math.asin(v[2] / norm)), vmag


def read_star_names(path):
    names = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        number, _, rest = line.partition("|")
        match = NAME_LINE.search(rest)
        if number.strip().isdigit() and match:
            names.setdefault(int(number), []).append(match.group(1))
    return names


def read_designations(path):
    """name.fab のバイエル符号とフラムスティード番号。{HIP: ["α Lyr", "3 Lyr"]}"""
    names = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        number, _, rest = line.partition("|")
        if number.strip().isdigit() and rest.strip():
            names.setdefault(int(number), []).append(rest.strip().replace("_", " "))
    return names


def read_doubles(path):
    """wds_hip_part.dat（HIP、WDS 番号、観測年、位置角、離角）。{HIP: 離角}"""
    doubles = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        fields = line.split("\t")
        try:
            hip, separation = int(fields[0]), float(fields[4])
        except (ValueError, IndexError):
            continue
        if DOUBLE_SEP[0] <= separation <= DOUBLE_SEP[1]:
            doubles[hip] = separation
    return doubles


def build_stars(root, translate):
    stars = root / "stars/hip_gaia3"
    common = read_star_names(root / "skycultures/common_star_names.fab")
    designations = read_designations(stars / "name.fab")
    doubles = read_doubles(stars / "wds_hip_part.dat")
    objects = {}
    for hip, ra, dec, mag in read_hip_stars(next(stars.glob("stars_0_*.cat"))):
        double = doubles.get(hip)
        if not (mag <= STAR_MAG_LIMIT or (double and mag <= DOUBLE_MAG_LIMIT)):
            continue
        english = common.get(hip, [])
        japanese = [t for t in map(translate, english) if t]
        codes = designations.get(hip, [])
        label = (japanese or english or codes or [f"HIP {hip}"])[0]
        entry = {"key": f"hip{hip}", "label": label, "type": "star", "messier": False,
                 "ra": round(ra, 5), "dec": round(dec, 5), "mag": round(mag, 2), "sep": double,
                 "aliases": sorted(set([f"HIP {hip}"] + english + japanese + codes))}
        # 重星の成分が同じ HIP 番号で並ぶときは、明るい方を残す
        if entry["key"] not in objects or mag < objects[entry["key"]]["mag"]:
            objects[entry["key"]] = entry
    return list(objects.values())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stellarium", type=Path, default=Path("/usr/share/stellarium"))
    parser.add_argument("--output", type=Path, default=Path(__file__).resolve().parents[1] / "data/catalog.json")
    args = parser.parse_args()
    if not (args.stellarium / "nebulae/default/catalog.dat").exists():
        raise SystemExit(f"{args.stellarium} に Stellarium のデータがありません")
    translate = read_translations(args.stellarium / "translations/stellarium-sky/ja.qm")
    objects = build_stars(args.stellarium, translate) + build_dso(args.stellarium, translate)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    tmp = args.output.with_suffix(".tmp")
    tmp.write_text(json.dumps({"source": "Stellarium", "built": time.strftime("%Y-%m-%d"), "objects": objects},
                              ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    tmp.replace(args.output)
    counts = {}
    for o in objects:
        counts[o["type"]] = counts.get(o["type"], 0) + 1
    print(f"{args.output}: {len(objects)} 件 {counts}、メシエ {sum(o['messier'] for o in objects)}、"
          f"二重星 {sum(bool(o.get('sep')) for o in objects)}")


if __name__ == "__main__":
    main()
