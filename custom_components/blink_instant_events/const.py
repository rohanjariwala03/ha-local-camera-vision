"""Constants for Local Camera Vision."""

from __future__ import annotations

from datetime import UTC, datetime

from aiohttp import ClientError

DOMAIN = "blink_instant_events"

# Pro (see pro.py).
# PLACEHOLDER: set to the release time. Until then every install counts as set up before Pro, and keeps everything.
PRO_LAUNCH = datetime(2026, 12, 19, tzinfo=UTC)  # entries created before this keep Pro; release 0.10.0 before it
GUMROAD_PRODUCT_ID = "EV-Rw_34N-2tTw6H_duDVQ=="
PRO_URL = "https://rohanjariwala.gumroad.com/l/local-camera-vision-pro"
CONF_PRO_KEY = "pro_key"
CONF_PRO = "pro"  # what Gumroad said about the key: {"valid": bool, "checked": unix time}

CONF_PROVIDER = "provider"
PROVIDER_BLINK = "blink"  # Blink cameras through Blink's cloud
PROVIDER_RTSP = "rtsp"  # an RTSP stream on the local network
PROVIDER_CAMERA = "camera"  # a camera another Home Assistant integration provides (ONVIF, Generic, ...)
PROVIDER_VISION = "vision"  # where Camera Vision runs, for those not found by themselves

# Local cameras
CONF_CAMERA = "camera"
CONF_MOTION = "motion"
CONF_FPS = "fps"
CONF_WIDTH = "width"
CONF_KEYFRAMES_ONLY = "keyframes_only"
CONF_HWACCEL = "hwaccel"  # let ffmpeg decode on the GPU when there is one
CONF_SENSITIVITY = "sensitivity"  # % of the picture that must change to count as motion
CONF_FRAMES = "frames"
CONF_COOLDOWN = "cooldown"
CONF_RECORD = "record"
CONF_PRE = "pre"
CONF_POST = "post"
CONF_KEEP_DAYS = "keep_days"
CONF_MAX_GB = "max_gb"

CONF_AUTH = "auth"
CONF_FCM = "fcm"
CONF_PUSH_AUTH = "push_auth"  # the Android-client session Blink pushes to
CONF_SNAPSHOT_AFTER_MOTION = "snapshot_after_motion"
CONF_VISION_URL = "vision_url"
CONF_VISION_TOKEN = "vision_token"
CONF_LIVE_LOOK = "live_look"  # no clips (no Blink subscription): read a few seconds of live view after a push
CONF_LIVE_LOOK_LIMIT = "live_look_limit"  # live looks per camera per day; each wakes a battery camera
DEFAULT_LIVE_LOOK_LIMIT = 30
CONF_ARCHIVE = "archive"  # copy new Blink clips to the media folder
CONF_ARCHIVE_DAYS = "archive_days"
DEFAULT_ARCHIVE_DAYS = 30
CONF_LIVE_MAX_MINUTES = "live_max_minutes"  # longest live view; a forgotten player keeps a battery camera awake
DEFAULT_LIVE_MAX_MINUTES = 10

# What blinkpy and Blink's odd answers raise; reported as 502 (or a failed update) rather than escaping as 500.
BLINK_ERRORS = (ClientError, RuntimeError, TimeoutError, KeyError, ValueError, TypeError, OSError)


EVENT_MOTION = "motion"
EVENT_DOORBELL = "doorbell_press"
EVENT_DETECTION = "detection"  # Camera Vision looked at the clip
EVENT_RECORDING = "recording"  # a local camera's event clip was saved
MOTION_TYPES = {"cloud_motion", "cam2sm_motion", "pir", "cv_motion"}
DOORBELL_TYPES = {"button_press"}

SIGNAL_EVENT = f"{DOMAIN}_event_{{}}_{{}}"
SIGNAL_CONNECTION = f"{DOMAIN}_connection_{{}}"
SIGNAL_DETECTION = f"{DOMAIN}_detection_{{}}"
SIGNAL_ALERTS = f"{DOMAIN}_alerts"  # a custom alert was added, changed or removed
SIGNAL_MOTION = f"{DOMAIN}_motion_{{}}"  # a local camera's motion state changed
SIGNAL_STREAM = f"{DOMAIN}_stream_{{}}"  # an RTSP camera's stream came or went

POLL_SECONDS = 300
# Short: HA timers stop while a VM host sleeps, and after a wake the network often takes minutes to return.
MAX_POLL_SECONDS = 900
PUSH_REFRESH_DELAY = 30  # let Blink finish the clip and thumbnail first
MOTION_RESET_SECONDS = 30
AUTO_SNAPSHOT_MIN_SECONDS = 300  # at most one automatic snapshot per camera per 5 minutes
