"""Prova varianti di quantizzazione int8 dell'encoder T5 (ricostruito dai pezzi in docs/models)."""
import sys
from pathlib import Path

import onnx
from onnxruntime.quantization import QuantType, quantize_dynamic

md = Path("docs/models")
out = Path(sys.argv[1])
out.mkdir(parents=True, exist_ok=True)
full = out / "t5_fp32.onnx"
if not full.exists():
    with open(full, "wb") as f:
        for i in range(10):
            p = md / f"t5_encoder.onnx.part{i}"
            if not p.exists():
                break
            f.write(p.read_bytes())

m = onnx.load(str(full))
gather = [n.name for n in m.graph.node if n.op_type == "Gather"]
print("Gather nodes:", gather[:5], len(gather))

quantize_dynamic(str(full), str(out / "t5_pc.onnx"), weight_type=QuantType.QInt8, per_channel=True)
quantize_dynamic(str(full), str(out / "t5_pc_nogather.onnx"), weight_type=QuantType.QInt8, per_channel=True,
                 nodes_to_exclude=gather)
for f in sorted(out.glob("*.onnx")):
    print(f.name, round(f.stat().st_size / 1e6, 1), "MB")
