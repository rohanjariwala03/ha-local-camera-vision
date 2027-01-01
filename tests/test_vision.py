"""Smart detection (Camera Vision), the people API and show_on_tv."""

from __future__ import annotations

from datetime import timedelta
from http import HTTPStatus
import io
import json
from pathlib import Path
import shutil
import subprocess
from unittest.mock import AsyncMock, MagicMock, patch

from PIL import Image
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed, async_mock_service
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.blink_instant_events.ai.pipeline import (
    anything_in_zone,
    at_the_door,
    best_frame,
    drop_parked,
    inside,
    keep_in_zone,
    split_jpegs,
    summarize,
    vehicle_boxes,
)
from custom_components.blink_instant_events.const import CONF_LIVE_LOOK, CONF_VISION_URL
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

VISION = "http://vision.test:8000"
JSON = {"Content-Type": "application/json"}
FFMPEG = shutil.which("ffmpeg") or pytest.importorskip("imageio_ffmpeg").get_ffmpeg_exe()


def frame(faces: list[str | None] = (), objects: list[str] = ()) -> dict:
    groups = {"person": "person", "car": "vehicle", "dog": "animal"}
    return {
        "faces": [{"name": n, "box": [10, 10, 40, 40]} for n in faces],
        "objects": [{"label": o, "group": groups[o], "box": [0, 0, 100, 200]} for o in objects],
    }


@pytest.mark.parametrize(
    ("frames", "summary", "known_only"),
    [
        ([frame(["Rohan"], ["person"])], "Rohan", True),
        ([frame(["Rohan"]), frame([None])], "Rohan", True),  # the same face, not recognized once (#63)
        ([frame(["Rohan", None])], "Rohan and an unknown person", False),
        ([frame([None, None])], "2 unknown people", False),
        ([frame(objects=["person"])], "A person", False),
        ([frame(objects=["car"]), frame(objects=["dog"])], "A vehicle and an animal", False),
        ([frame(["Rohan", "Priya"], ["car"])], "Priya, Rohan and a vehicle", True),
        ([frame(objects=["person"]), frame() | {"package": 0.8}], "A person and a package", False),  # Pro
        ([frame()], "Nothing found", False),
    ],
)
def test_summarize(frames: list[dict], summary: str, known_only: bool) -> None:
    """One sentence for a clip, and whether only known people were in it."""
    result = summarize(frames)
    assert result["summary"] == summary
    assert result["known_only"] is known_only


def test_best_frame_and_split() -> None:
    """Faces beat bodies beat anything; the MJPEG pipe splits into whole JPEGs."""
    assert best_frame([frame(objects=["car"]), frame(objects=["person"]), frame([None])]) == 2
    assert best_frame([frame(objects=["car"]), frame(objects=["person"])]) == 1
    assert split_jpegs(b"\xff\xd8a\xff\xd9\xff\xd8b\xff\xd9") == [b"\xff\xd8a\xff\xd9", b"\xff\xd8b\xff\xd9"]


@pytest.fixture
def clip_file(tmp_path: Path) -> Path:
    """A 3 s test clip."""
    path = tmp_path / "clip.mp4"
    subprocess.run(
        [
            FFMPEG,
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc=size=640x360:rate=10",
            "-t",
            "3",
            "-pix_fmt",
            "yuv420p",
            str(path),
        ],
        check=True,
    )
    return path


async def test_detection_end_to_end(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_fcm: MagicMock,
    mock_account: MagicMock,
    mock_blink: MagicMock,
    aioclient_mock: AiohttpClientMocker,
    hass_client,
    clip_file: Path,
) -> None:
    """Motion push -> clip -> frames -> Camera Vision -> event, image entity, clip label, picture."""
    aioclient_mock.get(f"{VISION}/health", json={"ok": True})
    aioclient_mock.post(
        f"{VISION}/analyze",
        json={
            "faces": [{"name": "Rohan", "box": [50, 50, 60, 60]}],
            "objects": [{"label": "person", "group": "person", "box": [20, 20, 200, 300]}],
        },
    )
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, options={CONF_VISION_URL: VISION})
    clip = {
        "source": "cloud",
        "slug": "backyard",
        "camera_name": "Backyard",
        "created_at": dt_util.utcnow(),
        "size": 1,
        "url": "https://rest-u001/clip.mp4",
    }
    with (
        patch("custom_components.blink_instant_events.providers.blink.vision.WAIT_FOR_CLIP", (0,)),
        patch(
            "custom_components.blink_instant_events.providers.blink.clips.Clips.async_list",
            AsyncMock(return_value=[clip]),
        ),
        patch(
            "custom_components.blink_instant_events.providers.blink.clips.Clips.async_clip",
            AsyncMock(return_value=clip_file),
        ),
        patch("custom_components.blink_instant_events.providers.blink.clips.Clips.cached", return_value=None),
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
        data = config_entry.runtime_data
        data.vision.pipeline.ffmpeg = FFMPEG
        assert data.vision.enabled

        body = {"created_at": dt_util.utcnow().isoformat(), "event_type": "pir", "camera_id": 100001}
        data.listener._on_push({"data": json.dumps(body)}, "p1")
        await hass.async_block_till_done(wait_background_tasks=True)

        event = hass.states.get("event.backyard_blink_event")
        assert event.attributes["event_type"] == "detection"
        assert event.attributes["summary"] == "Rohan"
        assert event.attributes["known_only"] is True
        assert "authSig=" in event.attributes["image"]

        image = hass.states.get("image.backyard_last_detection")
        assert image.state != "unavailable"
        assert image.attributes["people"] == ["Rohan"]

        client = await hass_client()
        listed = await (await client.get("/api/blink_instant_events/clips?source=cloud")).json()
        assert listed["smart_detection"] is True
        assert listed["clips"][0]["detection"]["summary"] == "Rohan"
        resp = await client.get(listed["clips"][0]["detection"]["image_url"])
        assert resp.status == HTTPStatus.OK
        picture = Image.open(io.BytesIO(await resp.read()))
        assert picture.size == (640, 360)
        # Analyzed once: a second push finds nothing new.
        calls = aioclient_mock.call_count
        data.listener._on_push({"data": json.dumps(body | {"unique_id": "x2"})}, "p2")
        await hass.async_block_till_done(wait_background_tasks=True)
        assert aioclient_mock.call_count == calls


async def test_live_look(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_fcm: MagicMock,
    mock_account: MagicMock,
    mock_blink: MagicMock,
    aioclient_mock: AiohttpClientMocker,
    clip_file: Path,
) -> None:
    """No clips: a push opens live view, reads its video, and leaves a viewer's session alone."""
    aioclient_mock.get(f"{VISION}/health", json={"ok": True})
    aioclient_mock.post(
        f"{VISION}/analyze",
        json={"faces": [], "objects": [{"label": "car", "group": "vehicle", "box": [20, 20, 200, 100]}]},
    )
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, options={CONF_VISION_URL: VISION, CONF_LIVE_LOOK: True})
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    vision = config_entry.runtime_data.vision
    vision.pipeline.ffmpeg = FFMPEG
    live = vision.live = MagicMock(sessions={}, viewers={})
    session = MagicMock(wait_ready=AsyncMock())

    async def start(slug: str, viewer: str) -> MagicMock:
        live.sessions[slug] = session
        return session

    live.get_or_start = AsyncMock(side_effect=start)
    live.async_stop = AsyncMock(side_effect=lambda slug: live.sessions.pop(slug))
    live.last_liveview_mp4 = AsyncMock(return_value=clip_file)
    body = {"created_at": dt_util.utcnow().isoformat(), "event_type": "pir", "camera_id": 100001}
    with patch("custom_components.blink_instant_events.providers.blink.vision.LOOK_SECONDS", 0):
        config_entry.runtime_data.listener._on_push({"data": json.dumps(body)}, "p1")
        await hass.async_block_till_done(wait_background_tasks=True)
        live.async_stop.assert_awaited_once_with("backyard")
        assert hass.states.get("event.backyard_blink_event").attributes["summary"] == "A vehicle"

        # Someone opened the camera during the look: their session stays up and isn't read.
        live.get_or_start = AsyncMock(
            side_effect=lambda slug, viewer: live.viewers.update({f"{slug}:app": 1}) or session
        )
        live.async_stop.reset_mock()
        config_entry.runtime_data.listener._on_push({"data": json.dumps(body | {"unique_id": "x2"})}, "p2")
        await hass.async_block_till_done(wait_background_tasks=True)
        live.async_stop.assert_not_awaited()
        assert len(vision.pipeline.rows) == 1

        # Nobody in view by the time it looked.
        aioclient_mock.clear_requests()
        aioclient_mock.get(f"{VISION}/health", json={"ok": True})
        aioclient_mock.post(f"{VISION}/analyze", json={"faces": [], "objects": []})
        live.viewers.clear()
        live.get_or_start = AsyncMock(side_effect=start)
        config_entry.runtime_data.listener._on_push({"data": json.dumps(body | {"unique_id": "x3"})}, "p3")
        await hass.async_block_till_done(wait_background_tasks=True)
        assert hass.states.get("event.backyard_blink_event").attributes["summary"] == "Gone before the camera looked"

    # The daily budget: three looks used, a limit of three, so the fourth push doesn't wake the camera.
    live.get_or_start.reset_mock()
    with (
        patch("custom_components.blink_instant_events.providers.blink.vision.LOOK_SECONDS", 0),
        patch("custom_components.blink_instant_events.providers.blink.vision.DEFAULT_LIVE_LOOK_LIMIT", 3),
    ):
        config_entry.runtime_data.listener._on_push({"data": json.dumps(body | {"unique_id": "x4"})}, "p4")
        await hass.async_block_till_done(wait_background_tasks=True)
    live.get_or_start.assert_not_awaited()


async def test_people_api(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_fcm: MagicMock,
    mock_account: MagicMock,
    mock_blink: MagicMock,
    aioclient_mock: AiohttpClientMocker,
    hass_client,
) -> None:
    """Passed through to Camera Vision; 503 when it isn't running."""
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    client = await hass_client()
    resp = await client.get("/api/blink_instant_events/people")
    assert resp.status == HTTPStatus.SERVICE_UNAVAILABLE

    aioclient_mock.get(f"{VISION}/health", json={"ok": True})
    aioclient_mock.get(f"{VISION}/people", json={"people": [{"name": "Rohan J", "photos": 2}]}, headers=JSON)
    aioclient_mock.post(f"{VISION}/people/Rohan%20J", json={"name": "Rohan J", "photos": 3}, headers=JSON)
    aioclient_mock.delete(f"{VISION}/people/Rohan%20J", json={"deleted": "Rohan J"}, headers=JSON)
    hass.config_entries.async_update_entry(config_entry, options={CONF_VISION_URL: VISION})
    config_entry.runtime_data.vision.pipeline.url = None  # re-probed on the next request
    assert (await (await client.get("/api/blink_instant_events/people")).json())["people"][0]["photos"] == 2
    resp = await client.post("/api/blink_instant_events/people/Rohan%20J", data=b"\xff\xd8jpeg")
    assert (await resp.json())["photos"] == 3
    assert (await client.delete("/api/blink_instant_events/people/Rohan%20J")).status == HTTPStatus.OK


async def test_show_on_tv(hass: HomeAssistant, setup_entry: MockConfigEntry) -> None:
    """Casts the live view's HLS URL as a live stream; leaves a TV that is off alone."""
    play = async_mock_service(hass, "media_player", "play_media")
    async_mock_service(hass, "media_player", "media_stop")
    hass.states.async_set("media_player.tv", "on")
    await hass.services.async_call(
        "blink_instant_events",
        "show_on_tv",
        {"camera": "camera.front_door", "media_player": "media_player.tv"},
        blocking=True,
    )
    assert len(play) == 1
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=61))
    await hass.async_block_till_done()
    assert "/api/blink_instant_events/cameras/front_door/hls/index.m3u8?token=" in play[0].data["media_content_id"]
    assert play[0].data["extra"]["stream_type"] == "LIVE"

    hass.states.async_set("media_player.tv", "off")
    await hass.services.async_call(
        "blink_instant_events",
        "show_on_tv",
        {"camera": "camera.front_door", "media_player": "media_player.tv"},
        blocking=True,
    )
    assert len(play) == 1


@pytest.fixture(autouse=True)
def internal_url(hass: HomeAssistant) -> None:
    """show_on_tv needs a local URL for the TV to fetch."""
    hass.config.internal_url = "http://192.168.1.2:8123"


def face(name: str | None, similarity: float, match: str | None = None, candidate: str | None = None) -> dict:
    return {"name": name, "similarity": similarity, "match": match, "candidate": candidate, "box": [1, 1, 40, 40]}


def test_identity_needs_confirmation() -> None:
    """A weak match in one frame is only "possibly"; two frames (or one strong match) make it known."""
    weak = {"faces": [face("Rohan", 0.40)], "objects": []}
    once = summarize([weak, {"faces": [], "objects": []}])
    assert (once["summary"], once["identity"], once["known_only"]) == ("Possibly Rohan", "uncertain", False)
    twice = summarize([weak, weak])
    assert (twice["people"], twice["identity"], twice["known_only"]) == (["Rohan"], "known", True)
    assert twice["matches"] == {"Rohan": 0.4}
    strong = summarize([{"faces": [face("Rohan", 0.62)], "objects": []}])
    assert strong["identity"] == "known"


def test_unclear_face_does_not_make_a_known_visitor_unknown() -> None:
    """One blurred frame of someone you know: still known, no unknown face."""
    seen = {"faces": [face("Rohan", 0.40, "known")], "objects": [{"label": "person", "group": "person"}]}
    blurred = {"faces": [face(None, 0.1, "unclear")], "objects": [{"label": "person", "group": "person"}]}
    result = summarize([seen, blurred, seen])
    assert (result["identity"], result["unknown_faces"], result["known_only"]) == ("known", 0, True)
    alone = summarize([blurred])  # a stranger seen only blurred is still a person nobody recognized
    assert (alone["identity"], alone["labels"], alone["people"]) == (None, ["person"], [])


def test_one_visitor_recognized_in_some_frames_only() -> None:
    """Issue #63: a known face that turns away for a frame isn't also an unknown face; a stranger still is."""

    def at(name: str | None, x: int, match: str) -> dict:
        return {"name": name, "similarity": 0.6 if name else 0.1, "match": match, "box": [x, 100, 40, 40]}

    def shot(*faces: dict) -> dict:
        return {"width": 1280, "height": 720, "faces": list(faces), "objects": []}

    walking = [shot(at("Rohan", 100, "known")), shot(at(None, 140, "unknown")), shot(at("Rohan", 180, "known"))]
    result = summarize(walking)
    assert (result["summary"], result["unknown_faces"], result["known_only"]) == ("Rohan", 0, True)
    # Someone else across the picture, or beside Rohan in the same frame, is still a stranger.
    far = summarize([shot(at("Rohan", 100, "known")), shot(at(None, 900, "unknown"))])
    beside = summarize([shot(at("Rohan", 100, "known"), at(None, 160, "unknown")), shot(at(None, 140, "unknown"))])
    assert far["unknown_faces"] == beside["unknown_faces"] == 1
    # Too many frames away to follow.
    late = summarize([shot(at("Rohan", 100, "known")), *[shot() for _ in range(2)], shot(at(None, 100, "unknown"))])
    assert late["identity"] == "unknown"


def test_uncertain_and_unknown_never_count_as_known() -> None:
    """The add-on's uncertain band names a candidate; any unknown face makes the whole event unknown."""
    frames = [
        {"faces": [face(None, 0.31, "uncertain", "Priya")], "objects": [{"label": "dog", "group": "animal"}]},
        {"faces": [face("Rohan", 0.7), face(None, 0.1, "unknown")], "objects": []},
    ]
    result = summarize(frames)
    assert result["summary"] == "Rohan, possibly Priya, an unknown person and an animal"
    assert result["identity"] == "unknown" and result["known_only"] is False
    assert {"person", "animal", "pet"} <= set(result["labels"])


def test_parked_vehicle_is_not_news() -> None:
    """A car where one stood last time is dropped; a car somewhere else, and people, are kept."""

    def frame(*boxes: tuple[str, list[int]], width: int = 640) -> dict:
        objects = [{"label": label, "group": label, "score": 0.9, "box": box} for label, box in boxes]
        return {"width": width, "height": width * 9 // 16, "faces": [], "objects": objects}

    last = vehicle_boxes([frame(("vehicle", [100, 100, 200, 100]))])
    # Same car in a 1280-wide live view: the same place as a fraction of the frame.
    now = [
        frame(
            ("vehicle", [204, 198, 400, 204]),
            ("vehicle", [900, 300, 200, 100]),
            ("person", [210, 200, 50, 150]),
            width=1280,
        )
    ]
    drop_parked(now, last)
    assert [obj["box"] for obj in now[0]["objects"]] == [[900, 300, 200, 100], [210, 200, 50, 150]]
    assert summarize(now)["labels"] == ["person", "vehicle"]


@pytest.mark.parametrize(
    ("frames", "sentence"),
    [
        ([frame(["Rohan"], ["person"])], "Rohan is at the door"),
        ([frame(["Rohan", "Priya"])], "Priya and Rohan are at the door"),
        ([frame([None], ["person"])], "Someone you don't know is at the door"),
        ([frame(["Rohan", None])], "Rohan and someone you don't know are at the door"),
        ([frame([None, None])], "2 people you don't know are at the door"),
        ([{"faces": [face(None, 0.31, "uncertain", "Priya")], "objects": []}], "It might be Priya at the door"),
        ([frame(objects=["person"])], "Someone is at the door"),
        ([frame()], "Someone rang the doorbell"),
    ],
)
def test_at_the_door(frames: list[dict], sentence: str) -> None:
    """What a speaker says after a press: never more sure than the detection."""
    assert at_the_door(summarize(frames)) == sentence


STRANGER = {
    "faces": [{"name": None, "match": "unknown", "similarity": 0.1, "box": [300, 100, 60, 60]}],
    "objects": [{"label": "person", "group": "person", "box": [250, 50, 200, 300]}],
}


async def test_doorbell_look(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_fcm: MagicMock,
    mock_account: MagicMock,
    mock_blink: MagicMock,
    aioclient_mock: AiohttpClientMocker,
    clip_file: Path,
) -> None:
    """A press looks with live view even with clips (and past the daily limit), and reads a viewer's session."""
    aioclient_mock.get(f"{VISION}/health", json={"ok": True})
    aioclient_mock.post(f"{VISION}/analyze", json=STRANGER)
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, options={CONF_VISION_URL: VISION, "live_look_limit": 1})
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    vision = config_entry.runtime_data.vision
    vision.pipeline.ffmpeg = FFMPEG
    vision._looks["DOOR"] = (dt_util.now().date(), 5)  # well past today's limit
    live = vision.live = MagicMock(sessions={}, viewers={})
    session = MagicMock(wait_ready=AsyncMock(), playlist=clip_file)

    async def start(slug: str, viewer: str) -> MagicMock:
        live.sessions[slug] = session
        return session

    live.get_or_start = AsyncMock(side_effect=start)
    live.async_stop = AsyncMock(side_effect=lambda slug: live.sessions.pop(slug))
    live.last_liveview_mp4 = AsyncMock(return_value=clip_file)
    press = {"created_at": dt_util.utcnow().isoformat(), "event_type": "button_press", "camera_id": 100002}
    with patch("custom_components.blink_instant_events.providers.blink.vision.DOORBELL_LOOK_SECONDS", 0):
        config_entry.runtime_data.listener._on_push({"data": json.dumps(press)}, "p1")
        await hass.async_block_till_done(wait_background_tasks=True)
        live.async_stop.assert_awaited_once_with("front_door")
        seen = hass.states.get("event.front_door_blink_event").attributes
        assert seen["event_type"] == "detection"
        assert (seen["doorbell"], seen["at_the_door"]) == (True, "Someone you don't know is at the door")
        assert seen["faces_to_teach"] == 1
        assert vision.pipeline.face_path(seen["detection_id"], 1).is_file()

        # The doorbell is already on the TV: that live view is read, not ended or restarted.
        live.sessions["front_door"] = session
        live.get_or_start.reset_mock()
        live.async_stop.reset_mock()
        config_entry.runtime_data.listener._on_push({"data": json.dumps(press | {"unique_id": "x2"})}, "p2")
        await hass.async_block_till_done(wait_background_tasks=True)
        live.get_or_start.assert_not_awaited()
        live.async_stop.assert_not_awaited()
        assert len([row for row in vision.pipeline.rows.values() if row["doorbell"]]) == 2
        assert not vision._looking and not vision._rang


async def test_teach_from_detection(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_fcm: MagicMock,
    mock_account: MagicMock,
    mock_blink: MagicMock,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """enroll_face with a detection sends the stranger's face, cut out; a bad id never reaches a path."""
    aioclient_mock.get(f"{VISION}/health", json={"ok": True})
    aioclient_mock.post(f"{VISION}/analyze", json=STRANGER)
    aioclient_mock.post(f"{VISION}/people/Alex", json={"name": "Alex", "photos": 1}, headers=JSON)
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, options={CONF_VISION_URL: VISION})
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    picture = io.BytesIO()
    Image.new("RGB", (640, 360), "gray").save(picture, "JPEG")
    pipeline = config_entry.runtime_data.vision.pipeline
    source = config_entry.runtime_data.vision.source(mock_blink.cameras["Backyard"])
    start = dt_util.utcnow() - timedelta(seconds=90)
    first = await pipeline.async_analyze(source, "e" * 24, [picture.getvalue()], start)
    assert (first["lingering"], first["lingering_since"]) == (0, start.isoformat())
    row = await pipeline.async_analyze(source, "a" * 24, [picture.getvalue()], dt_util.utcnow())
    assert row["faces_to_teach"] == 1
    assert (row["lingering"], row["lingering_since"]) == (90, start.isoformat())  # the same stay
    answer = await hass.services.async_call(
        "blink_instant_events",
        "enroll_face",
        {"name": "Alex", "detection": "a" * 24},
        blocking=True,
        return_response=True,
    )
    assert answer == {"name": "Alex", "photos": 1}
    sent = Image.open(io.BytesIO(aioclient_mock.mock_calls[-1][2]))
    assert sent.size == (180, 180)  # the 60 px face with 60 px around it

    with pytest.raises(Exception, match="no face 2"):
        await hass.services.async_call(
            "blink_instant_events", "enroll_face", {"name": "Alex", "detection": "a" * 24, "face": 2}, blocking=True
        )
    with pytest.raises(Exception, match="detection"):
        await hass.services.async_call(
            "blink_instant_events", "enroll_face", {"name": "Alex", "detection": "../../secrets"}, blocking=True
        )

    # The visitors calendar shows it.
    calendar = hass.states.get("calendar.backyard_visitors")
    assert calendar.attributes["message"] == "An unknown person"
    events = await hass.services.async_call(
        "calendar",
        "get_events",
        {
            "entity_id": "calendar.backyard_visitors",
            "start_date_time": dt_util.now() - timedelta(minutes=5),
            "duration": {"hours": 1},
        },
        blocking=True,
        return_response=True,
    )
    summaries = [event["summary"] for event in events["calendar.backyard_visitors"]["events"]]
    assert summaries == ["An unknown person"] * 2  # the stay's first look too


def test_zone() -> None:
    """People count by where they stand, faces by their middle; anything outside the polygon is dropped."""
    lower = [(0.0, 0.4), (1.0, 0.4), (1.0, 1.0), (0.0, 1.0)]
    assert inside(0.5, 0.7, lower) and not inside(0.5, 0.2, lower)
    triangle = [(0.0, 0.0), (1.0, 0.0), (0.0, 1.0)]
    assert inside(0.2, 0.2, triangle) and not inside(0.8, 0.8, triangle)
    frames = [
        {
            "width": 1000,
            "height": 1000,
            "faces": [{"box": [100, 100, 50, 50]}, {"box": [500, 700, 50, 50]}],
            "objects": [
                {"label": "person", "group": "person", "box": [100, 100, 100, 400]},  # feet at y=0.5: in
                {"label": "car", "group": "vehicle", "box": [600, 0, 300, 200]},  # the street: out
            ],
        },
        {"faces": [{"box": [1, 1, 5, 5]}], "objects": []},  # no frame size (old add-on): left alone
    ]
    assert anything_in_zone(frames[:1], lower) and anything_in_zone(frames[1:], lower)
    assert not anything_in_zone(frames[:1], [(0.9, 0.0), (1.0, 0.0), (1.0, 0.05)])
    keep_in_zone(frames, lower)
    assert [face["box"] for face in frames[0]["faces"]] == [[500, 700, 50, 50]]
    assert [obj["label"] for obj in frames[0]["objects"]] == ["person"]
    assert len(frames[1]["faces"]) == 1


async def test_zone_and_wrong_person(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_fcm: MagicMock,
    mock_account: MagicMock,
    mock_blink: MagicMock,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """set_zone keeps the street out of a camera's detections; not_this_person sends the face it matched."""
    aioclient_mock.get(f"{VISION}/health", json={"ok": True})
    aioclient_mock.post(
        f"{VISION}/analyze",
        json={
            "width": 640,
            "height": 360,
            "faces": [{"name": "Rohan", "match": "known", "similarity": 0.7, "box": [300, 200, 60, 60]}],
            "objects": [
                {"label": "person", "group": "person", "box": [280, 150, 100, 200]},
                {"label": "car", "group": "vehicle", "box": [0, 0, 200, 80]},
            ],
        },
    )
    aioclient_mock.post(f"{VISION}/people/Rohan/not", json={"name": "Rohan", "not_them": 1}, headers=JSON)
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, options={CONF_VISION_URL: VISION})
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    vision = config_entry.runtime_data.vision
    picture = io.BytesIO()
    Image.new("RGB", (640, 360), "gray").save(picture, "JPEG")
    source = vision.source(mock_blink.cameras["Backyard"])

    lower = [[0, 40], [100, 40], [100, 100], [0, 100]]
    await hass.services.async_call(
        "blink_instant_events", "set_zone", {"camera": "binary_sensor.backyard_person", "zone": lower}, blocking=True
    )
    assert vision.pipeline.zones == {f"{config_entry.entry_id}/backyard": [(0, 0.4), (1, 0.4), (1, 1), (0, 1)]}
    row = await vision.pipeline.async_analyze(source, "b" * 24, [picture.getvalue()], dt_util.utcnow())
    assert row["summary"] == "Rohan"  # the car in the street is gone
    assert row["in_zone"] is True
    analyze = next(call for call in reversed(aioclient_mock.mock_calls) if call[1].path == "/analyze")
    assert analyze[1].query["zone"] == "0.0000,0.4000,1.0000,0.4000,1.0000,1.0000,0.0000,1.0000"  # CLIP: inside only

    answer = await hass.services.async_call(
        "blink_instant_events",
        "not_this_person",
        {"detection": "b" * 24, "name": "Rohan"},
        blocking=True,
        return_response=True,
    )
    assert answer == {"name": "Rohan", "not_them": 1}
    assert Image.open(io.BytesIO(aioclient_mock.mock_calls[-1][2])).size == (180, 180)
    with pytest.raises(Exception, match="matched nobody called Priya"):
        await hass.services.async_call(
            "blink_instant_events", "not_this_person", {"detection": "b" * 24, "name": "Priya"}, blocking=True
        )

    with pytest.raises(Exception, match="at least 3 points"):
        await hass.services.async_call(
            "blink_instant_events", "set_zone", {"camera": "camera.backyard", "zone": [[0, 0], [1, 1]]}, blocking=True
        )
    with pytest.raises(Exception, match="not a camera"):
        await hass.services.async_call("blink_instant_events", "set_zone", {"camera": "sensor.nothing"}, blocking=True)
    # Alerts only: nothing is dropped; in_zone says whether anything stood in the zone.
    camera = f"{config_entry.entry_id}/backyard"
    for zone, expected in ((lower, True), ([[90, 0], [100, 0], [100, 5]], False)):
        await hass.services.async_call(
            "blink_instant_events",
            "set_zone",
            {"camera": "camera.backyard", "zone": zone, "alert_only": True},
            blocking=True,
        )
        row = await vision.pipeline.async_analyze(
            source, "c" * 24, [picture.getvalue()], dt_util.utcnow(), drop_parked_vehicles=False
        )
        assert (row["summary"], row["in_zone"]) == ("Rohan and a vehicle", expected)
    assert vision.pipeline._zones_data()[camera] == {
        "points": [[0.9, 0.0], [1.0, 0.0], [1.0, 0.05]],
        "alert_only": True,
    }
    await hass.services.async_call(
        "blink_instant_events", "set_zone", {"camera": "camera.backyard", "zone": lower}, blocking=True
    )
    assert camera not in vision.pipeline.alert_only

    await hass.services.async_call("blink_instant_events", "set_zone", {"camera": "camera.backyard"}, blocking=True)
    assert vision.pipeline.zones == {}
    row = await vision.pipeline.async_analyze(source, "d" * 24, [picture.getvalue()], dt_util.utcnow())
    assert row["in_zone"] is None
