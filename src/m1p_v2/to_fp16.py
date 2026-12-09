"""Dimezza il peso del modello ONNX: pesi float32 grandi salvati in fp16 + Cast a fp32 a runtime.
Il calcolo resta in fp32 (solo i pesi sono arrotondati a fp16)."""
import sys
from pathlib import Path

import numpy as np
import onnx
from onnx import TensorProto, helper, numpy_helper

src, dst = Path(sys.argv[1]), Path(sys.argv[2])
m = onnx.load(str(src))
nuovi_nodi, init_nuovi, tolti = [], [], set()
for t in m.graph.initializer:
    if t.data_type == TensorProto.FLOAT and int(np.prod(t.dims)) >= 1024:
        a = numpy_helper.to_array(t)
        assert np.abs(a).max() < 65000, t.name
        n16 = t.name + "__fp16"
        init_nuovi.append(numpy_helper.from_array(a.astype(np.float16), n16))
        nuovi_nodi.append(helper.make_node("Cast", [n16], [t.name], to=TensorProto.FLOAT, name=t.name + "__cast"))
        tolti.add(t.name)
keep = [t for t in m.graph.initializer if t.name not in tolti]
del m.graph.initializer[:]
m.graph.initializer.extend(keep + init_nuovi)
nodi = list(m.graph.node)
del m.graph.node[:]
m.graph.node.extend(nuovi_nodi + nodi)
onnx.save(m, str(dst))
print("convertiti", len(tolti), "tensori;", round(dst.stat().st_size / 1e6, 1), "MB")
