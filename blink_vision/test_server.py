"""Camera Vision without its models: tokens, the known/uncertain/unknown bands, enrolment checks, the HTTP API.

The face detector is stood in for (`faces` returns rows and features the test chooses); OpenCV still does
the decoding and the sharpness check. Run with the add-on's requirements: pytest blink_vision.
"""

from __future__ import annotations

import http.client
import json
from pathlib import Path
import stat
import threading
from typing import Any

import cv2
import numpy as np
import pytest
import server


def unit(*values: float) -> np.ndarray:
    vector = np.zeros(128)
    vector[: len(values)] = values
    return vector / np.linalg.norm(vector)


ROHAN = unit(1, 0)
CLOSE_TO_ROHAN = unit(1, 0.9)  # cosine ~0.74 with ROHAN
HALF_LIKE_ROHAN = unit(1, 3.0)  # cosine ~0.32: the uncertain band
STRANGER = unit(0, 1)


def row(size: int = 120, score: float = 0.95, x: int = 10) -> np.ndarray:
    return np.array([x, 10, size, size, *([0] * 10), score], dtype=np.float32)


def photo(sharp: bool = True) -> np.ndarray:
    """A 300x300 picture: noise is sharp, a flat grey is not."""
    rng = np.random.default_rng(1)
    return rng.integers(0, 255, (300, 300, 3), dtype=np.uint8) if sharp else np.full((300, 300, 3), 128, np.uint8)


@pytest.fixture(autouse=True)
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An empty face store and the default settings for every test."""
    monkeypatch.setattr(server, "DATA", tmp_path)
    monkeypatch.setattr(server, "PEOPLE", tmp_path / "people")
    monkeypatch.setattr(server, "SETTINGS", dict(server.SETTINGS))
    server.known.clear()
    server.not_them.clear()
    return tmp_path


def use_faces(monkeypatch: pytest.MonkeyPatch, *found: tuple[np.ndarray, np.ndarray]) -> None:
    monkeypatch.setattr(server, "faces", lambda image: list(found))


def test_bands() -> None:
    """Known above same_person, uncertain (with a candidate) above uncertain_from, else unknown."""
    server.known["Rohan"] = ROHAN[np.newaxis]
    assert server.identify(CLOSE_TO_ROHAN) | {"similarity": 0} == {
        "name": "Rohan",
        "match": "known",
        "candidate": None,
        "similarity": 0,
    }
    maybe = server.identify(HALF_LIKE_ROHAN)
    assert (maybe["name"], maybe["match"], maybe["candidate"]) == (None, "uncertain", "Rohan")
    assert server.identify(STRANGER)["match"] == "unknown"


def test_blurry_unmatched_face_is_unclear(monkeypatch: pytest.MonkeyPatch) -> None:
    """A blurred face that matches nobody is "unclear", not "unknown"; a known match stays known."""
    server.known["Rohan"] = ROHAN[np.newaxis]
    monkeypatch.setattr(server, "objects", lambda image: [])
    use_faces(monkeypatch, (row(), STRANGER), (row(x=150), CLOSE_TO_ROHAN))
    blurred = [face["match"] for face in server.analyze(photo(sharp=False))["faces"]]
    assert blurred == ["unclear", "known"]
    sharp = server.analyze(photo())["faces"]
    assert [face["match"] for face in sharp] == ["unknown", "known"]
    # Only an unknown face carries its fingerprint (for recurring visitors).
    assert len(sharp[0]["feature"]) == 128 and "feature" not in sharp[1]


def test_enrolment_quality(monkeypatch: pytest.MonkeyPatch) -> None:
    """No face, two faces, small, unclear or blurry photos are refused with a reason; nothing is stored."""
    for found, image, reason in [
        ((), photo(), "No face"),
        (((row(), ROHAN), (row(110, x=150), STRANGER)), photo(), "More than one face"),
        (((row(40), ROHAN),), photo(), "too small"),
        (((row(score=0.7), ROHAN),), photo(), "isn't clear"),
        (((row(), ROHAN),), photo(sharp=False), "blurry"),
    ]:
        use_faces(monkeypatch, *found)
        with pytest.raises(server.Refused, match=reason):
            server.enrol("Rohan", image)
    assert not server.known and not (server.PEOPLE / "Rohan").exists()


def test_enrolment_duplicates(monkeypatch: pytest.MonkeyPatch) -> None:
    """A second photo adds; the same photo again doesn't; someone else's face needs force."""
    use_faces(monkeypatch, (row(), ROHAN))
    assert server.enrol("Rohan", photo()) == {"name": "Rohan", "photos": 1, "duplicate": False}
    assert server.enrol("Rohan", photo())["duplicate"] is True
    use_faces(monkeypatch, (row(), CLOSE_TO_ROHAN))
    assert server.enrol("Rohan", photo())["photos"] == 2
    with pytest.raises(server.Refused, match="already matches Rohan") as refused:
        server.enrol("Priya", photo())
    assert refused.value.status == 409
    assert server.enrol("Priya", photo(), force=True)["photos"] == 1
    assert stat.S_IMODE((server.PEOPLE / "Priya").stat().st_mode) == 0o700


def test_token_and_settings(store: Path) -> None:
    """The token is made once, kept private and reused; options override numbers only."""
    first = server.load_token()
    assert len(first) >= 40 and server.load_token() == first
    assert stat.S_IMODE((store / "token").stat().st_mode) == 0o600
    (store / "options.json").write_text(json.dumps({"same_person": 0.42, "uncertain_from": True, "other": 1}))
    server.load_settings()
    assert server.SETTINGS["same_person"] == 0.42 and server.SETTINGS["uncertain_from"] == 0.30


def test_detect_size() -> None:
    """detect_size becomes a side YOLOX takes, and the anchor grid matches its outputs at that side."""
    for asked, side in ((640, 640), (416, 416), (500, 480), (100, 320), (9999, 640)):
        server.SETTINGS["detect_size"] = asked
        assert server.detect_size() == side
    grid, stride = server.anchor_grid(416)
    assert grid.shape == (3549, 2) and stride.shape == (3549, 1)  # 52² + 26² + 13², YOLOX's rows at 416
    assert grid[-1].tolist() == [12, 12] and stride[-1, 0] == 32


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Any:
    """The HTTP server on a free port, token "t0k"."""
    monkeypatch.setattr(server, "TOKEN", "t0k")
    monkeypatch.setattr(server, "objects", lambda image: [{"label": "dog", "group": "animal", "score": 0.8}])
    httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    def call(method: str, path: str, body: bytes | None = None, token: str | None = "t0k") -> tuple[int, Any]:
        conn = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=5)
        conn.request(method, path, body=body, headers={"Authorization": f"Bearer {token}"} if token else {})
        resp = conn.getresponse()
        data = resp.read()
        return resp.status, json.loads(data) if resp.getheader("Content-Type") == "application/json" else data

    yield call
    httpd.shutdown()


def test_http_api(api: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Health is open; everything else needs the token; analyze, enrol, list, picture, forget."""
    jpeg = cv2.imencode(".jpg", photo())[1].tobytes()
    assert api("GET", "/health", token=None) == (200, {"ok": True})
    assert api("GET", "/people", token=None)[0] == 401
    assert api("GET", "/people", token="wrong")[0] == 401
    assert api("POST", "/analyze", jpeg, token=None)[0] == 401

    use_faces(monkeypatch, (row(), ROHAN))
    assert api("POST", "/people/Rohan%20J", jpeg) == (200, {"name": "Rohan J", "photos": 1, "duplicate": False})
    status, answer = api("POST", "/analyze", jpeg)
    assert status == 200 and answer["faces"][0]["match"] == "known" and answer["objects"][0]["label"] == "dog"
    assert api("GET", "/people") == (200, {"people": [{"name": "Rohan J", "photos": 1}]})
    status, picture = api("GET", "/people/Rohan%20J.jpg")
    assert status == 200 and picture[:2] == b"\xff\xd8"
    assert api("POST", "/analyze", b"not a picture")[0] == 422
    assert api("POST", "/people/..%2Fescape", jpeg)[0] == 404
    assert api("DELETE", "/people/Rohan%20J") == (200, {"deleted": "Rohan J"})
    assert api("GET", "/people") == (200, {"people": []})


def test_not_this_person(api: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """A look-alike marked as not Rohan stops matching him; Rohan himself still does, and his photos stay."""
    jpeg = cv2.imencode(".jpg", photo())[1].tobytes()
    use_faces(monkeypatch, (row(), ROHAN))
    assert api("POST", "/people/Rohan", jpeg)[0] == 200
    assert server.identify(CLOSE_TO_ROHAN)["match"] == "known"

    use_faces(monkeypatch, (row(), CLOSE_TO_ROHAN))
    assert api("POST", "/people/Rohan/not", jpeg) == (200, {"name": "Rohan", "not_them": 1, "duplicate": False})
    assert api("POST", "/people/Rohan/not", jpeg)[1]["duplicate"] is True
    assert server.identify(CLOSE_TO_ROHAN)["match"] == "unknown"
    assert server.identify(ROHAN)["name"] == "Rohan"
    assert api("GET", "/people") == (200, {"people": [{"name": "Rohan", "photos": 1}]})

    assert api("POST", "/people/Nobody/not", jpeg)[0] == 404
    assert api("DELETE", "/people/Rohan/not")[0] == 404  # never deletes Rohan
    server.load_people()  # kept on disk
    assert server.identify(CLOSE_TO_ROHAN)["match"] == "unknown"


class FakeClip:
    """Stands in for CLIP's image half: every picture comes out as `vector`."""

    def __init__(self, vector: np.ndarray) -> None:
        self.vector = vector
        self.inputs: list[np.ndarray] = []

    def run(self, _outputs: list[str], feed: dict[str, np.ndarray]) -> list[np.ndarray]:
        self.inputs.append(feed["pixel_values"])
        return [self.vector[np.newaxis] * 3]  # not unit length: package() must normalize


def test_package(api: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Like a package prompt: "package" in the answer, only when asked; like the rest: left out."""
    prompts = json.loads(server.PROMPTS.read_text())
    vectors = np.array(prompts["vectors"], np.float32)
    assert vectors.shape == (len(prompts["prompts"]), 512) and 0 < prompts["package"] < len(vectors)
    monkeypatch.setattr(server, "prompt_vectors", vectors)
    monkeypatch.setattr(server, "package_prompts", prompts["package"])
    use_faces(monkeypatch)
    jpeg = cv2.imencode(".jpg", photo()[:200])[1].tobytes()  # not square: padded, not cropped

    clip = FakeClip(vectors[0])
    monkeypatch.setattr(server, "clip", clip)
    assert "package" not in api("POST", "/analyze", jpeg)[1] and not clip.inputs  # not asked: CLIP never runs
    status, answer = api("POST", "/analyze?packages=1", jpeg)
    assert status == 200 and answer["package"] > 0.9
    assert clip.inputs[0].shape == (1, 3, 224, 224)

    monkeypatch.setattr(server, "clip", FakeClip(vectors[-1]))
    assert "package" not in api("POST", "/analyze?packages=1", jpeg)[1]

    # A zone: CLIP sees only its part of the picture (cropped to its box, black outside it).
    image = np.full((100, 200, 3), 255, np.uint8)
    part = server.inside_zone(image, [(0.5, 0.5), (1, 0.5), (1, 1)])
    assert part.shape[:2] == (50, 100) and part[49, 0].sum() == 0 and part[49, 99].sum() == 255 * 3
    assert api("POST", "/analyze?packages=1&zone=0.5,0.5,1,0.5,1,1", jpeg)[0] == 200
    for bad in ("0,0,1,1", "0,0,1,1,2,2", "a,b,c,d,e,f"):
        assert api("POST", f"/analyze?packages=1&zone={bad}", jpeg)[0] == 422


class FakeText:
    """Stands in for CLIP's text half and its tokenizer: every sentence comes out as `vector`."""

    def __init__(self, vector: np.ndarray) -> None:
        self.vector = vector
        self.texts: list[str] = []

    def encode(self, text: str) -> Any:
        self.texts.append(text)
        return type("Encoding", (), {"ids": list(range(len(text.split())))})()

    def run(self, _outputs: list[str], feed: dict[str, np.ndarray]) -> list[np.ndarray]:
        assert feed["input_ids"].dtype == np.int64
        return [self.vector[np.newaxis] * 2]


def unpack(packed: str) -> np.ndarray:
    import base64  # noqa: PLC0415

    return np.frombuffer(base64.b64decode(packed), "<f2").astype(np.float32)


def test_search_vectors(api: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """?embed=1 gives the picture's CLIP vector; /text gives a sentence's; both unit length, float16."""
    picture = np.random.default_rng(2).standard_normal(512).astype(np.float32)
    sentence = np.random.default_rng(3).standard_normal(512).astype(np.float32)
    monkeypatch.setattr(server, "clip", FakeClip(picture))
    use_faces(monkeypatch)
    jpeg = cv2.imencode(".jpg", photo())[1].tobytes()
    assert "clip" not in api("POST", "/analyze", jpeg)[1]
    status, answer = api("POST", "/analyze?embed=1", jpeg)
    assert status == 200 and "package" not in answer
    assert np.allclose(unpack(answer["clip"]), picture / np.linalg.norm(picture), atol=1e-3)

    assert api("POST", "/text", json.dumps({"text": "a red car"}).encode())[0] == 503  # no text model yet
    text = FakeText(sentence)
    monkeypatch.setattr(server, "clip_text", text)
    monkeypatch.setattr(server, "tokenizer", text)
    status, answer = api("POST", "/text", json.dumps({"text": " a red car "}).encode())
    assert status == 200 and text.texts == ["a photo of a red car"]
    assert np.allclose(unpack(answer["clip"]), sentence / np.linalg.norm(sentence), atol=1e-3)
    assert api("POST", "/text", b'{"text": ""}')[0] == 422
    assert api("POST", "/text", b"[1]")[0] == 422
    assert api("POST", "/text", json.dumps({"text": "x" * 201}).encode())[0] == 422


class FakePlates:
    """Stands in for the plate detector and reader: one plate at `spot` (in the crop), reading `text`."""

    def __init__(self, text: str, spot: tuple[int, int, int, int] = (100, 200, 180, 240), score: float = 0.9) -> None:
        self.text, self.spot, self.score = text, spot, score
        self.crops: list[tuple[int, ...]] = []

    def run(self, outputs: list[str] | None, feed: dict[str, np.ndarray]) -> list[np.ndarray]:
        if "images" in feed:  # the detector, on the 384 px letterboxed crop
            self.crops.append(feed["images"].shape)
            return [np.array([[0, *self.spot, 0, self.score]], np.float32)]
        assert outputs == ["plate"] and feed["input"].shape == (1, 64, 128, 3)
        odds = np.full((10, 37), 0.001, np.float32)
        for slot, char in enumerate(self.text.ljust(10, "_")):
            odds[slot, server.PLATE_ALPHABET.index(char)] = 0.95
        return [odds[np.newaxis]]


def test_plates(api: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """?plates=1 reads the plate of each of the biggest vehicles into it; unsure readings and people are left."""
    found = [
        {"label": "car", "group": "vehicle", "score": 0.9, "box": [20, 20, 200, 150]},
        {"label": "person", "group": "person", "score": 0.9, "box": [0, 0, 50, 100]},
    ]
    monkeypatch.setattr(server, "objects", lambda image: [dict(o) for o in found])
    use_faces(monkeypatch)
    fake = FakePlates("ABC123")
    monkeypatch.setattr(server, "plate_detector", fake)
    monkeypatch.setattr(server, "plate_reader", fake)
    jpeg = cv2.imencode(".jpg", photo())[1].tobytes()
    assert all("plate" not in o for o in api("POST", "/analyze", jpeg)[1]["objects"]) and not fake.crops
    car, person = api("POST", "/analyze?plates=1", jpeg)[1]["objects"]
    assert car["plate"] == {"text": "ABC123", "score": 0.95} and "plate" not in person
    assert fake.crops == [(1, 3, 384, 384)]

    monkeypatch.setitem(server.SETTINGS, "plate_read", 0.99)  # the reader isn't that sure
    assert "plate" not in api("POST", "/analyze?plates=1", jpeg)[1]["objects"][0]
    monkeypatch.setitem(server.SETTINGS, "plate_read", 0.6)
    fake.score = 0.3  # no plate the detector is sure of
    assert "plate" not in api("POST", "/analyze?plates=1", jpeg)[1]["objects"][0]
