"""Precalcola le feature T5 di ~30 istruzioni di esempio (test_main), cosi' la demo parte senza caricare il T5.

Uso: python -m m1p_v2.build_presets --t5 docs/models/t5_encoder_full.onnx
(il T5 va ricomposto dai pezzi: vedi sotto, lo faccio in automatico)
"""
import argparse
import json
from collections import defaultdict
from pathlib import Path

import numpy as np
import onnxruntime as ort
from transformers import AutoTokenizer

from m1p_v2.data import DATI


def t5_dai_pezzi(md):
    dati = b""
    i = 0
    while (md / f"t5_encoder.onnx.part{i}").exists():
        dati += (md / f"t5_encoder.onnx.part{i}").read_bytes()
        i += 1
    return ort.InferenceSession(dati)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--docs", default="docs")
    ap.add_argument("--per-op", type=int, default=3)
    a = ap.parse_args()
    docs = Path(a.docs)

    per_op = defaultdict(dict)
    with open(DATI / "dataset_test_main.jsonl", encoding="utf-8") as f:
        for riga in f:
            r = json.loads(riga)
            if r.get("text_source") != "template":
                continue
            p = r["program"]
            ops = "+".join(q["op"] for q in p["parts"]) if p["op"] == "AND" else p["op"]
            t = r["text"]
            if 15 <= len(t) <= 70 and t not in per_op[ops]:
                per_op[ops][t] = 1
    testi = []
    for ops, d in sorted(per_op.items()):
        cand = sorted(d, key=lambda s: (len(s), s))
        # prendi frasi spaziate per varieta' (non solo le piu' corte)
        passo = max(1, len(cand) // a.per_op)
        testi += cand[::passo][:a.per_op]
    print(len(per_op), "tipi di operazione;", len(testi), "frasi")
    for t in testi:
        print(" -", t)

    tok = AutoTokenizer.from_pretrained(docs / "models" / "tok")
    s = t5_dai_pezzi(docs / "models")
    vett, offset = [], [0]
    for t in testi:
        x = tok([t], return_tensors="np")
        h = s.run(None, {"input_ids": x["input_ids"].astype(np.int64),
                         "attention_mask": x["attention_mask"].astype(np.int64)})[0][0]
        vett.append(h.astype(np.float16))
        offset.append(offset[-1] + len(h))
    tutti = np.concatenate(vett)
    (docs / "data" / "presets.bin").write_bytes(tutti.tobytes())
    (docs / "data" / "presets.json").write_text(
        json.dumps({"texts": testi, "offsets": offset, "dim": int(tutti.shape[1])}, ensure_ascii=False), encoding="utf-8")
    print("presets.bin KB", round(tutti.nbytes / 1024))


if __name__ == "__main__":
    main()
