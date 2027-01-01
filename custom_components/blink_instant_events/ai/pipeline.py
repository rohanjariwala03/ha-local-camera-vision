"""Smart detection for every camera, on your own hardware.

Providers decide when to look and hand over JPEG frames with a `Source`. This module sends them to Blink
Vision (the add-on in this repo: YuNet and SFace for faces, YOLOX-S for people, vehicles and animals), decides
who was seen, keeps the best frame with boxes drawn, stores the history and announces one detection.

Recognition is a likelihood, not proof of identity: a name counts only when it matched in at least
CONFIRM_FRAMES frames (or once, very strongly); anything weaker is reported as uncertain, never as known.
"""

from __future__ import annotations

import asyncio
from dataclasses import asdict
from datetime import datetime, timedelta
import hashlib
import io
import logging
import math
from pathlib import Path
from typing import Any

from aiohttp import ClientError, ClientTimeout
from PIL import Image, ImageDraw

from homeassistant.components.ffmpeg import get_ffmpeg_manager
from homeassistant.components.http.auth import async_sign_path
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util, slugify

from ..const import CONF_VISION_TOKEN, CONF_VISION_URL, DOMAIN, EVENT_DETECTION, SIGNAL_DETECTION, SIGNAL_EVENT
from ..pro import is_pro
from ..providers.base import CameraEvent, Source
from .alerts import Alerts
from .digest import lingering_since
from .plates import Vehicles, matches
from .search import mean_vector
from .visitors import VISITOR_DAYS, Visitors

_LOGGER = logging.getLogger(__name__)

API = "/api/blink_instant_events/detections"
ADDON_SLUG = "blink_vision"
ADDON_PORT = 8000
TIMEOUT = ClientTimeout(total=30)
FRAMES = 10  # one a second from the start of a clip
KEEP = timedelta(days=7)
KEEP_ROWS = 1000
PROBE_INTERVAL = timedelta(minutes=10)
IMAGE_TTL = timedelta(hours=24)  # how long the signed image link in an event (and so in history) works
CONFIRM_FRAMES = 2  # frames a name must match in before it counts as known
TRACK_FRAMES = 2  # an unrecognized face is matched to a known one at most this many frames away
TRACK_DISTANCE = 1.5  # face sizes a face may move per frame (about a second) and still be the same one
STRONG_MATCH = 0.5  # SFace cosine similarity at which one frame is enough (the add-on's threshold is 0.363)
PETS = {"cat", "dog"}  # and Camera Vision's "package" (Pro): CLIP's likelihood, in frames that show one
PARKED_IOU = 0.6  # a vehicle box overlapping one from the camera's previous detection this much is parked
ZONE_COLOR = (0, 255, 255)
COLORS = {
    "known": (46, 204, 113),
    "uncertain": (255, 59, 48),
    "face": (255, 149, 0),
    "person": (10, 132, 255),
    "vehicle": (191, 90, 242),
    "animal": (255, 214, 10),
}


def _match(face: dict[str, Any]) -> str:
    """known, uncertain or unknown; add-ons before 0.2 only send a name (or None)."""
    return face.get("match") or ("known" if face.get("name") else "unknown")


def _same_face(
    a: dict[str, Any], frame_a: dict[str, Any], b: dict[str, Any], frame_b: dict[str, Any], gap: int
) -> bool:
    """Whether one face could have moved from a to b in `gap` frames: TRACK_DISTANCE face sizes a frame."""
    ax, ay, aw, ah = _norm(a["box"], frame_a)
    bx, by, bw, bh = _norm(b["box"], frame_b)
    size = max(aw, ah, bw, bh)
    return math.dist((ax + aw / 2, ay + ah / 2), (bx + bw / 2, by + bh / 2)) <= TRACK_DISTANCE * size * gap


def _tracked_to(index: int, face: dict[str, Any], frames: list[dict[str, Any]], known: set[str]) -> bool:
    """Whether an unrecognized face is a confirmed person seen nearby in a frame close by (issue #63).

    Not if that person is also in this frame: then this face is someone else.
    ponytail: position only; someone who steps into the exact spot a known person just left counts as them.
    """
    here = {f["name"] for f in frames[index]["faces"] if _match(f) == "known"}
    for other in range(max(0, index - TRACK_FRAMES), min(len(frames), index + TRACK_FRAMES + 1)):
        for seen in frames[other]["faces"] if other != index else ():
            name = seen.get("name") if _match(seen) == "known" else None
            if name in known and name not in here:
                if _same_face(face, frames[index], seen, frames[other], abs(other - index)):
                    return True
    return False


def identities(frames: list[dict[str, Any]]) -> tuple[list[str], list[str], int, dict[str, float]]:
    """(confirmed names, uncertain names, most unknown faces in one frame, best similarity per name).

    A face recognized in some frames and not in others (turned away, in shadow) is followed by where it is,
    so one visitor isn't also counted as an unknown face.
    """
    hits: dict[str, int] = {}
    best: dict[str, float] = {}
    uncertain: set[str] = set()
    for frame in frames:
        for face in frame["faces"]:
            match = _match(face)
            if match == "known":
                name = face["name"]
                hits[name] = hits.get(name, 0) + 1
                best[name] = max(best.get(name, 0.0), float(face.get("similarity", 1.0)))
            elif match == "uncertain" and face.get("candidate"):
                uncertain.add(face["candidate"])
    known = sorted(name for name, count in hits.items() if count >= CONFIRM_FRAMES or best[name] >= STRONG_MATCH)
    per_frame = [index for index, _face in strangers(frames, known)]
    unknown = max((per_frame.count(index) for index in set(per_frame)), default=0)
    uncertain = (uncertain | set(hits)) - set(known)
    return known, sorted(uncertain), unknown, {name: round(best[name], 3) for name in known}


def strangers(frames: list[dict[str, Any]], known: list[str]) -> list[tuple[int, dict[str, Any]]]:
    """(frame index, face) of every unknown face that isn't a confirmed person followed from a frame close by.

    "unclear" faces are too blurred to say: their person box still counts (and unknown_person, if no name).
    """
    return [
        (index, face)
        for index, frame in enumerate(frames)
        for face in frame["faces"]
        if _match(face) not in ("known", "uncertain", "unclear") and not _tracked_to(index, face, frames, set(known))
    ]


def visitor_faces(
    frames: list[dict[str, Any]], found: list[tuple[int, dict[str, Any]]]
) -> list[tuple[list[float], int | None]]:
    """Strangers' fingerprints for Visitors.sighting, each with the earlier one it was followed from by position."""
    faces: list[tuple[list[float], int | None]] = []
    for n, (index, face) in enumerate(found):
        followed = next(
            (
                m
                for m in range(n - 1, -1, -1)
                if 0 < index - found[m][0] <= TRACK_FRAMES
                and _same_face(face, frames[index], found[m][1], frames[found[m][0]], index - found[m][0])
            ),
            None,
        )
        faces.append((face["feature"], followed))
    return faces


def summarize(frames: list[dict[str, Any]], seen: int = 0, vehicles: list[str] | None = None) -> dict[str, Any]:
    """One answer for an event from its frames: who, who maybe, how many unknown faces, which kinds of things.

    `seen`: how often the one stranger in it was seen lately (recurring visitors), counting this time.
    `vehicles`: the known vehicles (Pro) whose plates were read, said instead of "a vehicle".
    """
    vehicles = vehicles or []
    people, maybe, unknown, matches = identities(frames)
    labels = {obj["group"] for frame in frames for obj in frame["objects"]}
    if any(obj["label"] in PETS for frame in frames for obj in frame["objects"]):
        labels.add("pet")
    if any("package" in frame for frame in frames):
        labels.add("package")
    if vehicles:
        labels |= {"vehicle", "known_vehicle"}
    if people or maybe or unknown:
        labels.add("person")
    parts = list(people) + [f"possibly {name}" for name in maybe]
    if unknown:
        parts.append(
            f"{unknown} unknown people"
            if unknown > 1
            else f"an unknown person (seen {seen} times in {VISITOR_DAYS} days)"
            if seen > 1
            else "an unknown person"
        )
    elif "person" in labels and not parts:
        parts.append("a person")
    parts += vehicles
    parts += [
        f"an {label}" if label == "animal" else f"a {label}"
        for label in ("vehicle", "animal", "package")
        if label in labels and not (label == "vehicle" and vehicles)
    ]
    text = f"{', '.join(parts[:-1])} and {parts[-1]}" if len(parts) > 1 else (parts[0] if parts else "nothing found")
    scores = [obj.get("score", 0.0) for frame in frames for obj in frame["objects"]]
    return {
        "summary": text[0].upper() + text[1:],
        "people": people,
        "uncertain": maybe,
        "unknown_faces": unknown,
        "labels": sorted(labels),
        # The most cautious reading wins: one unknown face makes the event unknown.
        "identity": "unknown" if unknown else "uncertain" if maybe else "known" if people else None,
        "matches": matches,
        "confidence": round(max(scores), 3) if scores else None,
        # Only people you know were seen: their faces, confirmed, and no face anyone else's.
        "known_only": bool(people) and not unknown and not maybe,
        "vehicles": vehicles,
    }


def _norm(box: list[int], frame: dict[str, Any]) -> tuple[float, float, float, float]:
    """A box as fractions of its frame, so a clip and a live view of one camera compare."""
    width, height = frame.get("width") or 1, frame.get("height") or 1
    x, y, w, h = box
    return x / width, y / height, w / width, h / height


def _iou(a: tuple[float, ...], b: tuple[float, ...]) -> float:
    left, top = max(a[0], b[0]), max(a[1], b[1])
    right, bottom = min(a[0] + a[2], b[0] + b[2]), min(a[1] + a[3], b[1] + b[3])
    inter = max(0.0, right - left) * max(0.0, bottom - top)
    union = a[2] * a[3] + b[2] * b[3] - inter
    return inter / union if union else 0.0


def vehicle_boxes(frames: list[dict[str, Any]]) -> list[tuple[float, float, float, float]]:
    """Every vehicle in these frames, as fractions of the frame."""
    return [_norm(obj["box"], frame) for frame in frames for obj in frame["objects"] if obj["group"] == "vehicle"]


def drop_parked(frames: list[dict[str, Any]], parked: list[tuple[float, float, float, float]]) -> None:
    """Remove vehicles standing where one stood in the camera's previous detection: parked, not news.

    ponytail: remembered in memory per camera, so the first detection after a restart still reports a
    parked car once, and a car that leaves and returns to the same spot between detections is missed.
    """
    for frame in frames:
        frame["objects"] = [
            obj
            for obj in frame["objects"]
            if obj["group"] != "vehicle" or all(_iou(_norm(obj["box"], frame), box) < PARKED_IOU for box in parked)
        ]


type Zone = list[tuple[float, float]]  # a polygon, as fractions of the frame from its top left


def inside(x: float, y: float, zone: Zone) -> bool:
    """Whether the point is in the polygon (even-odd rule)."""
    hit = False
    for (x1, y1), (x2, y2) in zip(zone, zone[1:] + zone[:1], strict=True):
        if (y1 > y) != (y2 > y) and x < x1 + (y - y1) * (x2 - x1) / (y2 - y1):
            hit = not hit
    return hit


def _in_zone(box: list[int], frame: dict[str, Any], zone: Zone, bottom: bool) -> bool:
    x, y, w, h = box
    return inside((x + w / 2) / frame["width"], (y + (h if bottom else h / 2)) / frame["height"], zone)


def keep_in_zone(frames: list[dict[str, Any]], zone: Zone) -> None:
    """Drop what is outside the camera's zone: objects by where they stand (bottom middle), faces by their middle."""
    for frame in frames:
        if not (frame.get("width") and frame.get("height")):
            continue  # Camera Vision before 0.2 sends no frame size; nothing to measure against
        frame["objects"] = [obj for obj in frame["objects"] if _in_zone(obj["box"], frame, zone, bottom=True)]
        frame["faces"] = [face for face in frame["faces"] if _in_zone(face["box"], frame, zone, bottom=False)]


def anything_in_zone(frames: list[dict[str, Any]], zone: Zone) -> bool:
    """Whether any object stands (bottom middle) or any face is (middle) in the zone, in any frame."""
    return any(
        any(_in_zone(o["box"], frame, zone, bottom=True) for o in frame["objects"])
        or any(_in_zone(f["box"], frame, zone, bottom=False) for f in frame["faces"])
        if frame.get("width") and frame.get("height")
        else frame["objects"] or frame["faces"]  # no frame size to measure against: count it
        for frame in frames
    )


def best_frame(frames: list[dict[str, Any]]) -> int:
    """The frame that shows the most: the most faces, then the biggest ones, then people, then anything."""

    def area(rows: list[dict[str, Any]]) -> float:
        return sum(row["box"][2] * row["box"][3] for row in rows)

    def rank(frame: dict[str, Any]) -> tuple[float, ...]:
        persons = [obj for obj in frame["objects"] if obj["group"] == "person"]
        return len(frame["faces"]), area(frame["faces"]), area(persons), area(frame["objects"])

    return max(range(len(frames)), key=lambda i: rank(frames[i])) if frames else 0


def teachable(frame: dict[str, Any]) -> list[dict[str, Any]]:
    """The faces in a frame someone could put a name to (unknown or uncertain, not blurred), biggest first."""
    faces = [face for face in frame["faces"] if _match(face) in ("unknown", "uncertain")]
    return sorted(faces, key=lambda face: face["box"][2] * face["box"][3], reverse=True)


def crop_face(jpeg: bytes, box: list[int]) -> bytes:
    """A face with a face's width of margin around it: enough for the add-on to find and align it again."""
    image = Image.open(io.BytesIO(jpeg)).convert("RGB")
    x, y, w, h = box
    pad = max(w, h)
    image = image.crop(
        (max(0, x - pad), max(0, y - pad), min(image.width, x + w + pad), min(image.height, y + h + pad))
    )
    out = io.BytesIO()
    image.save(out, "JPEG", quality=95)
    return out.getvalue()


def matched_faces(frames: list[dict[str, Any]]) -> dict[str, tuple[int, list[int]]]:
    """Per name a face was matched (or possibly matched) to: (frame index, box) of its closest match."""
    best: dict[str, tuple[float, int, list[int]]] = {}
    for index, frame in enumerate(frames):
        for face in frame["faces"]:
            name = face.get("name") if _match(face) == "known" else face.get("candidate")
            similarity = float(face.get("similarity", 1.0))
            if name and similarity > best.get(name, (-1.0, 0, []))[0]:
                best[name] = (similarity, index, face["box"])
    return {name: (index, box) for name, (_s, index, box) in best.items()}


def _names(names: list[str]) -> str:
    return f"{', '.join(names[:-1])} and {names[-1]}" if len(names) > 1 else names[0]


def at_the_door(row: dict[str, Any]) -> str:
    """What a speaker can say after a doorbell press, from the most cautious reading of who it is."""
    people, maybe, unknown = row["people"], row["uncertain"], row["unknown_faces"]
    if unknown:
        stranger = "someone you don't know" if unknown == 1 else f"{unknown} people you don't know"
        who = _names([*people, stranger])
        return f"{who[0].upper()}{who[1:]} {'are' if people or unknown > 1 else 'is'} at the door"
    if maybe:
        return f"It might be {_names(maybe)} at the door"
    if people:
        return f"{_names(people)} {'are' if len(people) > 1 else 'is'} at the door"
    return "Someone is at the door" if "person" in row["labels"] else "Someone rang the doorbell"


def annotate(jpeg: bytes, frame: dict[str, Any], zone: Zone | None = None) -> bytes:
    """The frame with a box around each face (named if known) and each person, vehicle and animal.

    With more than one face to teach, those are numbered: enroll_face's `face` picks one by its number. The
    camera's zone, if it has one, is outlined.
    """
    image = Image.open(io.BytesIO(jpeg)).convert("RGB")
    draw = ImageDraw.Draw(image)
    width = max(2, image.width // 320)
    if zone:
        draw.polygon([(x * image.width, y * image.height) for x, y in zone], outline=ZONE_COLOR, width=width)
    font_size = max(14, image.height // 30)
    to_teach = teachable(frame)
    numbers = {id(face): n for n, face in enumerate(to_teach, 1)} if len(to_teach) > 1 else {}
    for obj in frame["objects"]:
        x, y, w, h = obj["box"]
        draw.rectangle((x, y, x + w, y + h), outline=COLORS.get(obj["group"], COLORS["person"]), width=width)
    for face in frame["faces"]:
        x, y, w, h = face["box"]
        match = _match(face)
        color = COLORS["known" if match == "known" else "uncertain" if match == "uncertain" else "face"]
        draw.rectangle((x, y, x + w, y + h), outline=color, width=width)
        label = (
            face["name"]
            if match == "known"
            else f"{face['candidate']}?"
            if face.get("candidate")
            else "Unclear"
            if match == "unclear"
            else "Unknown"
        )
        if number := numbers.get(id(face)):
            label = f"{number}. {label}"
        left, top, right, bottom = draw.textbbox((x, y), label, font_size=font_size)
        draw.rectangle((left - 4, top - (bottom - top) - 8, right + 4, top - 2), fill=color)
        draw.text((x, top - (bottom - top) - 6), label, fill=(0, 0, 0), font_size=font_size)
    out = io.BytesIO()
    image.save(out, "JPEG", quality=85)
    return out.getvalue()


def split_jpegs(data: bytes) -> list[bytes]:
    """ffmpeg's MJPEG pipe as separate JPEGs (0xFFD9 can't occur inside one: entropy data stuffs 0xFF)."""
    return [part + b"\xff\xd9" for part in data.split(b"\xff\xd9") if part.startswith(b"\xff\xd8")]


async def async_start_pipeline(hass: HomeAssistant, entry: ConfigEntry) -> Pipeline:
    """For one entry's lifetime: past detections loaded, the add-on found, and looked for again now and then."""
    pipeline = get_pipeline(hass)
    await pipeline.async_load()
    await pipeline.async_probe()
    entry.async_on_unload(async_track_time_interval(hass, pipeline.async_probe, PROBE_INTERVAL))
    return pipeline


def get_pipeline(hass: HomeAssistant) -> Pipeline:
    """The one pipeline every camera shares (one add-on, one history)."""
    data = hass.data.setdefault(DOMAIN, {})
    if "pipeline" not in data:
        data["pipeline"] = Pipeline(hass)
    return data["pipeline"]


class Pipeline:
    """Owns the add-on connection, the analysis lock and the stored detections."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize; async_load before the first analysis."""
        self.hass = hass
        self.ffmpeg = get_ffmpeg_manager(hass).binary
        self.url: str | None = None
        self.token: str | None = None
        self.rows: dict[str, dict[str, Any]] = {}  # detection id -> detection
        self.parked: dict[str, list[tuple[float, float, float, float]]] = {}  # camera -> its last vehicles
        self.root = Path(hass.config.cache_path(DOMAIN, "detections"))
        self._store: Store[list[dict[str, Any]]] = Store(hass, 1, f"{DOMAIN}.detections")
        self.zones: dict[str, Zone] = {}  # camera ("<entry id>/<slug>") -> where detections count
        self.alert_only: set[str] = set()  # cameras whose zone only decides in_zone; nothing is dropped
        self._zones: Store[dict[str, Any]] = Store(hass, 1, f"{DOMAIN}.zones")
        self.visitors = Visitors(hass)
        self.vehicles = Vehicles(hass)
        self.alerts = Alerts(hass)
        # ponytail: one analysis at a time across all cameras; the add-on runs one model at a time anyway.
        self._lock = asyncio.Lock()
        self._loaded = False

    @property
    def enabled(self) -> bool:
        """Whether the add-on answered."""
        return self.url is not None

    @property
    def busy(self) -> bool:
        """An analysis is running; a provider may drop frames rather than queue behind it."""
        return self._lock.locked()

    async def async_load(self) -> None:
        """Past detections, once per Home Assistant run."""
        if not self._loaded:
            self._loaded = True
            self.rows = {row["id"]: row for row in await self._store.async_load() or []}
            zones = await self._zones.async_load() or {}
            await self.visitors.async_load()
            await self.vehicles.async_load()
            await self.alerts.async_load()
            # A zone is its points, or {"points", "alert_only"} for one that only sets in_zone.
            for camera, saved in zones.items():
                points = saved["points"] if isinstance(saved, dict) else saved
                self.zones[camera] = [(x, y) for x, y in points]
                if isinstance(saved, dict) and saved.get("alert_only"):
                    self.alert_only.add(camera)

    def set_zone(self, camera: str, zone: Zone | None, alert_only: bool = False) -> None:
        """Where detections count on this camera ("<entry id>/<slug>"); None for the whole picture.

        With alert_only nothing outside is dropped: the zone only decides each detection's in_zone.
        """
        self.alert_only.discard(camera)
        if zone:
            self.zones[camera] = zone
            if alert_only:
                self.alert_only.add(camera)
        else:
            self.zones.pop(camera, None)
        self._zones.async_delay_save(self._zones_data, 1)

    def _zones_data(self) -> dict[str, Any]:
        return {
            camera: {"points": [list(p) for p in zone], "alert_only": True}
            if camera in self.alert_only
            else [list(p) for p in zone]
            for camera, zone in self.zones.items()
        }

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"} if self.token else {}

    def configured(self) -> list[tuple[str, str | None]]:
        """(url, token) set in any entry's options; then there is no need to ask the Supervisor."""
        return [
            (url.rstrip("/"), settings.get(CONF_VISION_TOKEN) or None)
            for entry in self.hass.config_entries.async_entries(DOMAIN)
            if not entry.disabled_by
            for settings in ({**entry.data, **entry.options},)
            if (url := settings.get(CONF_VISION_URL))
        ]

    async def _candidates(self) -> list[tuple[str, str | None]]:
        if configured := self.configured():
            return configured
        hosts = []
        try:
            from homeassistant.components.hassio import get_supervisor_client  # noqa: PLC0415 - only on HA OS

            hosts = [
                addon.slug.replace("_", "-")
                for addon in await get_supervisor_client(self.hass).addons.list()
                if addon.slug.endswith(ADDON_SLUG)
            ]
        except Exception as err:  # noqa: BLE001 - no Supervisor (container installs): only a configured URL works
            _LOGGER.debug("No Supervisor to find Camera Vision: %s", err)
        return [(f"http://{host}:{ADDON_PORT}", None) for host in hosts]

    async def async_probe(self, _now: datetime | None = None) -> None:
        """Find the add-on (again)."""
        found: tuple[str, str | None] | None = None
        for url, token in await self._candidates():
            try:
                async with async_get_clientsession(self.hass).get(
                    f"{url}/health", timeout=ClientTimeout(total=5)
                ) as resp:
                    if resp.status == 200:
                        found = (url, token)
                        break
            except (ClientError, TimeoutError):
                continue
        if (found and found[0]) != self.url:
            _LOGGER.info(
                "Camera Vision %s", f"found at {found[0]}" if found else "is not reachable; smart detection is off"
            )
        self.url, self.token = found if found else (None, None)

    async def async_frames(self, path: Path, count: int = FRAMES) -> list[bytes]:
        """Up to `count` JPEGs, one a second, from a video file."""
        process = await asyncio.create_subprocess_exec(
            self.ffmpeg,
            *("-hide_banner", "-loglevel", "error", "-i", str(path)),
            *("-vf", "fps=1,scale='min(1280,iw)':-2", "-frames:v", str(count)),
            *("-q:v", "3", "-c:v", "mjpeg", "-f", "image2pipe", "-"),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            out, err = await asyncio.wait_for(process.communicate(), 60)
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()
        if process.returncode != 0:
            raise RuntimeError(f"ffmpeg could not read the video: {err.decode(errors='replace')[-200:]}")
        return split_jpegs(out)

    async def async_analyze(
        self,
        source: Source,
        key: str,
        jpegs: list[bytes],
        created: datetime,
        *,
        empty: str | None = None,
        drop_parked_vehicles: bool = True,
        doorbell: bool = False,
    ) -> dict[str, Any]:
        """Analyze one event's frames, store and announce the detection. `empty` replaces "Nothing found".

        Asked for by hand (process_snapshot), parked vehicles are reported too; they are remembered either way.
        After a doorbell press the detection also says who is at the door, in a sentence a speaker can read.
        """
        jpegs = list(dict.fromkeys(jpegs))  # a still camera sends the same picture more than once
        if not jpegs or self.url is None:
            raise RuntimeError("no frames" if not jpegs else "Camera Vision is not reachable")
        await self.async_load()
        pro = is_pro(self.hass)
        camera = f"{source.entry_id}/{source.slug}"
        zone = self.zones.get(camera)
        # Packages, search and plates are Pro; without it CLIP never runs. Plates are only read once a vehicle
        # is named, and only matches are kept. CLIP looks only inside the zone: a box always in the yard is no package.
        query = {}
        if pro:
            query = {"packages": "1", "embed": "1"} | ({"plates": "1"} if self.vehicles.plates else {})
            if zone:
                query["zone"] = ",".join(f"{v:.4f}" for point in zone for v in point)
        async with self._lock:
            session = async_get_clientsession(self.hass)
            frames = []
            for jpeg in jpegs:
                async with session.post(
                    f"{self.url}/analyze", params=query, data=jpeg, headers=self._headers(), timeout=TIMEOUT
                ) as resp:
                    if resp.status == 401:
                        raise RuntimeError("Camera Vision refused the token; set it up again")
                    resp.raise_for_status()
                    frames.append(await resp.json())
            vectors = [frame.pop("clip") for frame in frames if "clip" in frame]
            if zone and camera not in self.alert_only:
                keep_in_zone(frames, zone)
            seen = vehicle_boxes(frames)
            if drop_parked_vehicles:
                drop_parked(frames, self.parked.get(camera, []))
            self.parked[camera] = seen
            in_zone = anything_in_zone(frames, zone) if zone else None
            readings = [o["plate"]["text"] for frame in frames for o in frame["objects"] if o.get("plate")]
            known_vehicles = matches(readings, self.vehicles.plates) if pro else []
            best = best_frame(frames)
            image = await self.hass.async_add_executor_job(annotate, jpegs[best], frames[best], zone)
            await self.hass.async_add_executor_job(self._save_image, key, image)
            faces = teachable(frames[best])
            for number, face in enumerate(faces, 1):
                crop = await self.hass.async_add_executor_job(crop_face, jpegs[best], face["box"])
                await self.hass.async_add_executor_job(self._save, self.face_path(key, number), crop)
            # The face each name came from, so "that wasn't Alex" can tell Camera Vision which face it wasn't.
            for name, (index, box) in matched_faces(frames).items():
                crop = await self.hass.async_add_executor_job(crop_face, jpegs[index], box)
                await self.hass.async_add_executor_job(self._save, self.named_face_path(key, name), crop)
        visitors: list[str] = []
        face_visitors: dict[str, str] = {}  # teachable face number -> visitor, so "This is…" can forget them
        if pro:  # recurring visitors are Pro; without it no stranger's fingerprint is kept
            found = [(i, face) for i, face in strangers(frames, identities(frames)[0]) if face.get("feature")]
            visitors = self.visitors.sighting(visitor_faces(frames, found), created)
            of_face = {id(face): visitor for (_i, face), visitor in zip(found, visitors, strict=True)}
            face_visitors = {str(n): of_face[id(face)] for n, face in enumerate(faces, 1) if id(face) in of_face}
        described = [self.visitors.describe(visitor) for visitor in dict.fromkeys(visitors)]
        row = {
            "id": key,
            "entry_id": source.entry_id,
            "provider": source.provider,
            "location": source.location,
            "camera": source.name,
            "camera_id": source.camera_id,
            "slug": source.slug,
            "created_at": created.isoformat(),
            "analyzed_at": dt_util.utcnow().isoformat(),
            **summarize(frames, max((visitor["seen"] for visitor in described), default=0), known_vehicles),
            "visitors": described,
            "visitor_faces": face_visitors,
            # Teaching from a detection and the doorbell sentence are Pro; 0 also hides the alerts' "This is…".
            "faces_to_teach": len(faces) if pro else 0,
            "doorbell": doorbell,
            "in_zone": in_zone,  # None without a zone
            "clip": mean_vector(vectors),  # for search (Pro); not in events or attributes
        }
        row["alerts"] = self.alerts.check(row["clip"], camera) if pro and row["clip"] else []
        if empty and not row["labels"]:
            row["summary"] = empty
        row["at_the_door"] = at_the_door(row) if doorbell and pro else None
        since = lingering_since(self.rows.values(), row) if pro else None  # loitering is Pro
        row["lingering_since"] = since
        row["lingering"] = round((created - datetime.fromisoformat(since)).total_seconds()) if since else 0
        self.rows[key] = row
        self._prune()
        self.save_rows()
        self._announce(row, source)
        return row

    def save_rows(self) -> None:
        """Keep the detections (soon, not on every change)."""
        self._store.async_delay_save(lambda: list(self.rows.values()), 5)

    def image_path(self, key: str) -> Path:
        """Where a detection's annotated best frame is kept."""
        return self.root / f"{key}.jpg"

    def named_face_path(self, key: str, name: str) -> Path:
        """Where the face the detection matched to `name` is kept."""
        return self.root / f"{key}.as-{slugify(name)}.jpg"

    def face_path(self, key: str, number: int) -> Path:
        """Where the detection's `number`th face to teach (1 = the biggest) is kept, cut out of the best frame."""
        return self.root / f"{key}.face{number}.jpg"

    def _save_image(self, key: str, data: bytes) -> None:
        self._save(self.image_path(key), data)

    def _save(self, path: Path, data: bytes) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def _prune(self) -> None:
        cutoff = (dt_util.utcnow() - KEEP).isoformat()
        rows = sorted(self.rows.values(), key=lambda row: row["created_at"], reverse=True)
        keep = [row for row in rows if row["created_at"] >= cutoff][:KEEP_ROWS]
        dropped = [row["id"] for row in rows[len(keep) :]]
        self.rows = {row["id"]: row for row in keep}
        if dropped:
            self.hass.async_add_executor_job(self._unlink, dropped)

    def _unlink(self, keys: list[str]) -> None:
        for key in keys:
            self.image_path(key).unlink(missing_ok=True)
            for face in (*self.root.glob(f"{key}.face*.jpg"), *self.root.glob(f"{key}.as-*.jpg")):
                face.unlink(missing_ok=True)

    @callback
    def _announce(self, row: dict[str, Any], source: Source) -> None:
        """The detection event (with a signed image link a phone can open) and the per-camera entities."""
        image = async_sign_path(self.hass, f"{API}/{row['id']}.jpg", IMAGE_TTL, use_content_user=True)
        event = CameraEvent(source.camera_id, source.provider, EVENT_DETECTION, source.location, True)
        attributes = {
            **{k: v for k, v in asdict(event).items() if k not in ("camera_id", "event_type", "timestamp")},
            "camera": row["camera"],
            "detection_id": row["id"],
            "clip_id": row["id"],  # the name automations used before there were other providers
            "clip_created_at": row["created_at"],
            "timestamp": row["analyzed_at"],
            **{k: row[k] for k in PUBLIC},
            "image": image,
        }
        async_dispatcher_send(
            self.hass, SIGNAL_EVENT.format(source.entry_id, source.camera_id), EVENT_DETECTION, attributes
        )
        async_dispatcher_send(self.hass, SIGNAL_DETECTION.format(source.entry_id), source.slug)

    def latest(self, entry_id: str, slug: str) -> dict[str, Any] | None:
        """The camera's newest detection (rows from before 0.7 belong to the Blink entry)."""
        return max(
            (row for row in self.rows.values() if row["slug"] == slug and row.get("entry_id", entry_id) == entry_id),
            key=lambda row: row["created_at"],
            default=None,
        )

    def public(self, key: str) -> dict[str, Any] | None:
        """What a listing shows about a detection."""
        row = self.rows.get(key)
        if row is None:
            return None
        return {k: row.get(k) for k in PUBLIC} | {"image_url": f"{API}/{key}.jpg"}

    async def async_request(self, method: str, path: str, data: bytes | None = None) -> tuple[int, bytes, str]:
        """Pass a people request through to the add-on: (status, body, content type)."""
        if self.url is None:
            await self.async_probe()
        if self.url is None:
            return 503, b'{"error": "Camera Vision is not installed or not running"}', "application/json"
        async with async_get_clientsession(self.hass).request(
            method, f"{self.url}{path}", data=data, headers=self._headers(), timeout=TIMEOUT
        ) as resp:
            return resp.status, await resp.read(), resp.content_type


PUBLIC = (
    "summary",
    "people",
    "uncertain",
    "unknown_faces",
    "labels",
    "identity",
    "matches",
    "confidence",
    "known_only",
    "faces_to_teach",
    "visitors",
    "doorbell",
    "at_the_door",
    "vehicles",
    "alerts",
    "in_zone",
    "lingering",
    "lingering_since",
)


def detection_key(*parts: object) -> str:
    """A stable, opaque 24-hex id for a detection (the image URL accepts nothing else)."""
    return hashlib.sha256("|".join(str(part) for part in parts).encode()).hexdigest()[:24]
