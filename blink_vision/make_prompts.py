"""Encode the package prompts with CLIP's text model, once, into prompts.json (shipped with the add-on).

The add-on only runs CLIP's image half; what it compares pictures against is fixed, so the text half and its
tokenizer stay out of the image. Run again after changing the prompts:

    pip install onnxruntime tokenizers==0.22.1 numpy
    curl -LO https://huggingface.co/Xenova/clip-vit-base-patch32/resolve/main/onnx/text_model.onnx
    curl -LO https://huggingface.co/Xenova/clip-vit-base-patch32/resolve/main/tokenizer.json
    python make_prompts.py text_model.onnx tokenizer.json
"""

import json
from pathlib import Path
import sys

import numpy as np
import onnxruntime as ort
from tokenizers import Tokenizer

PACKAGE = [
    "a cardboard box package on a doorstep",
    "a parcel left on a porch",
    "a delivery package by the front door",
    "a person holding a package",
]
OTHER = [
    "an empty doorstep",
    "an empty porch",
    "a front door",
    "a person at the front door",
    "a driveway",
    "a front yard",
    "a street at night",
    "a car",
]

model, tokenizer = ort.InferenceSession(sys.argv[1]), Tokenizer.from_file(sys.argv[2])
prompts = PACKAGE + OTHER
vectors = []
for prompt in prompts:
    ids = np.array([tokenizer.encode(f"a photo of {prompt}").ids], np.int64)
    vector = model.run(["text_embeds"], {"input_ids": ids})[0][0]
    vectors.append([round(float(v), 5) for v in vector / np.linalg.norm(vector)])
Path(__file__).with_name("prompts.json").write_text(
    json.dumps({"package": len(PACKAGE), "prompts": prompts, "vectors": vectors}, separators=(",", ":")) + "\n"
)
