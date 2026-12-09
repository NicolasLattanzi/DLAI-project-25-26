"""Esporta M1Pv2 in due grafi ONNX per la demo nel browser.

  percezione.onnx : (celle[B,80,D], pixel[B,80,3,16,16] uint8->float 0..255) -> perc_logits[B,80,T]
  modifica.onnx   : (celle, perc_logits, testo[B,L,768], pad[B,L] bool, bozza[B,80] int64)
                    -> mod_logits[B,80], nuovo_logits[B,80,T]

Il ciclo a giri (a_giri in evaluate.py) resta fuori dal grafo e va riscritto in JS.
Uso:  python -m m1p_v2.export_onnx --ck src/m1p_v2/best.pt --out docs/models
"""
import argparse
import json
from pathlib import Path

import numpy as np
import torch
from torch import nn

from m1p_v2.model import da_config


class CrossAtt(nn.Module):
    """Equivalente a nn.MultiheadAttention (batch_first, eval) ma con lunghezza testo dinamica in ONNX."""

    def __init__(self, mha):
        super().__init__()
        self.h = mha.num_heads
        self.d = mha.embed_dim
        self.w = nn.Parameter(mha.in_proj_weight.detach().clone(), requires_grad=False)
        self.b = nn.Parameter(mha.in_proj_bias.detach().clone(), requires_grad=False)
        self.out = mha.out_proj

    def forward(self, q, k, v, key_padding_mask=None, need_weights=False):
        d, h = self.d, self.h
        dh = d // h
        Q = torch.nn.functional.linear(q, self.w[:d], self.b[:d])
        K = torch.nn.functional.linear(k, self.w[d:2 * d], self.b[d:2 * d])
        V = torch.nn.functional.linear(v, self.w[2 * d:], self.b[2 * d:])
        Q = Q.reshape(Q.shape[0], Q.shape[1], h, dh).transpose(1, 2)
        K = K.reshape(K.shape[0], K.shape[1], h, dh).transpose(1, 2)
        V = V.reshape(V.shape[0], V.shape[1], h, dh).transpose(1, 2)
        s = torch.matmul(Q, K.transpose(-1, -2)) / (dh ** 0.5)
        if key_padding_mask is not None:
            s = s + key_padding_mask[:, None, None, :].to(s.dtype) * -1e9
        y = torch.matmul(torch.softmax(s, dim=-1), V)
        y = y.transpose(1, 2).reshape(y.shape[0], y.shape[2], d)
        return self.out(y), None


class Percezione(nn.Module):
    def __init__(self, m):
        super().__init__()
        self.m = m

    def forward(self, celle, pixel):
        return self.m.percepisci(celle, pixel)


class Modifica(nn.Module):
    def __init__(self, m):
        super().__init__()
        self.m = m

    def forward(self, celle, perc_logits, testo, pad, bozza):
        return self.m.modifica_da_stato(celle, perc_logits, testo, pad, bozza=bozza)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ck", default="src/m1p_v2/best.pt")
    ap.add_argument("--out", default="docs/models")
    ap.add_argument("--opset", type=int, default=17)
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)

    ck = torch.load(a.ck, map_location="cpu", weights_only=False)
    m = da_config(ck["conf"])
    m.load_state_dict(ck["state"])
    m.eval()
    with torch.no_grad():
        c = torch.randn(2, 80, ck["conf"]["modello"]["d_celle"])
        pl0 = m.percepisci(c, torch.randint(0, 256, (2, 80, 3, 16, 16)))
        t0 = torch.randn(2, 9, 768)
        z = torch.zeros(2, 9, dtype=torch.bool)
        z[1, 6:] = True
        bz = torch.full((2, 80), len(m.bozza.weight) - 1, dtype=torch.long)
        antes = m.modifica_da_stato(c, pl0, t0, z, bozza=bz)
    for b in m.blocchi:
        b.cross_att = CrossAtt(b.cross_att)
    with torch.no_grad():
        dopo = m.modifica_da_stato(c, pl0, t0, z, bozza=bz)
    print("equivalenza CrossAtt:", float((antes[0] - dopo[0]).abs().max()), float((antes[1] - dopo[1]).abs().max()))
    T = ck["conf"]["modello"]["tipi"] if "tipi" in ck["conf"]["modello"] else 29
    D = ck["conf"]["modello"]["d_celle"]
    niente = T  # NIENTE = len(TIPI)

    celle = torch.randn(2, 80, D)
    pixel = torch.randint(0, 256, (2, 80, 3, 16, 16)).float()
    testo = torch.randn(2, 9, 768)
    pad = torch.zeros(2, 9, dtype=torch.bool)
    bozza = torch.full((2, 80), niente, dtype=torch.long)
    bozza[:, 5] = 3

    perc = Percezione(m).eval()
    mod = Modifica(m).eval()
    with torch.no_grad():
        pl = perc(celle, pixel)

    torch.onnx.export(
        perc, (celle, pixel), out / "percezione.onnx", opset_version=a.opset, dynamo=False,
        input_names=["celle", "pixel"], output_names=["perc_logits"],
        dynamic_axes={"celle": {0: "b"}, "pixel": {0: "b"}, "perc_logits": {0: "b"}},
    )
    torch.onnx.export(
        mod, (celle, pl, testo, pad, bozza), out / "modifica.onnx", opset_version=a.opset, dynamo=False,
        input_names=["celle", "perc_logits", "testo", "pad", "bozza"],
        output_names=["mod_logits", "nuovo_logits"],
        dynamic_axes={"celle": {0: "b"}, "perc_logits": {0: "b"}, "testo": {0: "b", 1: "l"},
                      "pad": {0: "b", 1: "l"}, "bozza": {0: "b"},
                      "mod_logits": {0: "b"}, "nuovo_logits": {0: "b"}},
    )

    # verifica numerica contro PyTorch
    import onnxruntime as ort

    sp = ort.InferenceSession(str(out / "percezione.onnx"))
    sm = ort.InferenceSession(str(out / "modifica.onnx"))
    with torch.no_grad():
        ref_p = perc(celle, pixel)
        ref_m, ref_n = mod(celle, ref_p, testo, pad, bozza)
    got_p = sp.run(None, {"celle": celle.numpy(), "pixel": pixel.numpy()})[0]
    got_m, got_n = sm.run(None, {"celle": celle.numpy(), "perc_logits": ref_p.numpy(), "testo": testo.numpy(),
                                 "pad": pad.numpy(), "bozza": bozza.numpy()})
    # testo di lunghezza diversa (assi dinamici)
    t2, p2 = torch.randn(1, 14, 768), torch.zeros(1, 14, dtype=torch.bool)
    with torch.no_grad():
        r2 = mod(celle[:1], ref_p[:1], t2, p2, bozza[:1])[0]
    g2 = sm.run(None, {"celle": celle[:1].numpy(), "perc_logits": ref_p[:1].numpy(), "testo": t2.numpy(),
                       "pad": p2.numpy(), "bozza": bozza[:1].numpy()})[0]
    print("max |diff| percezione:", float(np.abs(got_p - ref_p.numpy()).max()))
    print("max |diff| modifica  :", float(np.abs(got_m - ref_m.numpy()).max()),
          float(np.abs(got_n - ref_n.numpy()).max()))
    print("max |diff| L=14      :", float(np.abs(g2 - r2.numpy()).max()))

    (out / "meta.json").write_text(json.dumps(
        {"tau": ck["tau"], "tipi": T, "d_celle": D, "niente": niente}), encoding="utf-8")
    for f in ("percezione.onnx", "modifica.onnx"):
        print(f, round((out / f).stat().st_size / 1e6, 1), "MB")


if __name__ == "__main__":
    main()
