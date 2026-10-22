"""Fold RF-DETR preprocessing into the ONNX graph, so clients send raw uint8 frames.

Before: client sends float32 [1,3,576,576] (4 MB). After: client sends uint8 [1,H,W,3] at camera
resolution (D1 = 1 MB); the graph casts, resizes, normalises. Pure graph ops, no server-side code.

    uv run --no-project --with onnx python inference/tools/add_preprocess.py <model.onnx> <out.onnx>
"""

from __future__ import annotations

import hashlib
import sys
from pathlib import Path

import numpy as np
import onnx
from onnx import TensorProto, compose, helper, numpy_helper

SIZE = 576
MEAN = np.array([0.485, 0.456, 0.406], np.float32).reshape(1, 3, 1, 1)
STD = np.array([0.229, 0.224, 0.225], np.float32).reshape(1, 3, 1, 1)


def preprocess_graph(opset: int) -> onnx.ModelProto:
    inits = [
        numpy_helper.from_array(np.array([1, 3, SIZE, SIZE], np.int64), "pp_sizes"),
        numpy_helper.from_array(np.array(255.0, np.float32), "pp_255"),
        numpy_helper.from_array(MEAN, "pp_mean"),
        numpy_helper.from_array(STD, "pp_std"),
    ]
    nodes = [
        helper.make_node("Cast", ["frame"], ["pp_f"], to=TensorProto.FLOAT),
        helper.make_node("Transpose", ["pp_f"], ["pp_nchw"], perm=[0, 3, 1, 2]),
        helper.make_node("Resize", ["pp_nchw", "", "", "pp_sizes"], ["pp_rs"], mode="linear",
                         coordinate_transformation_mode="half_pixel"),
        helper.make_node("Div", ["pp_rs", "pp_255"], ["pp_01"]),
        helper.make_node("Sub", ["pp_01", "pp_mean"], ["pp_c"]),
        helper.make_node("Div", ["pp_c", "pp_std"], ["pp_out"]),
    ]
    g = helper.make_graph(
        nodes, "rfdetr_preprocess",
        [helper.make_tensor_value_info("frame", TensorProto.UINT8, [1, "height", "width", 3])],
        [helper.make_tensor_value_info("pp_out", TensorProto.FLOAT, [1, 3, SIZE, SIZE])],
        inits,
    )
    return helper.make_model(g, opset_imports=[helper.make_opsetid("", opset)])


def main() -> None:
    src, dst = Path(sys.argv[1]), Path(sys.argv[2])
    model = onnx.load(src)
    opset = next(o.version for o in model.opset_import if o.domain in ("", "ai.onnx"))
    pre = preprocess_graph(opset)
    pre.ir_version = model.ir_version
    merged = compose.merge_models(pre, model, io_map=[("pp_out", "input")])
    onnx.checker.check_model(merged)
    onnx.save(merged, dst)
    sha = hashlib.sha256(dst.read_bytes()).hexdigest()
    dst.with_name(dst.name + ".sha256").write_text(f"{sha}  {dst.name}\n")
    print(f"{dst} sha256={sha}")


if __name__ == "__main__":
    main()
