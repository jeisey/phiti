"""Builds tiny ONNX files with the same inputs and outputs as the exported CLIP encoders."""

import re
from pathlib import Path

import numpy as np


def build(folder: Path, dim: int = 512) -> Path:
    import onnx
    from onnx import TensorProto as T
    from onnx import helper as h
    from onnx import numpy_helper as nh

    folder = Path(folder)
    (folder / "onnx").mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(0)

    def save(graph, name):
        m = h.make_model(graph, opset_imports=[h.make_opsetid("", 17)], ir_version=9)
        onnx.checker.check_model(m)
        onnx.save(m, folder / "onnx" / name)

    # vision: 8x8 average pool -> linear
    w = nh.from_array(rng.normal(size=(3 * 28 * 28, dim)).astype(np.float32), "w")
    save(
        h.make_graph(
            [h.make_node("AveragePool", ["pixel_values"], ["p"], kernel_shape=[8, 8], strides=[8, 8]), h.make_node("Flatten", ["p"], ["f"]), h.make_node("MatMul", ["f", "w"], ["image_embeds"])],
            "v", [h.make_tensor_value_info("pixel_values", T.FLOAT, ["batch", 3, 224, 224])], [h.make_tensor_value_info("image_embeds", T.FLOAT, ["batch", dim])], [w],
        ),
        "vision_model_quantized.onnx",
    )  # fmt: skip
    # text: embedding lookup -> mean over the sequence
    table = nh.from_array(rng.normal(size=(1000, dim)).astype(np.float32), "table")
    save(
        h.make_graph(
            [h.make_node("Gather", ["table", "input_ids"], ["g"], axis=0), h.make_node("ReduceMean", ["g"], ["text_embeds"], axes=[1], keepdims=0)],
            "t", [h.make_tensor_value_info("input_ids", T.INT64, ["batch", "sequence"])], [h.make_tensor_value_info("text_embeds", T.FLOAT, ["batch", dim])], [table],
        ),
        "text_model_quantized.onnx",
    )  # fmt: skip

    from tokenizers import Tokenizer, models, pre_tokenizers

    from pipeline.vision.taxonomy import prompt_list

    vocab = {"[UNK]": 0}
    for p in prompt_list():
        for word in re.findall(r"\w+|[^\w\s]+", p):
            vocab.setdefault(word, len(vocab))
    assert len(vocab) < 1000
    tok = Tokenizer(models.WordLevel(vocab, unk_token="[UNK]"))
    tok.pre_tokenizer = pre_tokenizers.Whitespace()
    tok.save(str(folder / "tokenizer.json"))
    return folder
