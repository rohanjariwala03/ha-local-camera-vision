"""Camera Vision: who and what is in a picture, on your own hardware.

POST /analyze           JPEG body -> {"objects": [...], "faces": [...]}; unknown faces carry their "feature";
                        ?packages=1 adds "package" (CLIP's likelihood) when a package is in the picture;
                        ?embed=1 adds "clip": the picture's CLIP vector (512 float16, little-endian, base64)
                        ?plates=1 reads number plates: a vehicle gets "plate": {"text", "score"} when one is clear
                        ?zone=x1,y1,x2,y2,... (fractions of the frame, 3+ points): CLIP (package, embed) looks
                        only inside this polygon, so a box that is always in the yard is no package
POST /text              {"text": "a red car"} -> {"clip": ...}: the sentence's CLIP vector, to search pictures by
GET  /people            -> {"people": [{"name", "photos"}]}
POST /people/<name>     JPEG body: learn this face (the largest one in the photo); ?force=1 past a look-alike
POST /people/<name>/not JPEG body: this face is not <name>; it stops matching them (their photos are kept)
DELETE /people/<name>   forget everyone's photos of <name>
GET  /people/<name>.jpg the face from the first photo
GET  /health            -> {"ok": true} (the only call without the token)

Every other call needs `Authorization: Bearer <token>`. The token comes from BLINK_VISION_TOKEN, else it is
made once and kept in /data/token; as an add-on it is handed to Home Assistant through Supervisor discovery.

Models from the OpenCV Model Zoo: YuNet finds faces, SFace tells them apart, YOLOX-S finds people,
vehicles and animals. YOLOv9-t (open-image-models) finds a vehicle's number plate and a CCT model
(fast-plate-ocr) reads it. CLIP (OpenAI, ViT-B/32) tells whether a package is in the picture, by how much more
the picture is like one of PROMPTS' package sentences than like the others. As an add-on it is only
reachable on Home Assistant's internal network.

Recognition is a likelihood: a face at least `same_person` similar to someone's photos is that person,
one between `uncertain_from` and `same_person` is only possibly them, anything less is unknown. A face at least
as similar to one of a person's "not them" faces as to their photos is not them.
"""

from __future__ import annotations

import base64
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import socket
import sys
import threading
import time
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit
import urllib.request

import cv2
import numpy as np
import onnxruntime

MODELS = Path(os.environ.get("MODELS", "/models"))
DATA = Path(os.environ.get("DATA", "/data"))
PEOPLE = DATA / "people"
PORT = int(os.environ.get("PORT", "8000"))
MAX_BODY = 10 * 1024 * 1024
MAX_PHOTOS = 20  # per person; more adds little and slows every match
NAME = re.compile(r"[^\W_][\w .'-]{0,39}")
SAME_PHOTO = 0.95  # a second photo this close to one already kept adds nothing

# Defaults; the add-on's options (/data/options.json) can change each one.
SETTINGS: dict[str, float] = {
    "face_score": 0.8,
    "min_face": 32,  # px; smaller faces can't be told apart reliably
    "min_enrol_face": 80,
    "min_enrol_score": 0.9,
    "min_sharpness": 60.0,  # variance of the Laplacian of the face crop; blurrier photos are refused
    # In detection, an unmatched face blurrier than this is "unclear", not "unknown": a blurred frame of
    # someone you know must not raise an unknown-person alert. Video frames are softer than photos.
    "min_detect_sharpness": 25.0,
    "same_person": 0.363,  # SFace cosine similarity threshold (OpenCV's recommendation)
    "uncertain_from": 0.30,
    "object_score": 0.45,
    "package_score": 0.5,  # CLIP's likelihood (0-1) that the picture shows a package
    "plate_score": 0.5,  # the plate detector's confidence
    "plate_read": 0.6,  # the reader's least sure character must be at least this sure
    # YOLOX's input side in px (320-640, a multiple of 32): 416 is about twice as fast as 640 and 320 three
    # times, but small things far away (a car across the street) start to be missed.
    "detect_size": 640,
}
PROMPTS = Path(os.environ.get("PROMPTS", Path(__file__).with_name("prompts.json")))
CLIP_SIZE = 224
CLIP_MEAN = np.array([0.48145466, 0.4578275, 0.40821073], np.float32)
CLIP_STD = np.array([0.26862954, 0.26130258, 0.27577711], np.float32)
CLIP_SCALE = 100.0  # CLIP's learned logit scale
NMS = 0.5
SIZE = 640  # YOLOX's input side; load_models sets it from detect_size
PLATE_SIZE = 384  # the plate detector's input
PLATE_ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ_"  # "_" pads plates shorter than its 10 slots
PLATE_VEHICLES = 3  # the biggest vehicles in a frame get their plate read

COCO = (
    "person bicycle car motorcycle airplane bus train truck boat traffic_light fire_hydrant stop_sign "
    "parking_meter bench bird cat dog horse sheep cow elephant bear zebra giraffe backpack umbrella handbag "
    "tie suitcase frisbee skis snowboard sports_ball kite baseball_bat baseball_glove skateboard surfboard "
    "tennis_racket bottle wine_glass cup fork knife spoon bowl banana apple sandwich orange broccoli carrot "
    "hot_dog pizza donut cake chair couch potted_plant bed dining_table toilet tv laptop mouse remote keyboard "
    "cell_phone microwave oven toaster sink refrigerator book clock vase scissors teddy_bear hair_drier toothbrush"
).split()
GROUPS = {
    "person": "person",
    **dict.fromkeys(("bicycle", "car", "motorcycle", "bus", "truck"), "vehicle"),
    **dict.fromkeys(("bird", "cat", "dog", "horse", "sheep", "cow", "bear"), "animal"),
}

# ponytail: one lock around the models (OpenCV nets aren't thread-safe); a pool if one hub ever needs more.
lock = threading.Lock()
detector: Any = None
recognizer: Any = None
yolox: Any = None
clip: Any = None
clip_text: Any = None  # CLIP's text half and its tokenizer, for search
tokenizer: Any = None
plate_detector: Any = None  # YOLOv9-t (open-image-models) and the CCT reader (fast-plate-ocr), both MIT
plate_reader: Any = None
prompt_vectors = np.zeros((0, 512), np.float32)
package_prompts = 0  # the first this many prompts are packages
GRID = STRIDE = np.zeros((0, 2))
TOKEN = ""

known: dict[str, np.ndarray] = {}  # name -> (n, 128) unit vectors
not_them: dict[str, np.ndarray] = {}  # name -> faces someone said were not them


class Refused(ValueError):
    """A request that can't be done as asked: (HTTP status, message)."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


def load_settings() -> None:
    """The add-on's options over the defaults (numbers only; anything else is ignored)."""
    path = DATA / "options.json"
    if path.is_file():
        for key, value in json.loads(path.read_text()).items():
            if key in SETTINGS and isinstance(value, (int, float)) and not isinstance(value, bool):
                SETTINGS[key] = float(value)


def load_token() -> str:
    """BLINK_VISION_TOKEN, else the one kept in /data/token (made on first start, readable only by us)."""
    if token := os.environ.get("BLINK_VISION_TOKEN", "").strip():
        return token
    path = DATA / "token"
    if path.is_file():
        return path.read_text().strip()
    token = secrets.token_urlsafe(32)
    path.touch(mode=0o600)
    path.write_text(token)
    print(f"Made a token for Home Assistant: {token}", flush=True)  # once; the Supervisor hands it over too
    return token


def announce() -> None:
    """As an add-on: tell Home Assistant where we are and the token (Supervisor discovery)."""
    supervisor = os.environ.get("SUPERVISOR_TOKEN")
    if not supervisor:
        return
    body = json.dumps(
        {"service": "blink_instant_events", "config": {"host": socket.gethostname(), "port": PORT, "token": TOKEN}}
    ).encode()
    request = urllib.request.Request(
        "http://supervisor/discovery",
        data=body,
        headers={"Authorization": f"Bearer {supervisor}", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as resp:
            print(f"Announced to Home Assistant ({resp.status})", flush=True)
    except OSError as err:
        print(f"Could not announce to Home Assistant: {err}; add Camera Vision there by hand", flush=True)


def load_models() -> None:
    """The four networks, YOLOX's anchor grid and CLIP's prompts."""
    global detector, recognizer, yolox, clip, clip_text, tokenizer, prompt_vectors, package_prompts, GRID, STRIDE  # noqa: PLW0603
    global plate_detector, plate_reader, SIZE  # noqa: PLW0603
    detector = cv2.FaceDetectorYN.create(
        str(MODELS / "face_detection_yunet_2023mar.onnx"), "", (320, 320), SETTINGS["face_score"], 0.3, 5000
    )
    recognizer = cv2.FaceRecognizerSF.create(str(MODELS / "face_recognition_sface_2021dec.onnx"), "")
    yolox = cv2.dnn.readNet(str(MODELS / "object_detection_yolox_2022nov.onnx"))
    SIZE = detect_size()
    GRID, STRIDE = anchor_grid(SIZE)
    options = onnxruntime.SessionOptions()
    options.intra_op_num_threads = 2  # like OpenCV's nets: leave Home Assistant room on a small box
    clip = onnxruntime.InferenceSession(
        str(MODELS / "vision_model_quantized.onnx"), options, providers=["CPUExecutionProvider"]
    )
    prompts = json.loads(PROMPTS.read_text())
    prompt_vectors, package_prompts = np.array(prompts["vectors"], np.float32), prompts["package"]
    if (MODELS / "text_model_q4f16.onnx").is_file():
        from tokenizers import Tokenizer  # noqa: PLC0415 - only with the text model

        clip_text = onnxruntime.InferenceSession(
            str(MODELS / "text_model_q4f16.onnx"), options, providers=["CPUExecutionProvider"]
        )
        tokenizer = Tokenizer.from_file(str(MODELS / "tokenizer.json"))
    if (MODELS / "cct_s_v2_global.onnx").is_file():
        plate_detector = onnxruntime.InferenceSession(
            str(MODELS / "yolo-v9-t-384-license-plates-end2end.onnx"), options, providers=["CPUExecutionProvider"]
        )
        plate_reader = onnxruntime.InferenceSession(
            str(MODELS / "cct_s_v2_global.onnx"), options, providers=["CPUExecutionProvider"]
        )


def detect_size() -> int:
    """detect_size as YOLOX takes it: 320 to 640, rounded down to a multiple of its largest stride."""
    return max(320, min(640, int(SETTINGS["detect_size"]) // 32 * 32))


def anchor_grid(size: int) -> tuple[np.ndarray, np.ndarray]:
    """YOLOX's cell positions and strides for a square input of this side, in the order of its outputs."""
    grids, strides = [], []
    for stride in (8, 16, 32):
        side = size // stride
        xs, ys = np.meshgrid(np.arange(side), np.arange(side))
        grids.append(np.stack((xs, ys), 2).reshape(-1, 2))
        strides.append(np.full((side * side, 1), stride))
    return np.concatenate(grids), np.concatenate(strides)


def load_people() -> None:
    """Read every stored face into memory."""
    found, wrong = {}, {}
    for folder in sorted(PEOPLE.glob("*")):
        feats = [np.load(f) for f in sorted(folder.glob("*.npy"))]
        if feats:
            found[folder.name] = np.vstack(feats)
        if negatives := [np.load(f) for f in sorted(folder.glob("not/*.npy"))]:
            wrong[folder.name] = np.vstack(negatives)
    known.clear()
    known.update(found)
    not_them.clear()
    not_them.update(wrong)


def decode(body: bytes) -> np.ndarray:
    image = cv2.imdecode(np.frombuffer(body, np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise Refused(422, "Not an image OpenCV can read (send JPEG or PNG)")
    return image


def faces(image: np.ndarray) -> list[tuple[np.ndarray, np.ndarray]]:
    """(row, unit feature) for each face found, largest first. Call with the lock held."""
    height, width = image.shape[:2]
    detector.setInputSize((width, height))
    _, rows = detector.detect(image)
    found = []
    for row in sorted(rows if rows is not None else [], key=lambda r: -r[2] * r[3]):
        if min(row[2], row[3]) < SETTINGS["min_face"]:
            continue
        feature = recognizer.feature(recognizer.alignCrop(image, row)).flatten()
        found.append((row, feature / np.linalg.norm(feature)))
    return found


def objects(image: np.ndarray) -> list[dict]:
    """People, vehicles and animals. Call with the lock held."""
    height, width = image.shape[:2]
    ratio = min(SIZE / height, SIZE / width)
    padded = np.full((SIZE, SIZE, 3), 114, np.float32)
    resized = cv2.resize(cv2.cvtColor(image, cv2.COLOR_BGR2RGB), (int(width * ratio), int(height * ratio)))
    padded[: resized.shape[0], : resized.shape[1]] = resized
    yolox.setInput(padded.transpose(2, 0, 1)[np.newaxis])
    out = yolox.forward()[0]
    centers = (out[:, :2] + GRID) * STRIDE / ratio
    sizes = np.exp(out[:, 2:4]) * STRIDE / ratio
    scores = out[:, 4:5] * out[:, 5:]
    classes, best = scores.argmax(1), scores.max(1)
    boxes = np.hstack((centers - sizes / 2, sizes))
    keep = cv2.dnn.NMSBoxesBatched(boxes.tolist(), best.tolist(), classes.tolist(), SETTINGS["object_score"], NMS)
    found = []
    for i in np.array(keep).flatten():
        label = COCO[classes[i]]
        if label in GROUPS:
            x, y, w, h = boxes[i]
            found.append(
                {"label": label, "group": GROUPS[label], "score": round(float(best[i]), 3), "box": box(x, y, w, h)}
            )
    return found


def clip_vector(image: np.ndarray) -> np.ndarray:
    """CLIP's unit vector for the whole picture.

    The frame is padded square (not cropped, as CLIP usually is), so a box at the edge still counts.
    ponytail: one look at the whole frame; a small box far away can slip under 224 px. Tiles if that bites.
    """
    height, width = image.shape[:2]
    side = max(height, width)
    square = np.zeros((side, side, 3), np.uint8)
    square[(side - height) // 2 : (side - height) // 2 + height, (side - width) // 2 : (side - width) // 2 + width] = (
        image
    )
    pixels = cv2.resize(cv2.cvtColor(square, cv2.COLOR_BGR2RGB), (CLIP_SIZE, CLIP_SIZE), interpolation=cv2.INTER_CUBIC)
    pixels = ((pixels.astype(np.float32) / 255 - CLIP_MEAN) / CLIP_STD).transpose(2, 0, 1)[np.newaxis]
    vector = clip.run(["image_embeds"], {"pixel_values": pixels})[0][0]
    return vector / np.linalg.norm(vector)


def inside_zone(image: np.ndarray, zone: list[tuple[float, float]]) -> np.ndarray:
    """The zone's part of the picture: cropped to its bounding box, black outside the polygon."""
    height, width = image.shape[:2]
    points = np.array([(x * width, y * height) for x, y in zone], np.int32)
    mask = np.zeros((height, width), np.uint8)
    cv2.fillPoly(mask, [points], 255)
    x, y, w, h = cv2.boundingRect(points)
    crop = cv2.bitwise_and(image, image, mask=mask)[y : y + h, x : x + w]
    return crop if crop.size and mask.any() else image


def parse_zone(text: str) -> list[tuple[float, float]]:
    """The zone "x1,y1,x2,y2,..." as points; Refused unless 3+ points, all within the frame."""
    try:
        numbers = [float(v) for v in text.split(",")]
    except ValueError:
        numbers = []
    if len(numbers) < 6 or len(numbers) % 2 or not all(0 <= v <= 1 for v in numbers):
        raise Refused(422, "zone is x1,y1,x2,y2,x3,y3,... with 3+ points, each 0-1")
    return list(zip(numbers[::2], numbers[1::2], strict=True))


def package_odds(vector: np.ndarray) -> float:
    """CLIP's likelihood that the picture shows a package: softmax over the prompts, the package ones summed."""
    logits = CLIP_SCALE * prompt_vectors @ vector
    odds = np.exp(logits - logits.max())
    return float(odds[:package_prompts].sum() / odds.sum())


def package(image: np.ndarray) -> float:
    """The package likelihood of a picture."""
    return package_odds(clip_vector(image))


def pack(vector: np.ndarray) -> str:
    """A CLIP vector as base64 float16 (1 KB instead of a 512-number JSON list)."""
    return base64.b64encode(vector.astype("<f2").tobytes()).decode()


def text_vector(text: str) -> str:
    """CLIP's vector for "a photo of <text>", packed."""
    if clip_text is None:
        raise Refused(503, "Search needs CLIP's text model; update the Camera Vision add-on")
    text = text.strip()
    if not 0 < len(text) <= 200:
        raise Refused(422, "Send a sentence of at most 200 characters")
    ids = np.array([tokenizer.encode(f"a photo of {text}").ids[:77]], np.int64)
    with lock:
        vector = clip_text.run(["text_embeds"], {"input_ids": ids})[0][0]
    return pack(vector / np.linalg.norm(vector))


def find_plate(crop: np.ndarray) -> tuple[list[int], float] | None:
    """The surest plate in a vehicle's crop: (x, y, w, h in the crop, confidence), letterboxed to 384 px."""
    height, width = crop.shape[:2]
    ratio = min(PLATE_SIZE / height, PLATE_SIZE / width)
    new_w, new_h = round(width * ratio), round(height * ratio)
    left, top = (PLATE_SIZE - new_w) // 2, (PLATE_SIZE - new_h) // 2
    padded = np.full((PLATE_SIZE, PLATE_SIZE, 3), 114, np.uint8)
    padded[top : top + new_h, left : left + new_w] = cv2.resize(crop, (new_w, new_h))
    pixels = (cv2.cvtColor(padded, cv2.COLOR_BGR2RGB).transpose(2, 0, 1)[np.newaxis] / 255).astype(np.float32)
    rows = plate_detector.run(None, {"images": pixels})[0]  # [batch, x1, y1, x2, y2, class, score]
    rows = rows[rows[:, 6] >= SETTINGS["plate_score"]] if len(rows) else rows
    if not len(rows):
        return None
    _b, x1, y1, x2, y2, _c, score = rows[rows[:, 6].argmax()]
    x1, x2 = ((v - left) / ratio for v in (x1, x2))
    y1, y2 = ((v - top) / ratio for v in (y1, y2))
    return box(x1, y1, x2 - x1, y2 - y1), float(score)


def read_plate(plate: np.ndarray) -> tuple[str, float]:
    """The characters on a plate crop and how sure the reader is of its least sure one."""
    pixels = cv2.resize(cv2.cvtColor(plate, cv2.COLOR_BGR2RGB), (128, 64), interpolation=cv2.INTER_LINEAR)
    odds = plate_reader.run(["plate"], {"input": pixels[np.newaxis]})[0][0]  # 10 slots x 37 characters
    chars = [PLATE_ALPHABET[i] for i in odds.argmax(1)]
    sure = [float(p) for p, char in zip(odds.max(1), chars, strict=True) if char != "_"]
    return "".join(char for char in chars if char != "_"), min(sure, default=0.0)


def plates(image: np.ndarray, found: list[dict]) -> None:
    """Read the plates of the biggest vehicles into their objects. Call with the lock held.

    ponytail: each vehicle's box, padded a little, is searched for one plate; two plates on one box (a car
    behind a car) give the surer one. Tiles or a whole-frame pass if plates outside vehicle boxes matter.
    """
    vehicles = sorted((o for o in found if o["group"] == "vehicle"), key=lambda o: o["box"][2] * o["box"][3])
    height, width = image.shape[:2]
    for vehicle in vehicles[::-1][:PLATE_VEHICLES]:
        x, y, w, h = vehicle["box"]
        pad_x, pad_y = w // 10, h // 10
        left, top = max(0, x - pad_x), max(0, y - pad_y)
        crop = image[top : min(height, y + h + pad_y), left : min(width, x + w + pad_x)]
        if crop.size == 0 or not (spot := find_plate(crop)):
            continue
        (px, py, pw, ph), _score = spot
        mx, my = pw // 20, ph // 10
        plate = crop[max(0, py - my) : py + ph + my, max(0, px - mx) : px + pw + mx]
        if plate.size == 0:
            continue
        text, sure = read_plate(plate)
        if len(text) >= 2 and sure >= SETTINGS["plate_read"]:
            vehicle["plate"] = {"text": text, "score": round(sure, 3)}


def box(x: float, y: float, w: float, h: float) -> list[int]:
    return [round(float(v)) for v in (x, y, w, h)]


def best_match(feature: np.ndarray, skip: str | None = None) -> tuple[str | None, float]:
    """The stored person this face is most like, and how much (cosine similarity)."""
    name, similarity = None, 0.0
    for person, feats in known.items():
        if person == skip:
            continue
        score = float((feats @ feature).max())
        if person in not_them and float((not_them[person] @ feature).max()) >= score:
            continue  # closer to a face someone said wasn't them
        if score > similarity:
            name, similarity = person, score
    return name, similarity


def identify(feature: np.ndarray) -> dict[str, Any]:
    """known (name), uncertain (candidate) or unknown, with the similarity behind it."""
    name, similarity = best_match(feature)
    if name and similarity >= SETTINGS["same_person"]:
        match = {"name": name, "match": "known", "candidate": None}
    elif name and similarity >= SETTINGS["uncertain_from"]:
        match = {"name": None, "match": "uncertain", "candidate": name}
    else:
        match = {"name": None, "match": "unknown", "candidate": None}
    return match | {"similarity": round(similarity, 3)}


def analyze(
    image: np.ndarray,
    packages: bool = False,
    embed: bool = False,
    read_plates: bool = False,
    zone: list[tuple[float, float]] | None = None,
) -> dict:
    with lock:
        found_faces, found_objects = faces(image), objects(image)
        vector = clip_vector(inside_zone(image, zone) if zone else image) if packages or embed else None
        if read_plates and plate_reader is not None:
            plates(image, found_objects)
    likelihood = package_odds(vector) if packages and vector is not None else 0.0
    named = []
    for row, feature in found_faces:
        face = identify(feature) | {"score": round(float(row[-1]), 3), "box": box(*row[:4])}
        if face["match"] != "known" and sharpness(image, row) < SETTINGS["min_detect_sharpness"]:
            face |= {"match": "unclear", "candidate": None}
        if face["match"] == "unknown":
            # Its fingerprint, so Home Assistant can tell a stranger seen before (recurring visitors); no picture.
            face["feature"] = [round(float(v), 4) for v in feature]
        named.append(face)
    height, width = image.shape[:2]
    found = {"width": width, "height": height, "objects": found_objects, "faces": named}
    if likelihood >= SETTINGS["package_score"]:
        found["package"] = round(likelihood, 3)
    if embed and vector is not None:
        found["clip"] = pack(vector)
    return found


def sharpness(image: np.ndarray, row: np.ndarray) -> float:
    """How sharp the face is: variance of the Laplacian of its grey crop."""
    x, y, w, h = (max(0, int(v)) for v in row[:4])
    crop = cv2.cvtColor(image[y : y + h, x : x + w], cv2.COLOR_BGR2GRAY)
    return float(cv2.Laplacian(crop, cv2.CV_64F).var()) if crop.size else 0.0


def enrol(name: str, image: np.ndarray, force: bool = False) -> dict[str, Any]:
    """Keep this photo's face for `name`, if it is a good, unambiguous photo of someone not already known."""
    with lock:
        found = faces(image)
    if not found:
        raise Refused(422, "No face found in this photo")
    row, feature = found[0]
    if len(found) > 1 and found[1][0][2] * found[1][0][3] > 0.5 * row[2] * row[3]:
        raise Refused(422, "More than one face in this photo; use one with only this person")
    if min(row[2], row[3]) < SETTINGS["min_enrol_face"]:
        raise Refused(422, "The face is too small; use a closer photo")
    if float(row[-1]) < SETTINGS["min_enrol_score"]:
        raise Refused(422, "The face isn't clear enough; use a photo facing the camera")
    if sharpness(image, row) < SETTINGS["min_sharpness"]:
        raise Refused(422, "The photo is too blurry")
    other, similarity = best_match(feature, skip=name)
    if other and similarity >= SETTINGS["same_person"] and not force:
        raise Refused(409, f"This face already matches {other}; send it again with ?force=1 if it is {name}")
    stored = known.get(name)
    if stored is not None and float((stored @ feature).max()) >= SAME_PHOTO:
        return {"name": name, "photos": len(stored), "duplicate": True}
    if stored is not None and len(stored) >= MAX_PHOTOS:
        raise Refused(409, f"{name} has {MAX_PHOTOS} photos already; forget them and start again to replace")
    folder = PEOPLE / name
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    np.save(folder / f"{time.time_ns()}.npy", feature)
    if not (folder / "face.jpg").exists():
        x, y, w, h = (int(v) for v in row[:4])
        pad = int(max(w, h) * 0.3)
        crop = image[max(0, y - pad) : y + h + pad, max(0, x - pad) : x + w + pad]
        cv2.imwrite(str(folder / "face.jpg"), cv2.resize(crop, (256, 256 * crop.shape[0] // crop.shape[1])))
    load_people()
    return {"name": name, "photos": len(known[name]), "duplicate": False}


def not_this_person(name: str, image: np.ndarray) -> dict[str, Any]:
    """Remember this face (the largest in the picture) as not `name`, so it stops matching them."""
    if name not in known:
        raise Refused(404, f"No such person: {name}")
    with lock:
        found = faces(image)
    if not found:
        raise Refused(422, "No face found in this picture")
    feature = found[0][1]
    stored = not_them.get(name)
    if stored is not None and float((stored @ feature).max()) >= SAME_PHOTO:
        return {"name": name, "not_them": len(stored), "duplicate": True}
    if stored is not None and len(stored) >= MAX_PHOTOS:
        raise Refused(409, f"{name} has {MAX_PHOTOS} faces marked as not them; forget them and start again")
    folder = PEOPLE / name / "not"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    np.save(folder / f"{time.time_ns()}.npy", feature)
    load_people()
    return {"name": name, "not_them": len(not_them[name]), "duplicate": False}


class Handler(BaseHTTPRequestHandler):
    def _send(self, status: int, body: dict | bytes, kind: str = "application/json") -> None:
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _authorized(self) -> bool:
        """The token, compared in constant time; 401 and False without it."""
        given = self.headers.get("Authorization", "").removeprefix("Bearer ").strip()
        if TOKEN and hmac.compare_digest(given.encode(), TOKEN.encode()):
            return True
        self._send(401, {"error": "Missing or wrong token"})
        return False

    def _body(self) -> bytes:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if not 0 < length <= MAX_BODY:
            raise Refused(413, "Send one image, at most 10 MB")
        return self.rfile.read(length)

    def _path(self) -> str:
        return urlsplit(self.path).path

    def _name(self, suffix: str = "") -> str | None:
        """The <name> in /people/<name><suffix>[.jpg], if it's a safe folder name."""
        path = self._path().removeprefix("/people/")
        if suffix:
            if not path.endswith(suffix):
                return None
            path = path.removesuffix(suffix)
        raw = unquote(path).removesuffix(".jpg").strip()
        return raw if NAME.fullmatch(raw) else None

    def do_GET(self) -> None:
        path = self._path()
        if path == "/health":
            self._send(200, {"ok": True})
            return
        if not self._authorized():
            return
        if path == "/people":
            self._send(200, {"people": [{"name": n, "photos": len(f)} for n, f in sorted(known.items())]})
        elif path.startswith("/people/") and path.endswith(".jpg") and (name := self._name()):
            photo = PEOPLE / name / "face.jpg"
            if photo.is_file():
                self._send(200, photo.read_bytes(), "image/jpeg")
            else:
                self._send(404, {"error": "No photo"})
        else:
            self._send(404, {"error": "Not found"})

    def do_POST(self) -> None:
        if not self._authorized():
            return
        path = self._path()
        try:
            if path == "/analyze":
                query = parse_qs(urlsplit(self.path).query)
                packages, embed = query.get("packages") == ["1"], query.get("embed") == ["1"]
                zone = parse_zone(query["zone"][0]) if "zone" in query else None
                image = decode(self._body())
                self._send(200, analyze(image, packages, embed, query.get("plates") == ["1"], zone))
            elif path == "/text":
                try:
                    text = json.loads(self._body()).get("text")
                except (ValueError, AttributeError):
                    text = None
                if not isinstance(text, str):
                    raise Refused(422, 'Send {"text": "..."}')
                self._send(200, {"clip": text_vector(text)})
            elif path.startswith("/people/") and (name := self._name("/not")):
                self._send(200, not_this_person(name, decode(self._body())))
            elif path.startswith("/people/") and (name := self._name()):
                force = parse_qs(urlsplit(self.path).query).get("force") == ["1"]
                self._send(200, enrol(name, decode(self._body()), force))
            else:
                self._send(404, {"error": "Not found"})
        except Refused as err:
            self._send(err.status, {"error": str(err)})

    def do_DELETE(self) -> None:
        if not self._authorized():
            return
        name = self._name() if self._path().startswith("/people/") else None
        if not name or not (PEOPLE / name).is_dir():
            self._send(404, {"error": "No such person"})
            return
        with lock:
            shutil.rmtree(PEOPLE / name)
            load_people()
        self._send(200, {"deleted": name})

    def log_message(self, fmt: str, *args: object) -> None:
        """Quiet: Home Assistant asks after every motion."""


def main() -> None:
    global TOKEN  # noqa: PLW0603
    DATA.mkdir(parents=True, exist_ok=True)
    PEOPLE.mkdir(mode=0o700, parents=True, exist_ok=True)
    load_settings()
    TOKEN = load_token()
    load_models()
    load_people()
    print(f"Camera Vision listening on :{PORT}, knows {len(known)} people", flush=True)
    announce()
    # As PID 1, Python ignores SIGTERM; without this, Docker kills the add-on and the Supervisor shows an error.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()  # noqa: S104 - the internal network only


if __name__ == "__main__":
    main()
