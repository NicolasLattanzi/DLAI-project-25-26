"""Esporta l'encoder di Flan-T5-base in ONNX (+ tokenizer.json) per la demo nel browser.

Uso:  python -m m1p_v2.export_t5 --out docs/models
Produce: t5_encoder.onnx (fp32), t5_encoder_int8.onnx, tokenizer.json
"""
import argparse
from pathlib import Path

import numpy as np
import torch
from torch import nn
from transformers import AutoTokenizer, T5EncoderModel

MODELLO = "google/flan-t5-base"
REVISIONE = "7bcac572ce56db69c1ea7c8af255c5d7c9672fc2"


class Encoder(nn.Module):
    def __init__(self, rete):
        super().__init__()
        self.rete = rete

    def forward(self, input_ids, attention_mask):
        return self.rete(input_ids=input_ids, attention_mask=attention_mask).last_hidden_state


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="docs/models")
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)

    tok = AutoTokenizer.from_pretrained(MODELLO, revision=REVISIONE)
    rete = T5EncoderModel.from_pretrained(MODELLO, revision=REVISIONE, dtype=torch.float32).eval()
    tok.save_pretrained(out / "tok")  # contiene tokenizer.json
    t = tok(["Remove one of the monsters, then replace the water with floor", "Add a pit"],
            padding=True, return_tensors="pt")
    enc = Encoder(rete).eval()
    f32 = out / "t5_encoder.onnx"
    torch.onnx.export(
        enc, (t.input_ids, t.attention_mask), f32, opset_version=17, dynamo=False,
        input_names=["input_ids", "attention_mask"], output_names=["last_hidden_state"],
        dynamic_axes={"input_ids": {0: "b", 1: "l"}, "attention_mask": {0: "b", 1: "l"},
                      "last_hidden_state": {0: "b", 1: "l"}},
    )
    import onnxruntime as ort
    from onnxruntime.quantization import QuantType, quantize_dynamic

    i8 = out / "t5_encoder_int8.onnx"
    quantize_dynamic(str(f32), str(i8), weight_type=QuantType.QInt8)

    frasi = ["Remove all the enemies", "Add a pit next to the stairs", "Replace the water with floor, then add a key"]
    for nome, p in (("fp32", f32), ("int8", i8)):
        s = ort.InferenceSession(str(p))
        diff = 0.0
        for fr in frasi:
            x = tok([fr], return_tensors="pt")
            with torch.no_grad():
                ref = rete(input_ids=x.input_ids, attention_mask=x.attention_mask).last_hidden_state.numpy()
            got = s.run(None, {"input_ids": x.input_ids.numpy(), "attention_mask": x.attention_mask.numpy()})[0]
            diff = max(diff, float(np.abs(got - ref).max()))
        print(nome, "max |diff|:", diff, "size MB:", round(p.stat().st_size / 1e6, 1))


if __name__ == "__main__":
    main()
