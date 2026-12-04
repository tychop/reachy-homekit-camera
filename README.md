---
title: Reachy Sentry
emoji: 📷
colorFrom: yellow
colorTo: red
sdk: static
pinned: false
short_description: HomeKit sentry camera for Reachy Mini
tags:
  - reachy_mini
  - reachy_mini_python_app
---

# Reachy Sentry

A HomeKit Secure Video camera that runs on a Reachy Mini Wireless — live view, person notifications, and recordings with audio, entirely on the robot. No Home Assistant, and no Mac left on as a server.

## What it does

- Appears in Apple Home as a **standalone camera** (not a bridge), with **Sentry** and **Detection** switches on the same accessory
- **Live view** with microphone audio (Opus over SRTP)
- **Notifications** when a person is in view (YOLOX-nano on the robot), plus a motion trigger for HomeKit Secure Video
- **Person tracking** and a **±90° scan** while nobody is in view (body follows the head when the yaw is large)
- **Recordings with audio** in the Home timeline when a Home hub is present, iCloud+ is available, and Recording Options are set to Stream & Allow Recording
- A **schedule** and the Sentry switch decide when the robot is on duty; everything stays on the robot
- Optional **Away mode**: the robot can watch listed phones on the home Wi-Fi and turn Sentry and Detection on when nobody is home (or you can drive the same thing from a Home automation)

Detection off means the head does not turn toward motion or sound, and HomeKit motion is not raised. The room pattern continues while Sentry (or the schedule) is on.

## How it works

```mermaid
flowchart LR
  cam["Camera + microphone"] --> det["Person / motion detector"]
  cam --> live["Live encode<br/>640×480 @ 8 fps"]
  cam --> rec["On-demand fMP4<br/>selected size, e.g. 720p @ 15"]
  det --> hap["HAP-python accessory"]
  live --> hap
  rec --> hds["HomeKit Data Stream"]
  hap --> hub["Home hub"]
  hds --> hub
  hub --> app["Home app"]
```

The Reachy Mini daemon supplies camera frames and the shared ALSA microphone. This app detects people and motion, talks to Apple Home through [HAP-python](https://github.com/ikalchev/HAP-python) (classic HomeKit Secure Video, not WebRTC), and sends live RTP/SRTP to the viewer. When the hub opens a recording stream, ffmpeg writes fragmented MP4 (`frag_keyframe+empty_moov+default_base_moof`) and the app sends it over the HomeKit Data Stream: an initialization segment, then about 4 s fragments that start on a keyframe.

## Requirements

- A Reachy Mini Wireless with the daemon running, on the same network as the iPhone
- A Home hub (**HomePod** or **Apple TV**) that stays at home, plus **iCloud+**, for recordings and notifications. After pairing you can still use live view without a hub.
- `ffmpeg` with libx264 and SRTP (live view and recordings need both; snapshots, motion, and the switches work without them). On first start the app uses the system binary when it has both, and otherwise downloads a static build into `~/.local/share/reachy-sentry/bin`
- Python 3.10+ and HAP-python 5.1 or newer
- `opencv-python-headless` 4.x for Haar face detection. 5.x drops the Haar cascade, so the package is pinned to `>=4.8,<5`. Without OpenCV, enrollment uses a center crop
- `onnxruntime` for person detection, pinned to `1.27.0` (the same version Reachy Mini installs). Without it, sentry falls back to motion only
- `numpy>=2.2.5`, the same floor as Reachy Mini. The store installer can still move numpy to a newer 2.x release inside that range. An exact pin would not match every robot, and a ceiling would downgrade a robot that is already ahead

## Install

Install Reachy Sentry from the Reachy Mini store. The store installs this Hugging Face Space into the robot's apps environment. That is the supported install.

The store installs the Python dependencies. It does not install ffmpeg, and the daemon startup-app hook does not run after a power cycle (only on wake or an antenna tap). On first start the app sets those up itself, without sudo, and does not add a boot crontab:

- It keeps the system `ffmpeg` when that binary has libx264 and SRTP. Otherwise it downloads a static GPL build that has both into `~/.local/share/reachy-sentry/bin` and uses that copy
- It does not change the daemon startup app. Reachy Mini Control owns that choice, including clearing it. A wake or an antenna tap starts this app only when that setting already names it. The hook does not start the app after a power cycle
- **Run after reboot** on the control page is off until you turn it on. On adds one user crontab `@reboot` line that starts `reachy_sentry` when nothing else is running. Off removes that line. Starting the app does not add the line while the switch is off. The app does not install a systemd unit

The project name and the daemon app name are both `reachy_sentry`.

Installing again from the store does not remove `~/.config/reachy-sentry/config.yaml`, HomeKit pairing, enrolled faces, or anything else under `~/.local/share/reachy-sentry`.

The web UI is at `http://reachy-mini.local:8091`. The HomeKit setup code is on that page until the camera is paired. Logs: `journalctl -u reachy-mini-daemon -f`.

## Pairing

Reachy Sentry is a **standalone camera**. Home hubs do not set up Secure Video for a camera hidden behind a HomeKit bridge. Leave `homekit.bridge` at `false`.

1. Open the web UI and read the setup code, or open `/api/homekit/qr.png`.
2. In the Home app, add an accessory and use that code.
3. Set the camera's **Recording Options** to **Stream & Allow Recording**, and turn **Record Audio** on if you want sound on the timeline.

If you previously paired the old bridge accessory, remove it first (Home Hubs & Bridges → the old bridge → Remove Bridge) while that version is still running, then update, pair the new standalone camera, and recreate any automations that used the Sentry switch.

The standalone camera keeps its own HomeKit identity in `homekit-camera.state` and `pairing-camera.json`. `homekit.bridge: true` brings back the old bridge and its pairing files (no Secure Video recordings).

Typical automations (let the on-robot schedule handle hours, with no time condition in Home):

- Last person leaves → turn Sentry on
- Someone comes home → turn Sentry off

That Home automation can also turn Detection on and off the same way. Away mode on the control page can do this from the robot itself (listed Wi-Fi devices, plus `POST /api/presence`). If you use both, the latest change wins. Away mode only turns a switch off if it turned that switch on itself.

## Configuration

Copy [`config.example.yaml`](config.example.yaml) to `~/.config/reachy-sentry/config.yaml`. The web UI writes Sentry, Detection, schedule, sensitivity, and Away mode settings back to that file. Room patterns live in `patterns.yaml` beside it, so comments in that file survive a control-page save. Without a file, the defaults below apply.

The daemon is found at `reachy-mini.local`, then `reachy-mini.home`. On the robot, `127.0.0.1` is tried first. `robot.host`, `--host`, or `REACHY_SENTRY_HOST` skips the list (use a hostname, not a hard-coded address, unless you have to). Config path: `REACHY_SENTRY_CONFIG`. Data directory: `REACHY_SENTRY_DATA` (default `~/.local/share/reachy-sentry/`).

| Key | Default | Meaning |
| --- | --- | --- |
| `robot.host` | `reachy-mini.local` | Daemon hostname |
| `robot.fallbacks` | `[reachy-mini.home]` | Extra hostnames if mDNS fails |
| `robot.port` | `8000` | Daemon port |
| `robot.prefer_localhost` | `true` | Try `127.0.0.1` first |
| `homekit.name` | `Reachy Mini` | Accessory name in Home |
| `homekit.switch_name` | `Sentry` | Duty switch |
| `homekit.detection_name` | `Detection` | Tracking / notify switch |
| `homekit.port` | `51827` | HAP port |
| `homekit.bridge` | `false` | `true` restores the old bridge (no HKSV) |
| `homekit.pin` | unset | Optional fixed setup code; otherwise one is stored in `pairing-camera.json` |
| `homekit.advertise_ip` | unset | Optional address to advertise; leave unset to use the default interface |
| `camera.width` / `height` / `fps` | `640` / `480` / `8` | Live view encode |
| `camera.bitrate_kbps` | `700` | Live view bitrate |
| `camera.gop_frames` | `16` | Live view keyframe interval |
| `camera.prebuffer_s` / `fragment_s` | `4` / `4` | HKSV prebuffer and fragment length (ms are at least 4000) |
| `camera.sensitivity` | `0.55` | Motion threshold (also `POST /api/sensitivity`) |
| `camera.audio` | `true` | Microphone for live view and recordings |
| `camera.audio_device` | `reachymini_audio_src` | Shared ALSA `dsnoop` capture |
| `camera.dump_recordings` | `true` | Write the last HKSV session under `hksv-dump/` |
| `scan.enabled` | `true` | Sweep while nobody is in view (`false` uses `patrol.poses`) |
| `scan.yaw_min_deg` / `yaw_max_deg` | `-90` / `90` | Scan span (clamped to ±150°) |
| `scan.step_deg` | `30` | Yaw spacing |
| `scan.pitches_deg` | `[0, 8, -4]` | Pitch cycle |
| `scan.speed_deg_s` / `dwell_s` | `30` / `3` | Sweep speed and pause at each stop |
| `scan.body_follow` | `true` | Body yaw follows when the head is off-center |
| `scan.body_limit_deg` / `body_follow_deg` | `90` / `30` | Body yaw cap and follow threshold |
| `person.enabled` | `true` | YOLOX-nano person detector |
| `person.input_size` | `320` | Model input (multiple of 32, 160–416) |
| `person.threads` / `score` | `1` / `0.45` | ONNX threads and score threshold |
| `person.min_height` | `0.12` | Ignore boxes shorter than this fraction of the frame |
| `person.track_interval_s` / `scan_interval_s` | `0.5` / `1.0` | How often to run detection while tracking vs scanning |
| `track.enabled` | `true` | Turn the head toward a detected person |
| `track.lost_s` | `4` | How long a person may leave the frame before tracking ends |
| `track.deadzone` / `gain` | `0.12` / `0.7` | How far off-center before a move, and how strongly to follow |
| `track.move_s` / `visible_s` / `repeat_s` | `0.7` / `1.5` / `60` | Move duration, time in view before locking on, and re-track cooldown |
| `patrol.interval_s` | `20` | Used when `scan.enabled` is false |
| `schedule.windows` | `[]` | Optional duty windows; empty means only the Sentry switch. A window can name a pattern; a missing pattern counts as sweep |
| `presence.auto_sentry` | `false` | Turn Sentry and Detection on when away, off when someone is home (only switches Away mode itself turned on) |
| `presence.grace_s` | `300` | Seconds with no device reply before the robot decides nobody is home |
| `presence.devices` | `[]` | Local list of `{name, address}` (hostname, address, or MAC). Keep real values in `config.yaml` only |
| `sentry.timezone` | `Europe/Amsterdam` | Time zone for the schedule |
| `sentry.pattern_on` | `sweep` | Pattern while the Sentry switch is on |
| `sentry.pattern_off` | `pet` | Pattern while the switch is off and no window is open |
| `sentry.run_after_reboot` | `false` | Start again after a power cycle. The control page writes this |
| `sentry.motion_hold_s` | `8` | How long HomeKit motion stays TRUE after a detection |
| `sentry.alert_cooldown_s` | `25` | Minimum gap between detection events |
| `sentry.idle_sleep_s` | `0` | `0` stays awake; a positive number sleeps after that many idle seconds |
| `sentry.sound_triggers_motion` | `true` | A pattern with `on_sound` may turn toward a stable voice direction (does not raise HomeKit motion by itself) |
| `faces.threshold` / `max_samples` | `0.82` / `5` | Face match threshold and samples per person |
| `web.host` / `web.port` | `0.0.0.0` / `8091` | Local web UI (no login — do not port-forward it) |
| `alert.say` | `false` | Unused; detection never plays sound |

## Web UI and API

The page at port 8091 is a dark control panel: a live camera hero (only the image updates when a new frame arrives), Sentry, Detection, and Run after reboot switches, pattern pickers, a sensitivity slider with Less/More labels, a schedule editor, Away mode (auto-sentry when listed phones leave the home Wi-Fi), face enrollment, the HomeKit setup code and QR until the camera is paired, and a **Test recording** button. It has no login.

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/api/status` | Ready flag, switches, person/audio/encoder state, `homekit.recording` (including `selected_video`, `selected_audio`, `recording_audio_active`, and `last_recording_dump`) |
| `GET` | `/api/snapshot.jpg` | Latest JPEG |
| `GET` | `/api/stream.mjpg` | Motion JPEG preview |
| `GET` | `/api/homekit/qr.png` | Pairing QR (404 once paired) |
| `GET` | `/api/motion-log?n=500` | Recent motion / command log (`~/.local/share/reachy-sentry/motion.jsonl`) |
| `POST` | `/api/sentry` | `{"on": true}` — Sentry switch |
| `POST` | `/api/detection` | `{"on": true}` — Detection switch |
| `POST` | `/api/run-after-reboot` | `{"on": true}` — start again after a power cycle (user crontab) |
| `POST` | `/api/schedule` | `{"windows": [...], "timezone": "..."}` |
| `POST` | `/api/sensitivity` | `{"value": 0.55}` (0–1) |
| `POST` | `/api/test-recording` | `{"seconds": 12}` — push HomeKit motion TRUE without changing Sentry or Detection |
| `POST` | `/api/faces` | `{"name": "..."}` — enroll the current frame |
| `DELETE` | `/api/faces/{id}` | Remove an enrolled face |
| `POST` | `/api/wake` | Wake the robot so you can enroll a face |
| `POST` | `/api/simulate` | Mock mode only (`kind`: `motion`, `left`, `right`, `unknown`, `known`) |

A detection also stores a small JPEG in `~/.local/share/reachy-sentry/events/` (the last 50 are kept).

## Recordings

The accessory offers **1280×720 @ 15 fps** only, with 4000 ms fragments. A 1080p encode used about one full core; 720p is the next size a Home hub actually selects, at less than half the pixels. Small sizes (320×240, 640×480) and 1080p stay out of the offer so the hub cannot pick the expensive encode. A real hub has selected **1280×720 @ 15 fps**, baseline, level 3.1, 1000 kbit/s, 4 s keyframes, and AAC-LC 32 kHz mono when Record Audio is on.

Live view stays 640×480 at 8 fps. A recording is a **separate on-demand encode**: convert to YUV at the source size, scale with `fast_bilinear`, then x264 `ultrafast` / `zerolatency` on one thread (`ref=1`, `rc-lookahead=0`). A measured 15 s 720p@15 clip uses about **68% of a core** (mean; a brief start spike still hits ~110%), down from ~110% mean at 1080p@15. The process is started with `nice 10` and `ionice` class 2 priority 7 so the always-on AAC capture (around 9% of a core) and the detector are not starved. Audio is re-encoded as AAC-LC 32 kHz mono at 32 kbit/s, with a 4 s preroll aligned to the video window.

The last session is written to `~/.local/share/reachy-sentry/hksv-dump/` (`00-init.mp4`, fragment files, `combined.mp4`, and `session.json` with packet counts and volume). Turn that off with `camera.dump_recordings: false` or `REACHY_SENTRY_DUMP_RECORDING=0`.

`POST /api/test-recording` is the way to trigger a clip without walking in front of the camera. A stored clip is the hub closing the data stream with reason `NORMAL`.

## Troubleshooting

**No notifications, or no clip on the timeline**

- Use a HomePod or Apple TV as the home hub, and an iCloud+ plan
- In the Home app, set Recording Options to **Stream & Allow Recording** (and Record Audio if you want sound)
- Pair the **standalone camera**, not a bridge. If an old bridge pairing is still in Home, remove it and pair again as above
- `GET /api/status` → `homekit.recording`: you want `recording_active` and `recording_configured` true, `motion_subscribers` above zero, and a selected video/audio configuration. If those stay false, the hub has not subscribed yet — the app is fine
- The journal logs `HomeKit motion TRUE pushed to N subscribed controller(s)` and the data-stream close reason. `TIMEOUT`, `BAD_DATA`, or `UNEXPECTED_FAILURE` means the clip was not stored
- `POST /api/test-recording` rules out “nobody walked by”

**The robot makes a wake-up sound after a deploy or restart.** That is the SDK. This app never plays detection sounds. Batch changes so you restart only once.

**Live view has audio, recordings do not.** Record Audio must be on in Recording Options. `recording_audio_active` should be true, and `hksv-dump/session.json` should show audio packets and a mean volume that is not silence.

**Host not found.** Check `reachy-mini.local`, then `reachy-mini.home`. On the robot, localhost is tried first.

## Development

```bash
python3 -m pip install -e '.[dev]'
python3 -m pytest          # 175 tests at 0.1.36
python3 -m reachy_sentry --mock
```

Mock mode has a fake camera and head. The page can simulate motion and a voice on the left or right.

```bash
python3 -m reachy_sentry enroll --name Alex --image photo.jpg
```

| Path | Role |
| --- | --- |
| `reachy_sentry/main.py` | Reachy Mini app entry |
| `support.py` | First-start ffmpeg and reboot crontab |
| `runtime.py` | Sentry loop, rings, test recording |
| `homekit.py` / `homekit_access.py` | HAP accessory and data-stream logging |
| `recording.py` | On-demand ffmpeg fMP4 session |
| `persons.py` / `tracking.py` / `scan.py` | Detector, follow, ±90° sweep |
| `audio.py` / `encoder.py` | AAC capture and live H.264 / Opus |
| `web.py` | Local UI and `/api/*` |
| `config.py` | YAML defaults and persistence |

There is no robot and no Home hub in the CI workspace. Tests cover the schedule and switches, motion masking, prebuffer and fMP4 boxes, faces on synthetic images, and the HAP recording advertisement.

## Limitations

- This is not an Apple-certified accessory. A hub update can change what is accepted. HAP-python 5.1+ implements classic HKSV, not the experimental WebRTC path.
- **720p@15 recording** is lighter than 1080p but still uses most of a core (~68% in a measured 15 s clip, versus ~110% at 1080p@15). The encoder runs at lower niceness so the detector keeps priority. The live 640×480@8 stream is cheap. The offer is 720p@15 only; a real hub selected that after a configuration-number bump, without 1080p in the list.
- **Face recognition** is a household matcher: Haar (if OpenCV 4.x is installed) plus a 16×16 cosine on a gray crop, up to five samples per person, no cloud model. Haar runs only when you enroll a face and when the person detector has already found someone, not on every frame. Without OpenCV it uses a center crop, which is only useful for a tightly framed photo or the mock.
- Person detection downloads YOLOX-nano once into the data directory (Apache-2.0, SHA-256 checked) and then stays offline.
- Colors assume the camera is BGR. If the SDK ever delivers RGB, colors in Home will be swapped.
- The web UI has no login. Anyone on the LAN can see the setup code until pairing and can enroll faces.
- **Run after reboot** is off until the control page turns it on. Off means no user crontab line starts the app after a power cycle. Starting Reachy Sentry does not set or clear the daemon startup app. The app does not install a systemd unit.
- The static ffmpeg is downloaded only when the system binary lacks libx264 or SRTP, and only for aarch64 and x86_64. The download needs a network that one time. If it fails, snapshots and the switches still work.

This repository does not include a license file.
