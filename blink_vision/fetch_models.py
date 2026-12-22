"""Download the models at build time and check them against pinned hashes."""

import hashlib
from pathlib import Path
import sys
from urllib.request import urlopen

ZOO = "https://github.com/opencv/opencv_zoo/raw/main/models/"
MODELS = {
    "face_detection_yunet/face_detection_yunet_2023mar.onnx": (
        "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4"
    ),
    "face_recognition_sface/face_recognition_sface_2021dec.onnx": (
        "0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79"
    ),
    "object_detection_yolox/object_detection_yolox_2022nov.onnx": (
        "c5c2d13e59ae883e6af3b45daea64af4833a4951c92d116ec270d9ddbe998063"
    ),
}

# CLIP ViT-B/32 (OpenAI, MIT), image half only, quantized to 8 bits: 89 MB instead of 352.
CLIP = "https://huggingface.co/Xenova/clip-vit-base-patch32/resolve/main/onnx/"
MODELS[CLIP + "vision_model_quantized.onnx"] = "583fd1110a514667812fee7d684952aaf82a99b959760c8d7dca7e0ab9839299"
# Its text half for search, 4-bit weights with float16 (72 MB; the 8-bit one loses too much), and its tokenizer.
MODELS[CLIP + "text_model_q4f16.onnx"] = "7640460b1389da7d4fa3b3ebcc80299fbe6850b209a009b5067d25c4a9d027d2"
MODELS[CLIP.removesuffix("onnx/") + "tokenizer.json"] = (
    "f7f3b7af117d467b58374797691a6438d3e6b9e9cef800dfd5dced7f697a90cd"
)

# Number plates (MIT, by ankandrew): YOLOv9-t finds a plate (7.8 MB), a CCT model reads it (5.3 MB).
MODELS[
    "https://github.com/ankandrew/open-image-models/releases/download/assets/yolo-v9-t-384-license-plates-end2end.onnx"
] = "888397b96d761c89db40bc9c305838e8652660f5e282c2cadebbe8d2951a77a8"
MODELS["https://github.com/ankandrew/fast-plate-ocr/releases/download/arg-plates/cct_s_v2_global.onnx"] = (
    "384bbbd2cea3ef54761d3df70822ef3a349ee1a112aeafddbe0e3ba06bc6e47b"
)

target = Path(sys.argv[1])
target.mkdir(parents=True, exist_ok=True)
for path, digest in MODELS.items():
    data = urlopen(path if path.startswith("https://") else ZOO + path, timeout=300).read()
    if hashlib.sha256(data).hexdigest() != digest:
        sys.exit(f"{path}: unexpected sha256")
    (target / Path(path).name).write_bytes(data)
