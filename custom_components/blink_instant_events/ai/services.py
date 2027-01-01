"""Actions for smart detection, for any camera: teach, correct or forget a face, set where detections count,
analyze a camera's picture now.

Teaching, correcting, forgetting and zones are admin-only (they decide whose visits stay quiet). A photo comes
from a camera entity, a file in a folder Home Assistant allows (allowlist_external_dirs, e.g. /media), or a face
in a past detection (its `detection_id`; `face` picks one by the number on the picture when there are several).
"""

from __future__ import annotations

from datetime import timedelta
import json
from pathlib import Path
from typing import Any
from urllib.parse import quote

from aiohttp import ClientError
import voluptuous as vol

from homeassistant.components.camera import async_get_image
from homeassistant.components.http.auth import async_sign_path
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv, device_registry as dr, entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.service import async_register_admin_service
from homeassistant.util import dt as dt_util, slugify
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM

from ..const import CONF_CAMERA, DOMAIN, PRO_URL, SIGNAL_ALERTS, SIGNAL_DETECTION
from ..pro import is_pro
from ..providers.base import Source
from .alerts import MIN_SCORE as ALERT_SCORE, SCENES, rivals
from .digest import digest
from .pipeline import API, IMAGE_TTL, KEEP, detection_key, get_pipeline
from .plates import normalize
from .search import MIN_SCORE, pack, rank, unpack
from .views import MAX_PHOTO, needs_pro_to_add

DETECTION = vol.Match(r"^[0-9a-f]{24}$")  # detection ids are 24 hex characters; nothing else may reach a file path
PHOTO = vol.Schema(
    {
        vol.Required("name"): vol.All(cv.string, vol.Length(min=1, max=40)),
        vol.Exclusive("camera", "photo"): cv.entity_domain("camera"),
        vol.Exclusive("file", "photo"): cv.string,
        vol.Exclusive("detection", "photo"): DETECTION,
        vol.Optional("face", default=1): vol.All(vol.Coerce(int), vol.Range(min=1, max=20)),
        vol.Optional("force", default=False): cv.boolean,
    }
)
NAME = vol.Schema({vol.Required("name"): vol.All(cv.string, vol.Length(min=1, max=40))})
NOT_THEM = vol.Schema(
    {vol.Required("detection"): DETECTION, vol.Required("name"): vol.All(cv.string, vol.Length(min=1, max=40))}
)
PERCENT = vol.All(vol.Coerce(float), vol.Range(min=0, max=100))


def _polygon(points: list) -> list:
    if len(points) in (1, 2):
        raise vol.Invalid("A zone needs at least 3 points (or none, for the whole picture)")
    return points


ZONE = vol.Schema(
    {
        vol.Required("camera"): cv.entity_id,
        vol.Optional("zone", default=[]): vol.All(
            cv.ensure_list, [vol.ExactSequence([PERCENT, PERCENT])], vol.Length(max=50), _polygon
        ),
        vol.Optional("alert_only", default=False): cv.boolean,
    }
)
SNAPSHOT = vol.Schema({vol.Required("camera"): cv.entity_domain("camera")})


def _plate(value: Any) -> str:
    plate = normalize(cv.string(value))
    if not 2 <= len(plate) <= 10:
        raise vol.Invalid("A plate has 2 to 10 letters and digits")
    return plate


VEHICLE = vol.Schema(
    {vol.Required("plate"): _plate, vol.Required("name"): vol.All(cv.string, vol.Length(min=1, max=40))}
)
PLATE = vol.Schema({vol.Required("plate"): _plate})
SEARCH = vol.Schema(
    {
        vol.Required("query"): vol.All(cv.string, vol.Length(min=1, max=200)),
        vol.Optional("hours", default=KEEP.days * 24): vol.All(vol.Coerce(float), vol.Range(min=1, max=KEEP.days * 24)),
        vol.Optional("limit", default=5): vol.All(vol.Coerce(int), vol.Range(min=1, max=20)),
        vol.Optional("min_score", default=MIN_SCORE): vol.All(vol.Coerce(float), vol.Range(min=0, max=1)),
    }
)
SENTENCE = vol.All(cv.string, vol.Length(min=1, max=200))
ALERT_NAME = vol.All(cv.string, vol.Length(min=1, max=40))
ALERT = vol.Schema(
    {
        vol.Required("name"): ALERT_NAME,
        vol.Required("sentence"): SENTENCE,
        vol.Optional("instead", default=[]): vol.All(cv.ensure_list, [SENTENCE], vol.Length(max=5)),
        vol.Optional("cameras", default=[]): cv.entity_ids,
        vol.Optional("min_score", default=ALERT_SCORE): vol.All(vol.Coerce(float), vol.Range(min=0.05, max=0.99)),
    }
)
ALERT_ONLY = vol.Schema({vol.Required("name"): ALERT_NAME})
NOT_THIS_ALERT = vol.Schema({vol.Required("detection"): DETECTION, vol.Required("name"): ALERT_NAME})
DIGEST = vol.Schema(
    {vol.Optional("hours", default=24): vol.All(vol.Coerce(float), vol.Range(min=1, max=KEEP.days * 24))}
)


async def _picture(hass: HomeAssistant, data: dict[str, Any]) -> bytes:
    if camera := data.get("camera"):
        try:
            return (await async_get_image(hass, camera, timeout=10)).content
        except HomeAssistantError as err:
            raise HomeAssistantError(f"{camera} gave no picture: {err}") from err
    if detection := data.get("detection"):
        path = get_pipeline(hass).face_path(detection, data.get("face", 1))
        face = await hass.async_add_executor_job(lambda: path.read_bytes() if path.is_file() else None)
        if face is None:
            raise ServiceValidationError(
                f"Detection {detection} has no face {data.get('face', 1)} to learn (or is older than 7 days)"
            )
        return face
    if not (file := data.get("file")):
        raise ServiceValidationError("Give a camera, a file or a detection")

    def read() -> bytes:
        path = Path(file)
        if not hass.config.is_allowed_path(str(path)):
            raise ServiceValidationError(f"{file} is not in a folder Home Assistant allows")
        if not path.is_file() or path.stat().st_size > MAX_PHOTO:
            raise ServiceValidationError(f"{file} is not a photo of at most 10 MB")
        return path.read_bytes()

    return await hass.async_add_executor_job(read)


async def _vision(hass: HomeAssistant, method: str, path: str, body: bytes | None = None) -> dict[str, Any]:
    try:
        status, answer, _kind = await get_pipeline(hass).async_request(method, path, body)
    except (ClientError, TimeoutError) as err:
        raise HomeAssistantError(f"Camera Vision did not answer: {type(err).__name__}") from err
    text = answer.decode(errors="replace")
    if status == 404 and "Not found" in text:
        raise HomeAssistantError("Camera Vision is too old for this; update the Camera Vision add-on")
    if status != 200:
        raise HomeAssistantError(f"Camera Vision said {status}: {text[:200]}")
    try:
        return json.loads(text)
    except ValueError as err:
        raise HomeAssistantError("Camera Vision answered something other than JSON") from err


async def async_search(
    hass: HomeAssistant, query: str, hours: float, limit: int, min_score: float = MIN_SCORE
) -> list[tuple[float, dict[str, Any]]]:
    """The stored detections of the last `hours` most like the sentence, best first (Pro: the caller checks)."""
    pipeline = get_pipeline(hass)
    await pipeline.async_load()
    vector = unpack((await _vision(hass, "POST", "/text", json.dumps({"text": query}).encode()))["clip"])
    since = (dt_util.utcnow() - timedelta(hours=hours)).isoformat()
    rows = [row for row in pipeline.rows.values() if row["created_at"] >= since]
    return await hass.async_add_executor_job(rank, vector, rows, limit, min_score)


def signed_image(hass: HomeAssistant, key: str) -> str:
    """A link to the detection's picture that works without a login for IMAGE_TTL (a phone, an <img>)."""
    return async_sign_path(hass, f"{API}/{key}.jpg", IMAGE_TTL, use_content_user=True)


def _camera_source(hass: HomeAssistant, entity_id: str) -> Source:
    """The camera behind an entity: one of ours (any entity of the camera's device), or one a local entry reads."""
    for entry in hass.config_entries.async_loaded_entries(DOMAIN):
        if entry.data.get(CONF_CAMERA) == entity_id:
            return entry.runtime_data.source
    registered = er.async_get(hass).async_get(entity_id)
    device = dr.async_get(hass).async_get(registered.device_id) if registered and registered.device_id else None
    entry = hass.config_entries.async_get_entry(registered.config_entry_id) if registered else None
    if device and entry and entry.domain == DOMAIN and entry.state is ConfigEntryState.LOADED:
        data = entry.runtime_data
        if source := getattr(data, "source", None):
            return source
        ids = {value for domain, value in device.identifiers if domain == DOMAIN}
        if camera := next((cam for cam in data.coordinator.blink.cameras.values() if cam.serial in ids), None):
            return data.vision.source(camera)
    raise ServiceValidationError(f"{entity_id} is not a camera Local Camera Vision watches")


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register the actions (once per Home Assistant run)."""

    async def enroll_face(call: ServiceCall) -> ServiceResponse:
        if not is_pro(hass):
            pro = {"translation_domain": DOMAIN, "translation_placeholders": {"url": PRO_URL}}
            if "detection" in call.data:
                raise ServiceValidationError(translation_key="pro_teach", **pro)
            try:
                over = await needs_pro_to_add(hass, call.data["name"])
            except (ClientError, TimeoutError) as err:
                raise HomeAssistantError(f"Camera Vision did not answer: {type(err).__name__}") from err
            if over:
                raise ServiceValidationError(translation_key="pro_people", **pro)
        photo = await _picture(hass, call.data)
        force = "?force=1" if call.data["force"] else ""
        answer = await _vision(hass, "POST", f"/people/{quote(call.data['name'], safe='')}{force}", photo)
        if detection := call.data.get("detection"):  # a recurring visitor now has a name: no longer a stranger
            pipeline = get_pipeline(hass)
            if visitor := (pipeline.rows.get(detection, {}).get("visitor_faces") or {}).get(str(call.data["face"])):
                pipeline.visitors.forget(visitor)
        return answer

    async def delete_face(call: ServiceCall) -> ServiceResponse:
        return await _vision(hass, "DELETE", f"/people/{quote(call.data['name'], safe='')}")

    async def not_this_person(call: ServiceCall) -> ServiceResponse:
        detection, name = call.data["detection"], call.data["name"]
        path = get_pipeline(hass).named_face_path(detection, name)
        face = await hass.async_add_executor_job(lambda: path.read_bytes() if path.is_file() else None)
        if face is None:
            raise ServiceValidationError(
                f"Detection {detection} matched nobody called {name} (or is older than 7 days)"
            )
        return await _vision(hass, "POST", f"/people/{quote(name, safe='')}/not", face)

    async def set_zone(call: ServiceCall) -> None:
        source = _camera_source(hass, call.data["camera"])
        pipeline = get_pipeline(hass)
        await pipeline.async_load()
        zone = [(x / 100, y / 100) for x, y in call.data["zone"]]
        pipeline.set_zone(f"{source.entry_id}/{source.slug}", zone or None, call.data["alert_only"])

    async def process_snapshot(call: ServiceCall) -> ServiceResponse:
        camera = call.data["camera"]
        pipeline = get_pipeline(hass)
        await pipeline.async_load()
        if not pipeline.enabled:
            await pipeline.async_probe()
        picture = await _picture(hass, call.data)
        try:  # a camera we watch: its sensors, event entity and zone count, as for a motion (issue #66)
            source = _camera_source(hass, camera)
        except ServiceValidationError:  # any other camera: only the answer
            state = hass.states.get(camera)
            source = Source("", "camera", camera, slugify(camera), state.name if state else camera, "local")
        now = dt_util.utcnow()
        try:
            row = await pipeline.async_analyze(
                source, detection_key(camera, now.isoformat()), [picture], now, drop_parked_vehicles=False
            )
        except (ClientError, RuntimeError) as err:
            raise HomeAssistantError(f"Could not analyze {camera}: {err}") from err
        return {k: v for k, v in row.items() if k not in ("entry_id", "clip")}

    async_register_admin_service(
        hass, DOMAIN, "enroll_face", enroll_face, PHOTO, supports_response=SupportsResponse.OPTIONAL
    )
    async_register_admin_service(
        hass, DOMAIN, "delete_face", delete_face, NAME, supports_response=SupportsResponse.OPTIONAL
    )
    async_register_admin_service(
        hass, DOMAIN, "not_this_person", not_this_person, NOT_THEM, supports_response=SupportsResponse.OPTIONAL
    )
    async_register_admin_service(hass, DOMAIN, "set_zone", set_zone, ZONE)

    async def forget_visitors(_call: ServiceCall) -> ServiceResponse:
        pipeline = get_pipeline(hass)
        await pipeline.async_load()
        return {"forgotten": pipeline.visitors.forget()}

    async def daily_digest(call: ServiceCall) -> ServiceResponse:
        if not is_pro(hass):
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="pro_digest", translation_placeholders={"url": PRO_URL}
            )
        pipeline = get_pipeline(hass)
        await pipeline.async_load()
        since = dt_util.utcnow() - timedelta(hours=call.data["hours"])
        return digest(list(pipeline.rows.values()), since, hass.config.units is US_CUSTOMARY_SYSTEM)

    hass.services.async_register(DOMAIN, "digest", daily_digest, DIGEST, supports_response=SupportsResponse.ONLY)

    async def search(call: ServiceCall) -> ServiceResponse:
        if not is_pro(hass):
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="pro_search", translation_placeholders={"url": PRO_URL}
            )
        found = await async_search(
            hass, call.data["query"], call.data["hours"], call.data["limit"], call.data["min_score"]
        )
        return {
            "results": [
                {k: row.get(k) for k in ("id", "camera", "created_at", "summary", "labels", "people")}
                | {"score": score, "image": signed_image(hass, row["id"])}
                for score, row in found
            ]
        }

    hass.services.async_register(DOMAIN, "search", search, SEARCH, supports_response=SupportsResponse.ONLY)

    async def name_vehicle(call: ServiceCall) -> ServiceResponse:
        if not is_pro(hass):
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="pro_vehicles", translation_placeholders={"url": PRO_URL}
            )
        pipeline = get_pipeline(hass)
        await pipeline.async_load()
        pipeline.vehicles.set(call.data["plate"], call.data["name"])
        return {"vehicles": pipeline.vehicles.listing()}

    async def forget_vehicle(call: ServiceCall) -> ServiceResponse:
        pipeline = get_pipeline(hass)
        await pipeline.async_load()
        pipeline.vehicles.set(call.data["plate"], None)
        return {"vehicles": pipeline.vehicles.listing()}

    def _alert_key(name: str) -> str:
        if not any(char.isalnum() for char in name):
            raise ServiceValidationError(f"{name!r} needs letters or digits to be an alert's name")
        return slugify(name)

    async def _text(sentence: str) -> list[float]:
        return unpack((await _vision(hass, "POST", "/text", json.dumps({"text": sentence}).encode()))["clip"])

    async def add_alert(call: ServiceCall) -> ServiceResponse:
        if not is_pro(hass):
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="pro_alerts", translation_placeholders={"url": PRO_URL}
            )
        key = _alert_key(call.data["name"])
        cameras = [f"{s.entry_id}/{s.slug}" for s in (_camera_source(hass, e) for e in call.data["cameras"])]
        pipeline = get_pipeline(hass)
        await pipeline.async_load()
        sentence = await _text(call.data["sentence"])
        instead = [await _text(other) for other in call.data["instead"]]
        scenes = rivals(sentence, [await _text(scene) for scene in SCENES])
        pipeline.alerts.set(
            key,
            {
                "name": call.data["name"],
                "sentence": call.data["sentence"],
                "instead": call.data["instead"],
                "cameras": cameras,
                "min_score": call.data["min_score"],
                "vectors": [pack(vector) for vector in (sentence, *instead, *scenes)],
            },
        )
        async_dispatcher_send(hass, SIGNAL_ALERTS)
        return {"alerts": pipeline.alerts.listing()}

    async def remove_alert(call: ServiceCall) -> ServiceResponse:
        pipeline = get_pipeline(hass)
        await pipeline.async_load()
        pipeline.alerts.set(_alert_key(call.data["name"]), None)
        async_dispatcher_send(hass, SIGNAL_ALERTS)
        return {"alerts": pipeline.alerts.listing()}

    async def not_this_alert(call: ServiceCall) -> ServiceResponse:
        pipeline = get_pipeline(hass)
        await pipeline.async_load()
        detection, key = call.data["detection"], _alert_key(call.data["name"])
        row = pipeline.rows.get(detection)
        alert = pipeline.alerts.alerts.get(key)
        if row is None or alert is None or alert["name"] not in (row.get("alerts") or []) or not row.get("clip"):
            raise ServiceValidationError(
                f"Detection {detection} didn't match an alert called {call.data['name']} (or is older than 7 days)"
            )
        min_score = pipeline.alerts.not_this(key, unpack(row["clip"]))
        row["alerts"] = [name for name in row["alerts"] if name != alert["name"]]
        pipeline.save_rows()
        async_dispatcher_send(hass, SIGNAL_DETECTION.format(row["entry_id"]), row["slug"])
        return {"name": alert["name"], "min_score": min_score}

    async_register_admin_service(
        hass, DOMAIN, "add_alert", add_alert, ALERT, supports_response=SupportsResponse.OPTIONAL
    )
    async_register_admin_service(
        hass, DOMAIN, "remove_alert", remove_alert, ALERT_ONLY, supports_response=SupportsResponse.OPTIONAL
    )
    async_register_admin_service(
        hass, DOMAIN, "not_this_alert", not_this_alert, NOT_THIS_ALERT, supports_response=SupportsResponse.OPTIONAL
    )
    async_register_admin_service(
        hass, DOMAIN, "name_vehicle", name_vehicle, VEHICLE, supports_response=SupportsResponse.OPTIONAL
    )
    async_register_admin_service(
        hass, DOMAIN, "forget_vehicle", forget_vehicle, PLATE, supports_response=SupportsResponse.OPTIONAL
    )
    async_register_admin_service(
        hass, DOMAIN, "forget_visitors", forget_visitors, vol.Schema({}), supports_response=SupportsResponse.OPTIONAL
    )
    hass.services.async_register(
        DOMAIN, "process_snapshot", process_snapshot, SNAPSHOT, supports_response=SupportsResponse.OPTIONAL
    )
