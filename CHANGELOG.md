# Changelog

## Camera Vision 0.7.0

- **Faster detection on small machines.** The new add-on option `detect_size` (320 to 640, 640 by default) is the
  side people, vehicles and animals are looked for at. On an M-series Mac, finding objects takes 106 ms at 640,
  54 ms at 416 and 36 ms at 320. Near people are still found at 320; small, far-away things are missed sooner. The
  benchmark now prints each size's time and count on your own picture. The integration needs no update.

## 0.15.0

- **Camera Vision card.** A dashboard card with the newest detections and their pictures, served by the
  integration, so there is nothing to install: add a card and pick **Camera Vision** (`custom:camera-vision-card`,
  with optional `camera`, `limit` and `title`). With Pro it has a search box and, for administrators, **This is…**
  under a stranger's face. Its data comes from the new `blink_instant_events/detections` websocket command.
- **Ask Assist** (Pro). "Who came to the door today?", "Did a package come?", "When did Alex get home?" and
  "Did the cameras see a red car?" answer from the stored detections, as sentences for Home Assistant's own
  conversation agent (English).
- **Someone lingering** (Pro). Each detection carries `lingering` (seconds someone has been in view) and
  `lingering_since`: an unbroken run of the camera's detections that all show a person, none more than 2 minutes
  apart, and inside an alert-only zone if the camera has one. The new **Someone lingering** blueprint notifies once
  per stay after the minutes you pick.

## 0.14.1

- **Zones for alerts only** (issue #66). `set_zone` takes `alert_only: true`: detection, faces and recording
  keep the whole picture, and the zone only decides each detection's new `in_zone` attribute (a person,
  vehicle, animal or face inside it). The **Person alert** blueprint notifies only when it's true, so a camera
  that sees the street can still recognize passers-by but only alert when someone comes up your drive.
  Every detection on a camera with a zone now carries `in_zone`; without a zone it's empty.

## 0.14.0

- **Custom alerts in plain words** (Pro). Describe what to look out for, such as "garbage bins at the curb",
  "the garage door is open" or "a ladder against the house", with the new `add_alert` action; every camera it
  watches gets a sensor that is on while the newest detections match, and matching detections list it in
  `alerts`. The new **Custom alert with picture** blueprint sends it to your phone with a **Not this** button,
  which raises that alert's bar just past the wrong picture (`not_this_alert`). It reuses the CLIP vector each
  detection already has for search, so nothing new runs per picture. A match is judged against the alert's
  own "instead" sentences and a few plain scene descriptions, which separates matches (0.7-1.0 on real
  pictures) from most misses (under 0.15) far better than a bare similarity score. Needs Camera Vision 0.6. See
  [Custom alerts](docs/reference.md#custom-alerts).

Fixed:

- **Instant events could stop for good after a network outage.** When the push connection dropped and the
  reconnect then failed (no DNS or internet yet), it logged "retry in 120s" and never tried again: the
  half-made client was taken for a live one. Push connection stayed off and Blink motion reached neither
  Home Assistant nor the phone until a restart. It now keeps retrying, up to every 10 minutes.

## 0.13.0

Four new Pro features. Search and known vehicles need Camera Vision 0.6.0 (0.6.1 for zones, below), which adds CLIP's text half (4-bit,
72 MB) and a number plate detector and reader (13 MB together).

- **Daily digest.** The new `digest` action sums up what the cameras saw in the last hours in one message:
  "2 packages (10:14 am, 2:30 pm). Alex (last 5:42 pm). 3 unknown visitors, 1 seen before. 4 vehicles." A
  package that stays on the porch counts once, when it shows up. The new **Daily digest** blueprint sends it
  to your phone at a time you pick, and skips quiet days.
- **Package still there.** A new `binary_sensor.<camera>_package_waiting` turns on when a package shows up and
  stays on until a later detection on that camera shows none; its `since` says when it arrived. The new
  **Package still there** blueprint reminds you after it has waited a while (2 h by default). For RTSP and
  other Home Assistant cameras it can take a fresh look first and stay quiet if the package is gone.
- **Search detections in plain words.** The new `search` action finds detections from the last 7 days by
  description, such as "a delivery person with a box" or "a red car", best first, with a link to each
  picture (about 11 ms a search on an M-series Mac). Each detection keeps one CLIP vector (about 1.4 KB, no
  picture); detections from before the update can't be searched. See [Search](docs/reference.md#search).
- **Known vehicles by number plate.** Name your vehicles with the new `name_vehicle` action (plate and name,
  e.g. "Alex's car"); detections then say "Alex's car" instead of "a vehicle", the new
  `binary_sensor.<camera>_known_vehicle` turns on, and the digest says when it was last seen. Plates are
  only read once a vehicle is named, and only matches are kept; `forget_vehicle` removes one. About 45 ms a
  frame with a vehicle. See [Known vehicles](docs/reference.md#known-vehicles).

Also:

- **Package detection and search respect the camera's zone** (Camera Vision 0.6.1). CLIP looked at the
  whole frame, so a utility box always in the yard was "a package" on every detection, and would have kept
  **Package waiting** on. With a zone that leaves it out, CLIP only sees the inside of the zone.
- The digest's `detections` no longer counts "Nothing found", so the Daily digest blueprint really skips
  quiet days.

## 0.12.1

- A **Camera in Home Assistant** now shows its motion sensor under **Configure**, and you can pick a
  different one there. Before, it was chosen once at setup and couldn't be seen or changed.
  ([#66](https://github.com/rohanjariwala03/ha-local-camera-vision/issues/66))

## 0.12.0

- **Package detection (Pro).** A detection that shows a package, whether it's being delivered or left at the
  door, gets the `package` label and "and a package" in its summary ("A person and a package"), and turns on
  the new `binary_sensor.<camera>_package`. The new **Package alert with picture** blueprint notifies your
  phone at most once per quiet period, so a parcel left on the porch doesn't alert on every motion. Needs
  Camera Vision 0.5.0, which adds CLIP (OpenAI's ViT-B/32, 8-bit): the add-on grows by about 115 MB, and
  each frame takes about 30 ms longer on an M-series Mac. Without Pro, CLIP never runs. See
  [Packages](docs/reference.md#packages).

## 0.11.2

- **Ready for blinkpy 0.26**, which Home Assistant's own Blink integration switches to in 2027.1. Cloud clips
  are listed through the Blink app's current clip list, one request per page. blinkpy 0.26 still has the
  old call, but it asks for every earlier page again on each call: 55 requests for 10 pages. With 0.26,
  Photo Capture stills no longer show up among clips. Works with blinkpy 0.25.9 as before; tests now run
  on 0.26.0.

## 0.11.1

- Fixed: `process_snapshot` on a camera Local Camera Vision watches (a Home Assistant camera, an RTSP
  camera or a Blink camera) returned the detection but didn't update that camera's sensors, event entity
  or Visitors calendar, and ignored its detection zone. It now counts like a motion. Other cameras still
  just get the answer. ([#66](https://github.com/rohanjariwala03/ha-local-camera-vision/issues/66))

## 0.11.0

- **Recurring visitors (Pro).** A stranger seen before is recognized as the same stranger: the alert says
  "An unknown person (seen 4 times in 30 days)", and each detection lists its `visitors` with their number,
  visits and first visit. Name one with **This is…** and they become a known person. Only face fingerprints
  are kept, no pictures, in Home Assistant's storage, and each visitor is forgotten 30 days after their last
  visit; the new `forget_visitors` action clears them all. Needs Camera Vision 0.4.0, which sends the
  fingerprint of each unknown face.

## 0.10.1

- **One visitor is no longer also "1 unknown face".** When someone was recognized in some frames but not in
  others (turned away, in shadow, moving), the alert said "Rohan and an unknown person". An unrecognized face
  close to where a recognized person was a frame or two before or after now counts as that person. Someone
  elsewhere in the picture, or beside them in the same frame, is still a stranger.
  ([#63](https://github.com/rohanjariwala03/ha-local-camera-vision/issues/63))

## 0.10.0

- **Pro, $10 once.** Everything for your cameras stays free, Blink included, along with person, vehicle and
  pet detection, zones, recording, corrections and up to 2 known people. Pro adds more people, teaching
  a face from an alert (**This is…**), "Alex is at the door" and the Visitors calendar. **Set up before
  0.10.0? You keep all of it, no key needed.** A key goes in any camera's **Configure** form; it is
  checked with Gumroad when entered and about once a month after, and Pro stays on if Gumroad can't be
  reached. Honor system: the code stays MIT. See [Free and Pro](README.md#free-and-pro).
- Without Pro, the Who's at the door blueprint says "Someone rang the doorbell", with the picture.
- Fixed: the RTSP and Home Assistant camera **Configure** forms didn't open on recent Home Assistant
  versions.
- Fixed: saving the Camera Vision **Configure** form said "Invalid authentication" unless the token was
  typed again; the form now starts with the saved token.

## 0.9.6

- **Diagnostics no longer include the Camera Vision token on Blink accounts.** A Blink account set up to
  use Camera Vision on another machine kept the token in its options, and the downloaded diagnostics
  showed it. Diagnostics for RTSP cameras also hide the camera's address everywhere now; it was still
  visible as the entry's unique ID.

## 0.9.5

- **Instant events on Blink accounts in Europe and the UK.** Blink gives these accounts a hardware ID
  where the push registration needs the numeric client ID, and answered 404
  ([#51](https://github.com/rohanjariwala03/ha-local-camera-vision/issues/51)). The integration now asks
  Blink's account info for the numeric ID. Accounts signed in on an earlier version fix themselves after
  the update; there's no need to sign in again. Thanks to @Oxazolidin for finding and testing the fix.

## 0.9.4

- **Instant events failing no longer takes the Blink cameras down.** If Blink turns away the push sign-in,
  as reported on accounts in Europe and the UK ([#51](https://github.com/rohanjariwala03/ha-local-camera-vision/issues/51)),
  the cameras now work from polling and a repair notice explains, instead of the whole account staying
  unavailable. Home Assistant keeps retrying pushes in the background. Instant events for those accounts
  aren't supported yet.
- A push session Blink no longer accepts asks for the sign-in once, instead of retrying every minute.

## 0.9.3

- The Blink password is now hidden while you type it, at sign-in and when signing in again.

## 0.9.2

- No change to the integration. Fixes a live view test that failed CI depending on fixture order, and
  release notes now end with a Buy Me a Coffee line. Released after a green validation run, as the
  HACS default list requires.

## 0.9.1

- **Blink stays signed in across sleep.** When Blink turns an access token away (a 401, often right after
  the computer running Home Assistant wakes up with its clock behind), the integration now renews the
  token and retries instead of asking you to sign in again. This covers polling
  and instant events. You're asked to sign in only when Blink refuses the renewal itself, and the log
  then says why (`Blink refused the refresh_token grant for the ios client: 400 invalid_grant ...`).
- **Back sooner after an outage.** Failed polls back off to at most 15 minutes (was 60) and the push
  reconnect to 10 (was 30). Home Assistant's timers don't run while a VM host sleeps, so a long backoff
  kept Blink unavailable for a long time after a wake.

## 0.9.0

- **Detection zones.** `set_zone` gives a camera a polygon where detections count; people, cars and
  animals outside it (the street, a neighbour's drive) are ignored. The zone is drawn on every detection
  picture so you can check it.
- **"That wasn't Alex."** `not_this_person` tells Camera Vision the face a detection matched to a name
  was someone else; that face stops matching them and their own photos are kept. Both blueprints now put
  a **Not Alex** button on an alert that names someone (Who's at the door also gets **This is…**).
- **Camera Vision 0.3.0** (add-on): `POST /people/<name>/not`. A face at least as close to one of those
  as to the person's photos is not them. Update the add-on for `not_this_person`.

## 0.8.0

- **Who's at the door.** A Blink doorbell press now always looks with a few seconds of live view, with or
  without a subscription, and the detection says who it is in a sentence a speaker can read
  (`at_the_door`: "Alex is at the door", "Someone you don't know is at the door"). Presses don't count
  against the daily live-look limit, and a doorbell already showing on a TV is read, not restarted.
- **Teach a face from an alert.** `enroll_face` takes a past detection (`detection`, plus `face` when
  there were several); the *Person alert* blueprint puts a **This is…** reply on a stranger's
  notification, so you type a name instead of standing in front of the camera. Faces are still never
  learned unless you ask.
- **Blueprints.** Who's at the door, Person alert with picture, and Blink doorbell on the TV, with
  import buttons in the README.
- **Visitors calendar.** `calendar.<camera>_visitors` lists every detection with a person in it, so Home
  Assistant's calendar shows who came when.
- Live view no longer triggers Home Assistant's "Detected blocking call to load_verify_locations" warning:
  the pinned certificate is loaded off the event loop.

## 0.7.7

- **Blink live view is a real camera stream.** `camera.<camera>_live_view` now has a stream source, so
  Home Assistant's player, HomeKit Bridge (including the doorbell on Apple TV), go2rtc and Frigate can
  play Blink live view. The stream wakes the camera while something reads it, like live view in the
  Blink app, and the camera sleeps again once nothing does. (#25)
- **More than one Blink account.** Add each account under Add integration → Local Camera Vision → Blink
  account. Every account gets its own push connection; the HTTP API, the Media panel and `show_on_tv`
  find the right account by camera, and a camera named like one in another account gets its own name
  in the API (e.g. `front_door_<serial>`). (#31)
- **Longest live view.** Configure → Settings → *Longest live view* (10 minutes by default, 0 for no
  limit) stops a live view that is still running, even if a dashboard or Apple TV is still showing it,
  so a forgotten stream can't keep a battery camera awake for Blink's full 90 minutes. It can start again
  a minute later. (#29)
- Measured on a Blink Outdoor 4: Blink doesn't end a live view after a few minutes (6 minutes ran on one
  session; Blink allows up to 90). (#26)

## 0.7.6

- **"Analyze a camera now" reports parked cars again.** The parked-vehicle filter from 0.7.4 also
  applied to `process_snapshot`, so asking a second time about a camera with a parked car said
  "Nothing found". Motion detections still leave parked vehicles out.

## 0.7.5

- **Archive Blink clips.** Configure → Settings → *Archive new clips* copies every new clip, from Blink's
  cloud or the Sync Module's USB drive, to Media › My media › blink_instant_events › blink › camera › date,
  and deletes archived clips after *Keep archived clips for* days (30). Checked once an hour, one clip at a
  time, never during a live view, and paused while the disk has under 2 GB free. (#28)
- **Hardware decoding for RTSP cameras.** Configure → *Hardware decoding* lets ffmpeg decode on an Intel,
  AMD or NVIDIA graphics chip when Home Assistant can reach one, and falls back to the CPU otherwise. A
  Raspberry Pi 5 has no H.264 decoder, so it gains nothing there. (#33)

## 0.7.4

- **Blink entities ride out a failed poll.** One throttled answer or a token renewal that timed out
  no longer makes every Blink entity unavailable: the last state stays for up to 20 minutes while polls
  retry. A signed-out session still goes unavailable at once and asks you to sign in. (#39)
- **Parked cars stop counting as vehicles.** A vehicle standing where one stood in the camera's
  previous detection is left out, so a car in the driveway no longer turns `vehicle` on with every
  motion. A car arriving, leaving or parked somewhere new still counts. (#34)
- **A blurred face no longer makes a known visitor "unknown".** Camera Vision 0.2.1 calls an unmatched
  face that is too blurred to read *unclear*, and unclear faces are left out of who was seen; a person
  nobody recognized still turns `unknown_person` on. New add-on option `min_detect_sharpness` (25). (#35)
- **Cameras with the same name in two Blink systems are both kept** (blinkpy merged them by name and
  dropped one), each with its own name in the HTTP API; names such as "🚪" get one too. Clips are
  matched to their camera by id where Blink gives one. (#37, #41)
- **Live looks have a daily limit per camera** (Configure → Settings, 30 by default, 0 for none), so a
  busy street can't drain a battery camera. (#29)
- A refused Blink sign-in says Blink refused it, and that Blink may be refusing outside sign-ins for a
  while, instead of only "Invalid authentication". (#42)

## 0.7.3

- First tagged release: HACS shows version numbers and release notes instead of commit ids.
- Shorter README with a **Limitations** section; entities, actions, recording, Raspberry Pi, Docker,
  security and troubleshooting moved to [docs/reference.md](docs/reference.md).

## 0.7.2

- **Fix: Blink live view (and the live look after motion) failed** with "Blink's live-view server failed
  certificate verification: self-signed certificate". Blink's live-view servers present Blink's own
  self-signed certificate (`*.immedia-semi.com`, valid until 2039), the same on every server, addressed by
  IP, so the public-CA check added in 0.6.1 could never pass. Live view now trusts exactly that certificate
  and nothing else: still verified, unlike blinkpy, which doesn't check at all. Tested against Blink's
  servers; a different self-signed certificate is refused.
- The discovered add-on card says **Camera Vision** instead of `blink_instant_events`.

## 0.7.1

- **Fix: Blink accounts failed to load in 0.7.0** with `TypeError: 'method' object is not subscriptable`.
  Moving the FCM constants dropped Blink's Firebase project from the push client's arguments, so the
  stored credentials and the save callback each landed one place off. The call now names every argument,
  and a test builds the real push client from exactly what setup passes.

## 0.7.0 — local cameras, one pipeline for every camera

**Renamed: Local Camera Vision** (was Blink Instant Events; the add-on is **Camera Vision**, was Blink Vision). Only the names you see change: the domain `blink_instant_events`, entity ids, actions, the HTTP API and the add-on slug stay, so nothing needs setting up again.

**Local cameras, no account or cloud.** Add an **RTSP camera** (address and optional login, checked by
reading one frame), or **a camera already in Home Assistant** with its motion sensor (how ONVIF cameras
come in, through Home Assistant's ONVIF integration). Nothing they do contacts Blink, Amazon or Google.

- RTSP: one managed ffmpeg per camera (reconnects with backoff, terminated on unload, frames dropped
  rather than queued while busy), motion measured on the stream, configurable fps, width, keyframes-only
  decoding, sensitivity, frames per detection and cooldown. Camera entity with live view through Home
  Assistant's stream; motion and stream-connection sensors; event entity (`motion`, `detection`,
  `recording`).
- Recording (RTSP, optional): event clips with time before and after, or continuous; copied, not
  re-encoded; kept for N days and at most N GB; pauses under 2 GB free.
- RTSP addresses are validated (rtsp/rtsps, real host) and ffmpeg may only open RTSP protocols; logins are
  stored apart from the address and scrubbed from ffmpeg's messages, logs and diagnostics.

**One smart-detection pipeline** (`ai/`) for Blink and local cameras:

- New per-camera sensors, Blink included: person, known person, unknown person, uncertain identity,
  vehicle, pet, last detection.
- A name counts as known only when confirmed (two frames, or one strong match); weaker matches are
  "possibly …" (`uncertain`) and never known; an unknown face makes the event `identity: unknown`.
- Detection events add `identity`, `uncertain`, `matches`, `confidence`, `provider`, `source`,
  `timestamp`, `detection_id`. Signed image links last 24 h (were 2 days).
- Actions: `enroll_face` and `delete_face` (admins only; from a camera or an allowed file) and
  `process_snapshot` (analyze any camera now, returns the detection). Device trigger **Recording saved**.
- Face pictures in the people API are admin-only.

**Camera Vision 0.2.0** (add-on): token on every call but `/health`, handed to Home Assistant through
Supervisor discovery (or `BLINK_VISION_TOKEN` for Docker); known / uncertain / unknown bands; enrolment
refuses no face, two faces, small, unclear or blurry faces and look-alikes of someone else (409, `force`),
skips duplicates, keeps at most 20 photos; thresholds are add-on options; `benchmark.py` times each stage.

**Blink:** live view verifies Blink's TLS certificate (0.6.1). The code moved to `providers/blink/`.
The integration now holds several entries (at most one Blink account). See
[docs/upgrade-0.7.md](docs/upgrade-0.7.md) and [docs/blink-local-feasibility.md](docs/blink-local-feasibility.md).

## 0.6.1

- **Live view checks Blink's server certificate.** blinkpy opens the live-view connection with
  certificate and hostname checks turned off, so anyone on the network path could have impersonated
  Blink's server, read the video and taken the live-view token. The connection now uses Home
  Assistant's default TLS context (system CAs, hostname or IP checked). A server that fails the check
  ends the live view with "Blink's live-view server failed certificate verification: <reason>";
  there is no insecure fallback.
- **Push no longer drops every minute or two.** firebase-messaging 0.4.5 decodes a push's crypto-key and
  salt without adding base64 padding; a push carrying them unpadded raised "Incorrect padding", the push
  client shut down, reconnected and was handed the same push again, so the Push connection sensor (and any
  alert on it) flipped off and on all day. They're now padded (and read up to any ";"), and a push that still
  can't be read is logged and skipped instead of stopping the client.
- Reloading or unloading no longer fails when the push client never started (Blink or DNS unreachable at
  setup): firebase_messaging's stop() raised on a client that had not started, which left the entry in
  "failed unload" until Home Assistant restarted.
- Blink Mini 2 (`hawk`): its light can be switched in the live-view controls, over the live view as
  in the Blink app. Outside a live view the controls say it works only there; no switch entity.
- Blink Vision 0.1.1: stops cleanly (it ignored SIGTERM as PID 1, so a stop ended in "error").
- **Smart detection without a Blink subscription**: option **Look with live view after motion**
  reads 8 seconds of live view after each push when there are no clips. A look that sees nobody
  says "Gone before the camera looked" rather than "Nothing found".
- Push events carry Blink's own `detection_type`, `detections`, `title` and `message` when Blink sends
  them.
- **Pushes now arrive.** Blink sends pushes only to clients of its Android app, and the push token
  had been registered on blinkpy's iOS-client session, so no push ever came. Pushes now use an
  Android-client session of their own, set up with **Configure → Sign in for instant events**. A
  repair asks for it until it's done; when it expires, the repair returns (it no longer asks you
  to sign in to the whole integration again).
- `cv_motion` pushes (Outdoor 4) count as motion.
- The push sign-in trades Blink's code together with the hardware id it was issued to, and logs
  Blink's reason when it refuses one.
- An icon: Home Assistant shows it for the integration (from `brand/`), and the add-on store for
  Blink Vision.
- Smart detection with the new **Blink Vision** add-on (in this repository): each new clip is
  read locally for faces (taught by name), people, vehicles and animals. Results fire as a
  `detection` event (with a signed link to the frame, boxes drawn), show in
  `image.<camera>_last_detection`, and label clips in the clips API. People API to teach and
  forget faces. A motion push starts looking for its clip right away.
- `blink_instant_events.show_on_tv`: a camera's live view on a Cast TV, e.g. when the doorbell
  rings; finds the Cast entity of a TV added through another integration.
- The push reconnect now waits out its backoff before re-pairing with Blink too (it retried every
  minute while Blink was unreachable).

- When ffmpeg stops early, the live view error now carries its exit code and its last lines.
- Tests: the fake Blink camera tolerates the client hanging up mid-send; the system ffmpeg is used
  when there is one.
- Repo: `CODEOWNERS`, `SECURITY.md` (private vulnerability reporting), Dependabot for GitHub
  Actions, a read-only workflow token, and push CI on `main` only.

## 0.5.0 — camera settings, offline cameras, clips in the Media panel

- Camera settings as entities, read from Blink's cloud every 30 minutes and right after a change
  (reading never wakes a camera), written through the same code as the live view's settings
  sheet: `select.<camera>_night_vision` (auto/on/off) on every camera, and on the models that
  have them `switch.<camera>_flood_light`, `number.<camera>_flood_light_brightness` and
  `number.<camera>_speaker_volume`. A change Blink calls busy raises an error; one made during a
  live view is held and written when it ends.
- `binary_sensor.<camera>_connection`: whether Blink can reach the camera. While Blink calls a
  camera offline, its other entities are unavailable instead of showing stale values.
- Clips in Home Assistant's Media panel (Media → Blink clips): a folder per camera and one for all
  of them, the last 7 days of cloud and Sync Module clips, newest first, with thumbnails, played
  in place through the clips API.
- Tests: the arming test no longer flakes (its listener ran on a worker thread).

## 0.4.1 — faster, steadier live view

- Live view no longer loses the start of the stream: video Blink sent before ffmpeg had connected
  was dropped, and with it the opening keyframe, so ffmpeg waited for the next one (~4 s) or failed
  with "Invalid data found when processing input". It is now held until ffmpeg connects.
- ffmpeg is told the input is MPEG-TS instead of guessing it.
- The HLS video is re-encoded (libx264, veryfast, zero latency) with a keyframe every second, so
  every 1 s segment starts with one (`EXT-X-INDEPENDENT-SEGMENTS`). Blink sends a keyframe only
  every ~4 s, and a player can only start at one: copying kept phones 5-10 s behind and slow to
  start. About 0.9 Mbit/s; the saved last live view stays Blink's original video. Without libx264
  the video is copied and cut by time as before.
- Debug logging times each live view start (Blink's answer, first video, first keyframe, first
  segment) and logs ffmpeg's own steps.
- Fixed the connection sensor reading "off" for the first minute after a restart.

## 0.4.0 — live view and two-way talk

Ported from Blink Live View Proxy into the integration: no add-on needed.

- Live view over HLS, under `/api/blink_instant_events/cameras/<slug>/`: `token` (bearer auth,
  10-minute camera token + session id), `hls/index.m3u8` (first fetch starts the camera),
  `hls/segment_NNNNN.ts`, `stop`. One Blink session per camera, shared by its viewers; cameras
  stream independently. Idle sessions end after 15 s without a request.
- Push-to-talk WebSocket `ptt` on the viewer's session (s16le mono PCM in, 16 kHz AAC to the
  camera). Starts ~5 s sooner than the proxy: ffmpeg no longer probes the microphone input.
- Camera controls `controls` (GET/POST): night vision, flood light, speaker volume, temperature in
  Home Assistant's unit; `rejected`/`busy`/`pending`/`deferred` for changes that did not land, with
  busy ones written after the live view ends.
- `last-liveview` (`{available, ended_at}`) and `last-liveview.mp4`: the last session of each
  camera, kept under `.cache/`.
- Live camera entity per camera (`camera.<name>_live_view`) with `proxy_slug`, `blink_camera_id`,
  `network_id`, `camera_type`, `product_type`, `ptt_supported`.
- Token renewal survives a cancelled request (an app hanging up can't lose the rotated token),
  and so does stopping a live view. Blink errors answer 502/503 (503 also starts reauth), not 500.
- One Blink account per Home Assistant (`single_config_entry`).
- Not ported: Blink's RTSP families (XT, White), the MPEG-TS route, the browser player and panel.

## 0.3.0 — snapshots and clips

- Snapshot camera per camera (`camera.<name>`): the latest Blink thumbnail, with `snapshot_of`
  (the API slug), `snapshot_id`, `snapshot_taken`, `last_record`.
- `button.<name>_refresh_snapshot`: asks the camera for a new picture (wakes it).
- Option **Take a snapshot after each motion** (off by default): one picture about 30 s after a
  motion push, at most once per camera every 5 minutes. Counts are in diagnostics.
- Clips API with Home Assistant bearer auth: `GET /api/blink_instant_events/clips` lists cloud and
  Sync Module (USB) clips; `/clips/<id>.mp4` and `/clips/<id>.jpg` fetch a clip once from Blink,
  cache it under `.cache/` (256 MB, oldest first, not in backups) and serve it with byte ranges.
- Depends on Home Assistant's `ffmpeg` integration (for clip thumbnails).

## 0.2.0 — device state and control

One Blink session now serves both push and polling: the integration loads your cameras through
blinkpy and polls every 5 minutes (backing off to an hour while Blink fails), plus once 30 s after
a push and right after every command.

- Alarm panel per Sync Module network (`alarm_control_panel.blink_<network>`), with a transient
  `arming`/`disarming` state until Blink confirms; attribute `status`.
- Motion detection switch per camera.
- Battery binary sensor (attributes `battery_state`, `battery_level`), battery voltage,
  temperature (°C) and Wi-Fi signal (dBm, or bars on models that report bars) sensors.
- Sync Module connectivity binary sensor.
- `sensor.blink_instant_events_last_blink_refresh`: last successful poll, with `state`
  (`ok`/`backoff`/`auth_failed`), `interval`, `failures`, `polls`, `last_error`.
- Motion binary sensor per camera, driven by push: on for 30 s per motion push; `last_record`.
- Token renewal is serialised and every rotated token is stored, so the session survives restarts.

## 0.1.0

- Instant motion and doorbell events over Blink's FCM push.
