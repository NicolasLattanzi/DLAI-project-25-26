"""Prepara i dati della demo web in docs/:
  - docs/models/t5_encoder.onnx.partN  (fp32 diviso in pezzi < 100 MB, per i limiti di GitHub)
  - docs/data/rooms.json, feats.bin (float16 [N,80,1536]), images.bin (uint8 [N,128,160,3])

Uso:  python -m m1p_v2.build_demo_data --per-biome 10
"""
import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

from m1p_v2.data import DATI, TIPI, file_vettori, per_cella

PEZZO = 90 * 1024 * 1024


def _door_slot(y, x):
    """Restituisce (lato, (y0, x0), (y1, x1)) per una porta centrata sul bordo, o None."""
    if y == 0 and x in (4, 5):
        return "T", (0, 4), (0, 5)
    if y == 7 and x in (4, 5):
        return "B", (7, 4), (7, 5)
    if x == 0 and y in (3, 4):
        return "L", (3, 0), (4, 0)
    if x == 9 and y in (3, 4):
        return "R", (3, 9), (4, 9)
    return None


def _flip_pair(raw0, raw1, side):
    """Specchia una coppia di tile 16x16 per ottenere il lato opposto (L<->R o T<->B)."""
    a = np.frombuffer(raw0, np.uint8).reshape(16, 16, 3)
    b = np.frombuffer(raw1, np.uint8).reshape(16, 16, 3)
    if side in ("L", "R"):
        return a[:, ::-1, :].tobytes(), b[:, ::-1, :].tobytes()
    return a[::-1, :, :].tobytes(), b[::-1, :, :].tobytes()


def build_tiles(docs, immagini, pos, scelte):
    gruppi = {r["gfx_group"] for r in scelte}
    biomi = {r["biome"] for r in scelte}
    c_grp = defaultdict(lambda: defaultdict(Counter))
    c_bio = defaultdict(lambda: defaultdict(Counter))
    c_all = defaultdict(Counter)
    d_grp = defaultdict(lambda: defaultdict(lambda: defaultdict(Counter)))
    d_bio = defaultdict(lambda: defaultdict(lambda: defaultdict(Counter)))
    d_all = defaultdict(lambda: defaultdict(Counter))
    with open(DATI / "rooms.jsonl", encoding="utf-8") as f:
        for riga in f:
            r = json.loads(riga)
            if r["split"] != "train" or r["id"] not in pos:
                continue
            im = immagini[pos[r["id"]]]
            g, b = r["gfx_group"], r["biome"]
            tipi = r["types"]
            for y in range(8):
                for x in range(10):
                    t = tipi[y][x]
                    raw = im[y * 16:(y + 1) * 16, x * 16:(x + 1) * 16].tobytes()
                    if g in gruppi:
                        c_grp[g][t][raw] += 1
                    if b in biomi:
                        c_bio[b][t][raw] += 1
                    c_all[t][raw] += 1
                    if t in (".O", "DK"):
                        slot = _door_slot(y, x)
                        if slot is not None:
                            side, (y0, x0), (y1, x1) = slot
                            pair = (im[y0 * 16:(y0 + 1) * 16, x0 * 16:(x0 + 1) * 16].tobytes(),
                                    im[y1 * 16:(y1 + 1) * 16, x1 * 16:(x1 + 1) * 16].tobytes())
                            if g in gruppi:
                                d_grp[g][t][side][pair] += 1
                            if b in biomi:
                                d_bio[b][t][side][pair] += 1
                            d_all[t][side][pair] += 1

    pool, idx_of = [], {}

    def put(raw):
        if raw not in idx_of:
            idx_of[raw] = len(pool)
            pool.append(raw)
        return idx_of[raw]

    def pack_doors(d_map):
        opp = {"L": "R", "R": "L", "T": "B", "B": "T"}
        out = {}
        for t, sides in sorted(d_map.items()):
            best = {s: cnt.most_common(1)[0][0] for s, cnt in sides.items() if cnt}
            for s, o in opp.items():
                if s not in best and o in best:
                    best[s] = _flip_pair(best[o][0], best[o][1], o)
            if best:
                out[t] = {s: [put(p[0]), put(p[1])] for s, p in sorted(best.items())}
        return out

    by_group = {g: {t: put(cnt.most_common(1)[0][0]) for t, cnt in d.items()} for g, d in sorted(c_grp.items())}
    by_biome = {b: {t: put(cnt.most_common(1)[0][0]) for t, cnt in d.items()} for b, d in sorted(c_bio.items())}
    glob = {t: put(cnt.most_common(1)[0][0]) for t, cnt in sorted(c_all.items())}
    doors = {
        "by_group": {g: pack_doors(d) for g, d in sorted(d_grp.items())},
        "by_biome": {b: pack_doors(d) for b, d in sorted(d_bio.items())},
        "global": pack_doors(d_all),
    }

    blob = b"".join(pool)
    (docs / "data" / "tiles.bin").write_bytes(blob)
    (docs / "data" / "tiles.json").write_text(
        json.dumps({"by_group": by_group, "by_biome": by_biome, "global": glob, "doors": doors}), encoding="utf-8")
    print(f"tiles: {len(pool)} unici, {len(blob) / 1024:.1f} KB")


def dividi(src, rimuovi=True):
    src = Path(src)
    dati = src.read_bytes()
    n = 0
    for i in range(0, len(dati), PEZZO):
        (src.parent / f"{src.name}.part{n}").write_bytes(dati[i:i + PEZZO])
        n += 1
    if rimuovi:
        src.unlink()
    return n


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--docs", default="docs")
    ap.add_argument("--per-biome", type=int, default=10)
    a = ap.parse_args()
    docs = Path(a.docs)
    (docs / "data").mkdir(parents=True, exist_ok=True)

    z = np.load(DATI / "images.npz")
    pos = {str(s): k for k, s in enumerate(z["ids"])}
    stanze = []
    with open(DATI / "rooms.jsonl", encoding="utf-8") as f:
        for riga in f:
            r = json.loads(riga)
            if r["split"] == "test" and r["source"] == "real" and r["id"] in pos:
                stanze.append(r)
    per_bioma = defaultdict(list)
    for r in stanze:
        per_bioma[r["biome"]].append(r)
    scelte = []
    for b, lst in sorted(per_bioma.items()):
        passo = max(1, len(lst) // a.per_biome)
        scelte += lst[::passo][:a.per_biome]

    feats = np.load(file_vettori(2), mmap_mode="r")
    idx = [pos[r["id"]] for r in scelte]
    celle = per_cella(np.stack([np.asarray(feats[k]) for k in idx]).astype(np.float32), 2).astype(np.float16)
    imm = np.ascontiguousarray(z["images"][idx]).astype(np.uint8)
    (docs / "data" / "feats.bin").write_bytes(celle.tobytes())
    (docs / "data" / "images.bin").write_bytes(imm.tobytes())
    rooms = [{"id": r["id"], "biome": r["biome"], "gfx_group": r["gfx_group"],
              "types": [t for riga in r["types"] for t in riga]} for r in scelte]
    (docs / "data" / "rooms.json").write_text(json.dumps(
        {"tipi": TIPI, "rooms": rooms, "shape_feats": list(celle.shape), "shape_images": list(imm.shape)}),
        encoding="utf-8")
    print(len(rooms), "stanze;", {b: sum(r["biome"] == b for r in rooms) for b in per_bioma})
    print("feats MB", round(celle.nbytes / 1e6, 1), "images MB", round(imm.nbytes / 1e6, 1))
    build_tiles(docs, z["images"], pos, scelte)

    t5 = docs / "models" / "t5_encoder.onnx"
    if t5.exists():
        print("t5 pezzi:", dividi(t5))


if __name__ == "__main__":
    main()
