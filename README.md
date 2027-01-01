<img src="custom_components/blink_instant_events/brand/icon@2x.png" alt="" width="112" align="right">

# Local Camera Vision

Camera alerts for Home Assistant that know who's at the door. When someone walks up, you get a
notification with the picture saying whether it's someone you know, someone it doesn't recognize,
a car, the cat or a package. The looking happens on your own hardware, not in someone else's cloud.

It works with two kinds of cameras:

- **RTSP and ONVIF cameras**, or any camera already in Home Assistant. No account, no subscription,
  and nothing leaves your network.
- **Blink cameras.** Instant motion and doorbell alerts, arm/disarm, snapshots, clips and live view.
  These still go through Blink's cloud, the same as the Blink app.

This used to be *Blink Instant Events*. If you had that installed, just update; your setup carries over.

If it's useful to you, you can [buy me a coffee](https://buymeacoffee.com/rohanjariwala03) ☕

**Companion app:** [Kestrel](https://rohanjariwala.web.app/kestrel/) is a native Home Assistant app by the same
developer. It shows these cameras' snapshots and clips, Blink live view with two-way talk, and your lights and scenes.
Free on the [App Store](https://apps.apple.com/app/id6847658480) for iPhone, iPad and Apple Watch, with Mac, Windows
and Android versions on [its website](https://rohanjariwala.web.app/kestrel/).

> Unofficial. Not affiliated with Blink, Amazon, Google or Home Assistant.

## Install

You need Home Assistant 2026.10 or newer.

1. Open it in the Marketplace (HACS), download **Local Camera Vision** and restart Home Assistant.

   [![Open your Home Assistant instance and open this repository in the Marketplace.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=rohanjariwala03&repository=ha-local-camera-vision&category=integration)

   Or search for **Local Camera Vision** in HACS: it's in the default list, so you don't need to
   add a custom repository.
2. For face and person detection, add the app repository, then install and start **Camera Vision**.
   Home Assistant finds it on its own and offers it under Settings → Devices & services → **Discovered**.

   [![Open your Home Assistant instance and add this app repository.](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Frohanjariwala03%2Fha-local-camera-vision)
3. Add the integration and pick a camera:

   [![Open your Home Assistant instance and start setting up Local Camera Vision.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=blink_instant_events)

   - **RTSP camera** if you have its stream address, like `rtsp://192.168.1.20:554/stream2`. Use the
     sub-stream if the camera has one: it's plenty for detection and much lighter on a Raspberry Pi.
   - **A camera already in Home Assistant** for ONVIF cameras (add them with Home Assistant's ONVIF
     integration first), Reolink, UniFi Protect or Generic Camera. You pick the camera and its motion
     sensor (the camera's own `binary_sensor`); you can change it later under the camera's **Configure**.
   - **Blink account** with your Blink email, password and the PIN Blink sends. For instant alerts,
     open **Configure → Sign in for instant events** afterwards.

Running Home Assistant in Docker without add-ons? [Run Camera Vision as a container](docs/reference.md#docker).

## Teach it a face

Stand in view of a camera and run this from Developer tools → Actions (for Blink, press the camera's
**Refresh snapshot** first), or point `file` at a photo in `/media`:

```yaml
action: blink_instant_events.enroll_face
data:
  name: Alex
  camera: camera.front_door
```

Or answer an alert ([Pro](#free-and-pro)): with the blueprints below, a stranger's notification has a
**This is…** button; type a name and it learns that face. Got someone wrong? **Not Alex** on the alert tells it that face wasn't Alex. A few photos from different angles and light help. It never
learns a face on its own; strangers stay strangers.

## Get a notification

```yaml
triggers:
  - trigger: state
    entity_id: binary_sensor.front_door_unknown_person
    to: "on"
actions:
  - action: notify.mobile_app_phone
    data:
      title: Someone's at the door
      message: "{{ state_attr('sensor.front_door_last_detection', 'summary') }}"
      data:
        image: "{{ state_attr('image.front_door_last_detection', 'entity_picture') }}"
```

Or import a ready-made one:

- **Who's at the door** (Pro): after a doorbell press, "Alex is at the door" on your phone and speakers. [![Import this blueprint.](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fgithub.com%2Frohanjariwala03%2Fha-local-camera-vision%2Fblob%2Fmain%2Fblueprints%2Fautomation%2Flocal_camera_vision%2Fwho_is_at_the_door.yaml)
- **Person alert with picture**: quiet when only family, and teach a stranger's face from the alert. [![Import this blueprint.](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fgithub.com%2Frohanjariwala03%2Fha-local-camera-vision%2Fblob%2Fmain%2Fblueprints%2Fautomation%2Flocal_camera_vision%2Fperson_alert.yaml)
- **Package alert with picture** (Pro): a package delivered or left at the door. [![Import this blueprint.](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fgithub.com%2Frohanjariwala03%2Fha-local-camera-vision%2Fblob%2Fmain%2Fblueprints%2Fautomation%2Flocal_camera_vision%2Fpackage_alert.yaml)
- **Daily digest** (Pro): one evening notification, "2 packages (10:14 am, 2:30 pm). Alex (last 5:42 pm). 3 unknown visitors, 1 seen before." [![Import this blueprint.](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fgithub.com%2Frohanjariwala03%2Fha-local-camera-vision%2Fblob%2Fmain%2Fblueprints%2Fautomation%2Flocal_camera_vision%2Fdaily_digest.yaml)
- **Package still there** (Pro): a reminder when a package has waited at the door for a while. [![Import this blueprint.](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fgithub.com%2Frohanjariwala03%2Fha-local-camera-vision%2Fblob%2Fmain%2Fblueprints%2Fautomation%2Flocal_camera_vision%2Fpackage_reminder.yaml)
- **Custom alert with picture** (Pro): your own alerts in plain words, "garbage bins at the curb", "the garage door is open". [![Import this blueprint.](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fgithub.com%2Frohanjariwala03%2Fha-local-camera-vision%2Fblob%2Fmain%2Fblueprints%2Fautomation%2Flocal_camera_vision%2Fcustom_alert.yaml)
- **Someone lingering** (Pro): someone has stayed in view for a few minutes. [![Import this blueprint.](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fgithub.com%2Frohanjariwala03%2Fha-local-camera-vision%2Fblob%2Fmain%2Fblueprints%2Fautomation%2Flocal_camera_vision%2Flingering.yaml)
- **Blink doorbell on the TV**. [![Import this blueprint.](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fgithub.com%2Frohanjariwala03%2Fha-local-camera-vision%2Fblob%2Fmain%2Fblueprints%2Fautomation%2Flocal_camera_vision%2Fdoorbell_on_tv.yaml)

See them on a dashboard with the **Camera Vision** card (no install: add a card, pick Camera Vision), and
with Pro ask Assist "who came to the door today?" or "when did Alex get home?"
([card](docs/reference.md#dashboard-card), [voice](docs/reference.md#asking-assist)).

Street traffic setting it off? Give the camera a [detection zone](docs/reference.md#detection-zones). Each
camera also gets a **Visitors** calendar (who came when; Pro) and `person`, `known_person`, `uncertain_identity`, `vehicle`, `pet` and (Pro) `package`, `package_waiting` and `known_vehicle` sensors, plus one per custom alert. Home
Assistant may add the area to the name (`camera.cameras_outdoor`), so check your entity ids first. The
[reference](docs/reference.md) lists every entity, action and option.

## Free and Pro

Everything for your cameras is free, Blink included. Pro is $10 once, on [Gumroad](https://rohanjariwala.gumroad.com/l/local-camera-vision-pro), and adds the
extras on top of smart detection.

<table>
<tr>
<td><img src="docs/media/custom-alert.gif" alt="Adding a custom alert, Car in driveway, in Home Assistant's Actions tab, then its notification with the night snapshot of the driveway and a Not this button." width="320"></td>
<td><img src="docs/media/package-alert.gif" alt="A delivery person with a box at the door: Camera Vision marks a person, an unknown face and a package, and the phone gets a package notification with the picture." width="320"></td>
</tr>
<tr>
<td>Custom alerts in plain words. The form is a real screen recording; the notifications are mock-ups around a real snapshot from my camera.</td>
<td>Package alerts. A stock photo (RDNE Stock project, Pexels) and a mock-up notification.</td>
</tr>
</table>

| Free | Pro |
| --- | --- |
| RTSP, ONVIF and Home Assistant cameras; Blink (instant events, live view, arming, clips, archive, `show_on_tv`) | |
| Person, vehicle and pet detection, the sensors, the last detection's picture, the Person alert blueprint | |
| Detection zones, RTSP recording, `process_snapshot`, the HTTP API, **Not Alex** corrections | |
| Up to 2 known people (as many photos of them as you like) | As many people as you like |
| | Teach a face from an alert (**This is…**, `enroll_face` with `detection`) |
| | "Alex is at the door" and the Who's at the door blueprint |
| | The **Visitors** calendar |
| | Recurring visitors: "An unknown person (seen 4 times in 30 days)" |
| | Package detection: "A person and a package", a `package` sensor and the Package alert blueprint |
| | "Package still there" reminders and a `package_waiting` sensor |
| | The daily digest: packages, people, unknown visitors and vehicles in one notification |
| | Search detections in plain words: "a delivery person with a box", "a red car" |
| | Known vehicles by number plate: "Alex's car", and a `known_vehicle` sensor |
| | Custom alerts in plain words: "garbage bins at the curb", a sensor per camera, and a **Not this** button |
| The **Camera Vision** dashboard card | Search and **This is…** in the card |
| | Ask Assist: "Who came to the door today?", "When did Alex get home?", "Did a package come?" |
| | "Someone lingering": someone in view for a few minutes, and the blueprint |

Already set up before Pro existed? You keep all of it, no key needed. One key covers every camera in
your Home Assistant: paste it in any camera's **Configure** form, under **Pro license key**. It's checked
with Gumroad once, then about once a month; if Gumroad can't be reached, Pro stays on. It's on the
honor system: the code is MIT, and nothing stops you from building it yourself.

## What runs where

| | Local cameras | Blink cameras |
| --- | --- | --- |
| Motion, snapshots, live view | your network | Blink's cloud |
| Recordings | your Home Assistant media folder | Blink's clips, fetched from Blink |
| Face, person, vehicle, pet and package detection | your network | your network, on frames from Blink |
| Face database | the add-on, in your backups | same |
| Recurring visitors (Pro) | strangers' face fingerprints, no pictures, in Home Assistant's storage for 30 days | same |

## Limitations

Worth knowing before you rely on it:

- **Recognition is a good guess, not proof.** Don't use it to unlock doors or disarm alarms. Faces
  smaller than about 32 pixels (a camera mounted high, someone far away) only come out as "a person".
- **Blink can't go local.** Blink cameras have no local stream; I checked a Sync Module 2 on my own
  network and it offers nothing to connect to ([details](docs/blink-local-feasibility.md)). If Blink's
  cloud is down, Blink cameras stop updating; local cameras keep going.
- **Blink support is unofficial.** It copies what the Blink app does and can break whenever Blink
  changes something. Automated access may also be against Blink's terms.
- **Blink without a subscription is slower.** With no clips to read, it opens live view after motion,
  which starts about 5 seconds late. Someone walking past quickly can be gone by then. Every look also
  wakes the camera and costs battery.
- **Package detection looks at the whole frame** (or the camera's zone). A small parcel far from a
  wide-angle camera can be missed, and something box-shaped that is always there (a utility box, a bin)
  can look like a package: give that camera a zone that leaves it out. It works best on a doorbell. It
  reports a package arriving, not being picked up ([details](docs/reference.md#packages)).
- **No accelerators.** Coral and Hailo aren't supported yet. Everything runs on the CPU.
- **ONVIF is only as good as the camera.** Motion comes from Home Assistant's ONVIF integration, and not
  every camera sends ONVIF motion events. If yours doesn't, add it as an RTSP camera instead.
- **Recordings are RTSP only and have no audio.** Many cameras send audio MP4 can't hold.
- **Cameras limit connections.** This uses one stream per camera, plus one while someone watches live
  view. Some cameras only allow two or three.

## Releases

Every version is on the [Releases page](https://github.com/rohanjariwala03/ha-local-camera-vision/releases)
with what changed, and HACS shows the same notes when there's an update. Older history is in the
[changelog](CHANGELOG.md).

## More

- [Reference](docs/reference.md): entities, actions, recording, Raspberry Pi tips, Docker, security, troubleshooting
- [Smart Home](https://github.com/rohanjariwala03/smart-home): an example iPhone app (Expo / React Native) built on this
  integration's [HTTP API](docs/app-api.md), with live view, push-to-talk, clips, snapshots and arming
- [Upgrading to 0.7](docs/upgrade-0.7.md) · [HTTP API for apps](docs/app-api.md) · [Moving from Blink Live View Proxy](docs/migration.md) · [Protocol notes](docs/protocol.md)

MIT licensed. See [NOTICE](NOTICE).
