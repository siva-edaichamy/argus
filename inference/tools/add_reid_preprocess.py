"""Fold OSNet-AIN preprocessing and L2 normalisation into its ONNX graph, so clients send uint8 crops.

Before: client sends float32 [n,3,256,128] normalised with ImageNet mean/std, gets raw 512-d features.
After: client sends uint8 [n,256,128,3] person crops (98 KB each) and gets unit-length fingerprints, so
cosine similarity is a dot product. Pure graph ops, no server-side code.

    uv run --no-project --with onnx python inference/tools/add_reid_preprocess.py <osnet.onnx> <out.onnx>
"""

from __future__ import annotations

import hashlib
import sys
from pathlib import Path

import numpy as np
import onnx
from onnx import TensorProto, compose, helper, numpy_helper

H, W = 256, 128
MEAN = np.array([0.485, 0.456, 0.406], np.float32).reshape(1, 3, 1, 1)
STD = np.array([0.229, 0.224, 0.225], np.float32).reshape(1, 3, 1, 1)


def pre_graph(opset: int) -> onnx.ModelProto:
    inits = [numpy_helper.from_array(np.array(255.0, np.float32), "pp_255"),
             numpy_helper.from_array(MEAN, "pp_mean"), numpy_helper.from_array(STD, "pp_std")]
    nodes = [
        helper.make_node("Cast", ["crops"], ["pp_f"], to=TensorProto.FLOAT),
        helper.make_node("Transpose", ["pp_f"], ["pp_nchw"], perm=[0, 3, 1, 2]),
        helper.make_node("Div", ["pp_nchw", "pp_255"], ["pp_01"]),
        helper.make_node("Sub", ["pp_01", "pp_mean"], ["pp_c"]),
        helper.make_node("Div", ["pp_c", "pp_std"], ["pp_out"]),
    ]
    g = helper.make_graph(nodes, "osnet_preprocess",
                          [helper.make_tensor_value_info("crops", TensorProto.UINT8, ["n", H, W, 3])],
                          [helper.make_tensor_value_info("pp_out", TensorProto.FLOAT, ["n", 3, H, W])], inits)
    return helper.make_model(g, opset_imports=[helper.make_opsetid("", opset)])


def post_graph(opset: int) -> onnx.ModelProto:
    inits = [numpy_helper.from_array(np.array(1e-12, np.float32), "pn_eps")]
    nodes = [
        helper.make_node("ReduceL2", ["pn_in"], ["pn_norm"], axes=[1], keepdims=1) if opset < 18 else
        helper.make_node("ReduceL2", ["pn_in", "pn_axes"], ["pn_norm"], keepdims=1),
        helper.make_node("Max", ["pn_norm", "pn_eps"], ["pn_safe"]),
        helper.make_node("Div", ["pn_in", "pn_safe"], ["fingerprint"]),
    ]
    if opset >= 18:
        inits.append(numpy_helper.from_array(np.array([1], np.int64), "pn_axes"))
    g = helper.make_graph(nodes, "osnet_l2",
                          [helper.make_tensor_value_info("pn_in", TensorProto.FLOAT, ["n", 512])],
                          [helper.make_tensor_value_info("fingerprint", TensorProto.FLOAT, ["n", 512])], inits)
    return helper.make_model(g, opset_imports=[helper.make_opsetid("", opset)])


def main() -> None:
    src, dst = Path(sys.argv[1]), Path(sys.argv[2])
    model = onnx.load(src)
    opset = next(o.version for o in model.opset_import if o.domain in ("", "ai.onnx"))
    pre, post = pre_graph(opset), post_graph(opset)
    pre.ir_version = post.ir_version = model.ir_version
    merged = compose.merge_models(pre, model, io_map=[("pp_out", model.graph.input[0].name)])
    merged = compose.merge_models(merged, post, io_map=[(model.graph.output[0].name, "pn_in")])
    onnx.checker.check_model(merged)
    dst.parent.mkdir(parents=True, exist_ok=True)
    onnx.save(merged, dst)
    sha = hashlib.sha256(dst.read_bytes()).hexdigest()
    dst.with_name(dst.name + ".sha256").write_text(f"{sha}  {dst.name}\n")
    print(f"{dst} sha256={sha}")


if __name__ == "__main__":
    main()
