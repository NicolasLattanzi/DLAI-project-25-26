"""Valuta la pipeline ONNX completa (stessa logica che andra' in JS) su test_main.

Confronta T5 fp32 vs int8. Uso:
  python -m m1p_v2.eval_onnx --n 300 --models docs/models
"""
import argparse
import json
import time
from pathlib import Path

import numpy as np
import onnxruntime as ort
from transformers import AutoTokenizer

from leveledit.evaluate import is_correct
from m1p_v2.data import DATI, INDICE, TIPI, NIENTE, file_vettori, per_cella


def softmax_ok(x):
    return 1 / (1 + np.exp(-x))


def a_giri(sm, celle, perc_logits, testo, tau, max_giri=80):
    """Equivalente numpy di m1p_v2.evaluate.a_giri per un solo esempio."""
    perc = perc_logits.argmax(-1)
    bozza = np.full((1, 80), NIENTE, dtype=np.int64)
    pad = np.zeros((1, testo.shape[1]), dtype=bool)
    giri = 0
    while True:
        m, n = sm.run(None, {"celle": celle, "perc_logits": perc_logits, "testo": testo, "pad": pad, "bozza": bozza})
        s = softmax_ok(m[0].astype(np.float64))
        s[bozza[0] != NIENTE] = -1.0
        c = int(s.argmax())
        if not (s[c] > tau and giri < max_giri):
            break
        bozza[0, c] = int(n[0, c].argmax())
        giri += 1
    dopo = np.where(bozza[0] != NIENTE, bozza[0], perc[0])
    return dopo, giri


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=300)
    ap.add_argument("--models", default="docs/models")
    ap.add_argument("--file", default="test_main")
    ap.add_argument("--t5", nargs="+", required=True, help="nome=percorso.onnx")
    a = ap.parse_args()
    md = Path(a.models)
    meta = json.loads((md / "meta.json").read_text())
    tau = meta["tau"]

    rec = []
    with open(DATI / f"dataset_{a.file}.jsonl", encoding="utf-8") as f:
        for riga in f:
            rec.append(json.loads(riga))
    rng = np.random.default_rng(0)
    rec = [rec[i] for i in rng.choice(len(rec), min(a.n, len(rec)), replace=False)]

    z = np.load(DATI / "images.npz")
    ids = [str(i) for i in z["ids"]]
    pos = {s: k for k, s in enumerate(ids)}
    imgs = z["images"]
    feats = np.load(file_vettori(2), mmap_mode="r")
    tok = AutoTokenizer.from_pretrained(md / "tok")

    sp = ort.InferenceSession(str(md / "percezione.onnx"))
    sm = ort.InferenceSession(str(md / "modifica.onnx"))
    t5 = {}
    for spec in a.t5:
        nome, p = spec.split("=", 1)
        t5[nome] = ort.InferenceSession(p)

    ok = {k: 0 for k in t5}
    giri_tot = {k: 0 for k in t5}
    t0 = time.time()
    for j, r in enumerate(rec):
        if j % 10 == 0:
            print(f"{j}/{len(rec)} {time.time() - t0:.0f}s", ok, flush=True)
        k = pos[r["base_id"]]
        celle = per_cella(np.asarray(feats[k:k + 1]).astype(np.float32), 2)
        im = imgs[k]
        pixel = im.reshape(8, 16, 10, 16, 3).transpose(0, 2, 4, 1, 3).reshape(1, 80, 3, 16, 16).astype(np.float32)
        pl = sp.run(None, {"celle": celle, "pixel": pixel})[0]
        t = tok([r["text"]], return_tensors="np")
        for nome, s in t5.items():
            testo = s.run(None, {"input_ids": t["input_ids"].astype(np.int64),
                                 "attention_mask": t["attention_mask"].astype(np.int64)})[0]
            dopo, g = a_giri(sm, celle, pl, testo, tau)
            ok[nome] += bool(is_correct(r, [TIPI[i] for i in dopo]))
            giri_tot[nome] += g
    n = len(rec)
    print(f"{n} esempi in {time.time() - t0:.0f}s")
    for nome in t5:
        print(f"{nome}: successo {ok[nome] / n:.3f}  giri medi {giri_tot[nome] / n:.2f}")


if __name__ == "__main__":
    main()
