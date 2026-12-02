---
title: Reachy Guard
tags:
  - reachy_mini_python_app
---

# Reachy Guard

Reachy Mini Wireless becomes a HomeKit camera for Apple Home. Guarding turns on when the **Guard** switch is on or the on-device schedule is open. No Home Assistant and no Mac as a server: the process belongs on the robot.

The switch is a HomeKit accessory. A Home app automation turns it on when the last person leaves and off when someone arrives. The schedule (time zone Europe/Amsterdam, no windows by default) stays on the device.

## Why HAP-python

HomeKit Secure Video is not a plain RTSP stream. The home hub wants a camera with RTP/SRTP for live view, a motion sensor as the trigger, a prebuffer, and fragmented MP4 over the HomeKit Data Stream.

| Option | Fits the Mini? |
| --- | --- |
| HAP-python ≥ 5.1 | Yes. Same process as the Python app. Classic HKSV since 5.1 (recording management + HDS). |
| HAP-NodeJS / Scrypted | HKSV works, but it is a second runtime next to the daemon. Too heavy on about 4 GB of RAM. |
| go2rtc | Small binary, live view is possible. HKSV in the stable release is not reliable; the full implementation is still in open pull requests. |

So this app uses HAP-python, with one software H.264 encode (ffmpeg libx264, ultrafast, 640×480, 8 fps). The hardware encoder `v4l2h264enc` stays with the daemon for WebRTC. This app reads raw frames through the SDK and does not open the hardware encoder.

## What you need

- A Reachy Mini Wireless, daemon running, on the same LAN as the iPhone.
- A home hub (HomePod, Apple TV, or iPad) and iCloud+ for HKSV recordings. Without a hub you still get live view after pairing, but no recording.
- `ffmpeg` with libx264 on the robot. Without ffmpeg, snapshots, motion, and the switch still work; live view and recording fragments do not.
- Optional: `onnxruntime` for person detection and tracking (already in the robot's apps venv).
- Optional: `opencv-python-headless` for real face detection. Detection itself makes no sound.

## Host names

The default is `reachy-mini.local` (mDNS). The SDK does the same. If that name does not resolve, the next hostname is `reachy-mini.home` (router DNS). On the robot itself, `127.0.0.1:8000` is tried first, then that list. A flag, `robot.host` in the config, or `REACHY_GUARD_HOST` skips the list. Use `<robot-ip>` there when you need a raw address. The previous environment variable name is still read once.

## Install on the robot

From the source tarball or the wheel (no OpenCV, no model download):

```bash
scp reachy-homekit-camera.tar.gz pollen@reachy-mini.local:/tmp/
ssh pollen@reachy-mini.local
sudo apt-get install -y ffmpeg
/venvs/apps_venv/bin/pip install /tmp/reachy-homekit-camera.tar.gz
curl -X POST http://127.0.0.1:8000/api/apps/start-app/reachy_homekit_camera
```

`ffmpeg` is the only system package. On Debian arm64 the package itself is about 2.5 MB; with libavcodec and codecs, expect roughly 40–100 MB, less if GStreamer already has those libraries. Pip then adds HAP-python, Pillow, and qrcode. Numpy, PyYAML, and zeroconf are already required by current `reachy-mini`, so they are not fetched again. Expect about 20–40 MB extra in `apps_venv`. Do not add OpenCV for the base install: faces are a center crop, with no network and no model. Haar detection works only when `cv2` is already in the venv. `opencv-python-headless` is a separate extra of about 36 MB (wheel) and is not part of this install.

Start again after a reboot or an antenna tap:

```bash
curl -X PUT http://127.0.0.1:8000/api/apps/startup-app \
  -H 'Content-Type: application/json' \
  -d '{"startup_app":"reachy_homekit_camera"}'
```

The daemon's `startup_app` only fires on wake (an antenna tap), not after a reboot. To start Reachy Guard after boot, add a systemd oneshot that waits for the daemon and starts the app when no app is running:

```ini
# /etc/systemd/system/reachy-guard-autostart.service
[Unit]
Description=Start Reachy Guard app after boot
After=reachy-mini-daemon.service network-online.target
Wants=reachy-mini-daemon.service

[Service]
Type=oneshot
User=pollen
ExecStart=/usr/local/bin/reachy-guard-autostart.sh

[Install]
WantedBy=multi-user.target
```

```bash
#!/bin/bash
# /usr/local/bin/reachy-guard-autostart.sh
APP=reachy_homekit_camera
for i in $(seq 1 90); do
  if curl -sf localhost:8000/api/daemon/status | grep -q '"ready":true'; then break; fi
  sleep 2
done
sleep 5
for i in $(seq 1 5); do
  status=$(curl -s localhost:8000/api/apps/current-app-status)
  if [ "$status" != "null" ] && [ -n "$status" ]; then echo "app already running: $status"; exit 0; fi
  curl -s -X POST localhost:8000/api/apps/start-app/$APP && echo && exit 0
  sleep 10
done
exit 1
```

Then `sudo chmod +x /usr/local/bin/reachy-guard-autostart.sh && sudo systemctl enable reachy-guard-autostart.service`. The app runs about two minutes after power-on.

The page is at `http://reachy-mini.local:8091`. Logs: `sudo journalctl -u reachy-mini-daemon -f`. The HomeKit switch **Detection** is on by default. Off: no turn toward motion or sound, and no HKSV trigger. Patrol keeps running while guarding is on. Each detection keeps a small JPEG in `~/.local/share/reachy-guard/events/` (the last 50).

Moves, detection, sounds, and IK errors are in `~/.local/share/reachy-guard/motion.jsonl` (about 5 MB at most) and at `GET /api/motion-log?n=500`. The journal gets one line per command, patrol transition, sound, and IK error. The 5 Hz pose and every detector decision stay in the jsonl file only.

On first start, `~/.local/share/reachy-guard` is created by moving the previous data directory when the new one does not exist yet. That move keeps `homekit.state`, `pairing.json`, `motion.jsonl`, `events/`, and `switch.json`. Switch keys from earlier versions are renamed to `guard` and `detection` without changing their values. Config moves the same way from `~/.config/reachy-guard`.

Pairing: open the page, read the code or scan the QR, and add an accessory in Home. Since 0.1.16 Reachy Guard is one standalone camera accessory (category camera) with the Guard and Detection switches on it, like a real HomeKit camera: Home hubs never set up Secure Video recording for a camera behind a bridge (with the bridge the hub switched recording on but never chose a recording configuration). The standalone camera has its own HomeKit identity and setup code (`homekit-camera.state`, `pairing-camera.json`). Moving from the bridge:

1. In Home, remove the bridge (Home Hubs & Bridges → Reachy Guard → Remove Bridge) while the old version still runs.
2. Update the app. The page then shows a new setup code and QR.
3. Add the accessory in Home with that code, then set Recording Options to Stream & Allow Recording.
4. Recreate automations that used the old Guard switch.

`homekit.bridge: true` brings back the old bridge with its old pairing files, which are kept.

Automations, with no time condition (the schedule does the hours):

- Last person leaves → turn Guard on
- Someone comes home → turn Guard off

## Local, without a robot

```bash
python3 -m pip install -e '.[dev]'
python3 -m pytest
python3 -m reachy_homekit_camera --mock
```

Mock mode has a fake camera and a fake head. On the page you can simulate motion and a voice on the left or right. Faces in the mock are a fixed pattern in the center of the picture.

Enroll a face from a file:

```bash
python3 -m reachy_homekit_camera enroll --name Tycho --image photo.jpg
```

## Configuration

`config.example.yaml`. Without a file, the same defaults apply. The page writes changes to `~/.config/reachy-guard/config.yaml`. State (switches, faces, HomeKit keys) is in `~/.local/share/reachy-guard/`. HAP-python stores the pairing, not the setup code; that code is in `pairing.json` so the QR stays the same after a restart.

Guarding = the Guard switch **or** an open schedule window. The switch means “nobody home” (a Home automation). A window also guards while that switch is off. With no windows, only the switch counts. An end time before the start time runs past midnight; the listed days are the days the window starts. A saved all-week 00:00–24:00 window from an older version, never saved from the page, is cleared on load.

The robot wakes when the app starts, even when it is not guarding. Live video is available immediately and you can enroll a face. Patrol, detection, and the HomeKit motion sensor run when Guard is on or the schedule is open. `/api/status` sets `guard_reason` to `guard_switch`, `schedule`, or `null`.

By default it stays awake for the whole app run (`guard.idle_sleep_s: 0`). Set that to a number of seconds to sleep after that long without guarding. With no camera frame, the page sends a JPEG that says ASLEEP, not a broken icon.

While guarding and nobody is in view, the head **scans**: a sweep from `scan.yaw_min_deg` to `scan.yaw_max_deg` (default −90°…+90°, 180° in total) and back, in steps of at most `scan.step_deg` (30°), at `scan.speed_deg_s` (30°/s), with a pause of `scan.dwell_s` (3 s) at each stop so motion detection can settle. The pitch cycles through `scan.pitches_deg` (0°, 8°, −4°). The body turns with the head (`scan.body_follow`, at most `scan.body_limit_deg`, 90°), so the camera covers the room and not just the front. A motion or sound turn uses one absolute pose: current yaw plus the offset, clamped to the scan range and pitch −10°…+15°, minimum jerk for about 1 s, then a short antenna wiggle (±15°, about 1 s, no sound). The body only follows a turn when the head would be more than `scan.body_follow_deg` (30°) away from it. `scan.enabled: false` brings back the old fixed `patrol.poses`.

Sound counts only when `speech_detected` stays on for about 1.5 s inside a 2 s window, with a stable direction. The daemon does not report a separate sound level, only that flag. There are 10 s between sound turns, and the direction is ignored while the robot itself is moving. Motion counts only when a local blob persists for a few frames. A bbox larger than about 60% of the frame, or changed pixels spread evenly across the frame, is noise or an exposure change. The mask stays on during and shortly after the robot’s own move.

Only a local motion blob raises the HomeKit motion sensor, and only while Guard is on or the schedule is open. Outside both, or when only sound turns the head, there is no notification and no `detection` record. The log then sets `notify_why` (`guard off and outside the schedule`, or `sound only`). No beep and no speech. The wake sound at startup stays with the SDK.

A `goto` can come back from the daemon as `time value is out of range [0,1]`. That is a known race at the end of a move (the clock is read twice). The duration we send is always positive, the antenna wiggle waits until the head goto has returned, and that one error counts as a finished move instead of an aborted task.

The measured yaw of −170°…95° in 0.1.5 was real accumulation, not a units bug. With Detection off, measured yaw stayed inside −24°…22°, on the ±25° patrol points, so the Euler reader and the degrees from `create_head_pose` are right. Body yaw is separate (the first joint) and is not added into that head yaw. An Euler wrap would jump yaw only near a pitch of ±90°; the patrol does not do that. `look_at_image` / `look_at_world` started from the current pose, with no clamp and no return, and 35 turns in three minutes walked out of range.

## No notification or recording in the Home app

A motion event only reaches the Home app when the home hub (an Apple TV or HomePod that stays at home) subscribes to this camera. HomeKit Secure Video also needs an iCloud+ plan and **Stream & Allow Recording** (or Stream) switched on for the camera in its Home app settings. `GET /api/status` has `homekit.recording` with what the hub did so far: `recording_active` (the hub switched recording on), `recording_configured` (it chose a recording configuration), `selected_video`, `camera_active`, `hub_connections` and `recording_sessions` (open recording streams), `motion_subscribers` (controllers that listen for motion) and `last_motion_push`. The journal says `HomeKit motion TRUE pushed to N subscribed controller(s)` on every event, and `The Home hub opened recording stream` when a recording starts. Every read or write of the recording, operating-mode and data-stream characteristics is logged with the controller and pairing, and summarised in `homekit.recording.access` (`reads`, `writes`, and `last`). The same object has `hds`: the HomeKit Data Stream message flow (`dataSend.open`, the open response, `mediaInitialization` / `mediaFragment` packets, `dataSend.close` with the hub's reason, `dataSend.ack`, and a connection drop). A `double_encoded` flag is set if a TLV8 value looks like it was base64-encoded twice. The hub only selects a recording configuration when every advertised recording resolution uses 15 or 24/30 fps: 320×240@15 (Apple Watch), 640×480@30, and 1280×720 / 1920×1080 at 15 and 30, with a 4000 ms fragment, matching HAP-NodeJS cameras that record. The live stream stays 640×480 at 8 fps. The recording path is encoded separately at the size the hub selected (scaled with ffmpeg, ultrafast preset, one encode thread), so a 1920×1080@15 selection is actually produced. The recording ffmpeg writes fragmented MP4 the way HAP-NodeJS cameras do (`frag_keyframe+empty_moov+default_base_moof`). When Record audio is on (RecordingAudioActive=1 and the selected configuration has an AAC codec), the microphone AAC is re-encoded as AAC-LC 32 kHz mono at 32 kbit/s, with audio and video preroll aligned to the same 4 s window. The last recording session is saved under the app data directory in `hksv-dump/` (`00-init.mp4`, fragment files, `combined.mp4`, and `session.json` with packet counts and volume). Set `camera.dump_recordings: false` (or `REACHY_GUARD_DUMP_RECORDING=0`) to turn that off. `recording_configured` turns true once the hub has chosen one. The hub caches what it read, so when the offer changes the app raises the HomeKit configuration number once (`The recording offer changed` in the journal) and the hub reads the camera again. If `recording_active` stays false and `motion_subscribers` is 0, the app is fine and the Home app or hub setup is the cause.

To start a recording attempt without walking in front of the camera, use **Test recording** on the local page, or `POST /api/test-recording` with an optional `{"seconds": 12}`. That pushes HomeKit motion TRUE for about 12 seconds and then follows the real detector again. It does not change the Guard or Detection switches. A successful clip is the hub closing the data stream with reason `NORMAL` (or an `ack`); `TIMEOUT`, `BAD_DATA`, or a connection drop before that means the clip was not stored.

## Person tracking

A person detector (YOLOX-nano, Apache-2.0, about 3.6 MB) runs through onnxruntime on the robot. On first start it is downloaded into the data directory and its SHA-256 is checked; nothing else leaves the robot. The published model has a 416×416 input; the app rewrites it to `person.input_size` (320 by default), which is about twice as fast on the CM4. It analyses still frames only (never while the head moves): every `person.scan_interval_s` (1 s) while scanning and every `person.track_interval_s` (0.5 s) while following someone.

- **Detection event.** The first sighting counts like motion: the HomeKit motion sensor (and so an HKSV recording), a `detection` record with a thumbnail and face recognition, and the antenna wiggle. It is gated the same way: only while guarding (Guard switch or schedule) and with Detection on. Never a sound.
- **Following.** While the person stays in view, the head turns toward them in small, quiet corrections (`track.gain`, `track.deadzone`, `track.move_s`); the body joins for larger turns. Sounds do not pull the head away from a person.
- **Lost.** After `track.lost_s` (4 s) without a sighting, the scan resumes from the stop nearest to where the head is. Finding someone again within `track.repeat_s` (60 s) of the last person event resumes following without a new event, so one visit does not become a burst of notifications.
- **Sound.** A sound that keeps coming from the same direction (`guard.sound_repeat_limit` turns, default 3, within 3 minutes and 20°, such as a TV) stops turning the head while it continues.
- `GET /api/status` has a `person` block: `enabled`, `running`, `error`, `input`, `inference_ms`, `analysed`, `tracking`, and `box`.
- `person.enabled: false` turns detection and tracking off.

## SDK boundary

Called, and documented by Pollen / Hugging Face:

- `ReachyMini(host="reachy-mini.local", connection_mode="localhost_only"|"network", media_backend=..., automatic_body_yaw=True)`
- `wake_up`, `goto_sleep`, `goto_target`, `create_head_pose`
- `look_at_world` and `get_current_head_pose` as in the official direction-of-arrival example: point `[sin θ, cos θ, 0]`, θ with 0 = left, π/2 = front/back, π = right
- `look_at_image(u, v)` for an image point (u to the right, v down, strictly inside the resolution)
- `media.get_frame`, `media.get_DoA`, `media.play_sound`
- `GET /api/state/doa` (`angle`, `speech_detected`) and `GET /api/daemon/status` (`backend_status.motor_control_mode`)

`get_DoA` is tried on the media object first, without `start_recording()`, because that call marks the audio devices busy. If that fails, the REST route from the example is used.

Uncertain, so isolated:

- The Python docstring for `get_frame` only says “uint8, HxWx3”. The media stack describes raw BGR over IPC. The encoder assumes BGR. If the SDK is RGB, the colors in Home are swapped.
- Detection turns use `goto_target` with an absolute head pose (yaw ±35°, pitch −10°…+15°, `body_yaw=None` so the body stays). The 40° yaw limit and the 160° body limit remain only in `doa_to_yaw` for the old fallback path. The sign of the pixel pitch offset is an assumption.
- `goto_target(..., method="minjerk")` follows the public examples. If the installed enum rejects a string, the adapter tries `InterpolationTechnique.MIN_JERK` and then the default.
- `wake_up()` alone does not enable torque. The daemon accepts the pose, plays `wake_up.wav`, and leaves `motor_control_mode` at `disabled`. The head then stays limp against the body and the camera looks into black. Pollen’s own troubleshooting: call `enable_motors()` (or `POST /api/motors/set_mode/enabled`) first, then `wake_up()`. This app does those two steps at startup.
- Haar plus a 16×16 cosine is a household matcher, not a deep network. Without OpenCV there is only a center crop, usable for the mock and for a tightly framed photo, not as a detector.

## Not tested on hardware here

There is no Reachy and no Apple home hub in this workspace. What is tested: the switch or the schedule, the mask during the robot’s own movement, direction of arrival to yaw, the prebuffer, fMP4 boxes, faces on synthetic images, and that the HAP camera advertises the recording service, the motion sensor, and the switches with a 4 s prebuffer.

The automated tests in this workspace still do not cover a real robot or Apple home hub. On a Reachy Mini Wireless paired as a standalone camera, a real Home hub has since confirmed:

- Pairing, live view with microphone audio (Opus over SRTP), and HomeKit Secure Video clips in the Home timeline, including recording audio (AAC-LC) when Record Audio is on
- The hub selecting 1920×1080@15 and closing the data stream with `NORMAL`

Still not exercised in this workspace, and not claimed from the hardware trial:

- Heat, Wi-Fi contention between the daemon WebRTC and the HomeKit RTP, and motor wear from patrol
- Whether `look_at_image` is calibrated on your daemon version (otherwise the yaw fallback path)
- Colors (BGR/RGB) if the SDK ever delivers RGB instead of BGR

## Audio

The microphone is read from the shared ALSA capture `reachymini_audio_src` (a `dsnoop` device from the robot's `/etc/asound.conf`), so it works while the daemon has the audio card open. Nothing is ever played.

- **Live view:** one extra ffmpeg per viewing session encodes Opus (16 kHz mono, 24 kbit/s) and sends it as SRTP to the audio port the Home app negotiated.
- **HKSV recordings:** one always-on ffmpeg encodes AAC-LC (32 kHz mono, 32 kbit/s, resampled from the 16 kHz capture) into the prebuffer. 32 kHz is the only recording rate that HAP-NodeJS cameras with working recordings (homebridge-camera-ffmpeg, Scrypted) offer; with 16 kHz the hub never selected a recording configuration. Fragments carry the audio track when the Home app's "Record audio" setting for the camera is on. Otherwise recordings stay video only.
- **Config:** `camera.audio: false` turns all of it off. `camera.audio_device` changes the ALSA device.
- `GET /api/status` has an `audio` block with `enabled`, `running`, and `error`.

## Risks

- **HKSV on an uncertified accessory.** Apple can reject the camera, recordings can be empty, and a hub update can change the TLV requirements. HAP-python 5.1+ implements the classic path (not the experimental 17.99 WebRTC path). Recording fragments come from ffmpeg's fMP4 muxer; a built-in ISO-BMFF helper remains for tests and diagnostics and is not what the hub receives.
- **Encoder.** One hardware encoder. This app does not open it. Software x264 at 640×480/8 fps should fit; if the Pi gets hot, lower `camera.fps` and `bitrate_kbps` and slow the patrol.
- **Motors and heat.** Patrol and looking toward sound are real movements. The schedule and the switch exist so that does not run all day.
- **The web page has no login.** Anyone on the LAN can see the HomeKit code until pairing and can enroll faces. Do not port-forward it.
- **Sleep while the app holds the slot.** The daemon can reset the pose or stop the app. If the robot wakes again right after “sleep”, that is that handoff.
