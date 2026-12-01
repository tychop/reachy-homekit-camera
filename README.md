---
title: Reachy Guard
tags:
  - reachy_mini_python_app
---

# Reachy Guard

Reachy Mini Wireless becomes a HomeKit camera for Apple Home. Guarding turns on when the **Guard** switch is on or the on-device schedule is open. No Home Assistant, and no Mac left on as a server: the process belongs on the robot itself.

The switch is a HomeKit accessory. A Home app automation turns it on when the last person leaves and off when someone arrives. The schedule (time zone Europe/Amsterdam, all day by default) stays on the device.

## Waarom HAP-python

HomeKit Secure Video is not a plain RTSP stream. The home hub wants a camera with RTP/SRTP for live view, a motion sensor as the trigger, a prebuffer, and fragmented MP4 over the HomeKit Data Stream.

| Option | Fits the Mini? |
| --- | --- |
| HAP-python ≥ 5.1 | Yes. Same process as the Python app. Classic HKSV since 5.1 (recording management + HDS). |
| HAP-NodeJS / Scrypted | HKSV works, but it is a second runtime next to the daemon. Too heavy on about 4 GB of RAM. |
| go2rtc | Small binary, live view is possible. HKSV in the stable release is not reliable; the full implementation is still in open pull requests. |

So this app uses HAP-python, with one software H.264 encode (ffmpeg libx264, ultrafast, 640×480, 8 fps). The hardware encoder `v4l2h264enc` stays with the daemon for WebRTC. This app reads raw frames through the SDK and does not open the hardware encoder.

## Wat je nodig hebt

- A Reachy Mini Wireless, daemon running, on the same LAN as the iPhone.
- A home hub (HomePod, Apple TV, or iPad) and iCloud+ for HKSV recordings. Without a hub you still get live view after pairing, but no recording.
- `ffmpeg` with libx264 on the robot. Without ffmpeg, snapshots, motion, and the switch still work; live view and recording fragments do not.
- Optional: `opencv-python-headless` for real face detection. Detection itself makes no sound.

## Hostnamen

The default is `reachy-mini.local` (mDNS). The SDK does the same. Fallbacks, if mDNS is broken:

1. `reachy-mini.home` — the router DNS name
2. `reachy-mini.local` — laatst geziene adres op dit netwerk, kan veranderen door DHCP

On the robot itself, `127.0.0.1:8000` is tried first, then that list. The app still works when the robot cannot resolve its own mDNS name. A flag or `REACHY_GUARD_HOST` skips the list. The previous environment variable name is still read once.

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

The page is at `http://reachy-mini.local:8091`. Logs: `sudo journalctl -u reachy-mini-daemon -f`. The HomeKit switch **Detection** is on by default. Off: no turn toward motion or sound, and no HKSV trigger. Patrol keeps running while guarding is on. Each detection keeps a small JPEG in `~/.local/share/reachy-guard/events/` (the last 50).

Moves, detection, sounds, and IK errors are in `~/.local/share/reachy-guard/motion.jsonl` (about 5 MB at most) and at `GET /api/motion-log?n=500`. The journal gets one line per command, patrol transition, sound, and IK error. The 5 Hz pose and every detector decision stay in the jsonl file only.

Pairing: open the page, read the code or scan the QR, and add an accessory in Home. The bridge is called Reachy Guard, the camera Reachy Mini, the switch Guard.

Automations, with no time condition (the schedule does the hours):

- Laatste persoon vertrekt → zet Guard aan
- Iemand komt thuis → zet Guard uit

## Locally, without a robot

```bash
python3 -m pip install -e '.[dev]'
python3 -m pytest
python3 -m reachy_homekit_camera --mock
```

Mock mode has a fake camera and a fake head. On the page you can simulate motion and a voice on the left or right. Faces in the mock are a fixed pattern in the center of the picture.

Een foto inschrijven vanaf een bestand:

```bash
python3 -m reachy_homekit_camera enroll --name Tycho --image foto.jpg
```

## Configuration

`config.example.yaml`. Without a file, the same defaults apply. The page writes changes to `~/.config/reachy-guard/config.yaml`. State (switches, faces, HomeKit keys) is in `~/.local/share/reachy-guard/`. HAP-python stores the pairing, not the setup code; that code is in `pairing.json` so the QR stays the same after a restart.

Guard = switch on **or** an open schedule. The switch is “nobody home” (a Home automation). A window also guards when that switch is off. With no windows, only the switch counts. An end time before the start time runs past midnight; the listed days are the days the window starts. A stored 24/7 window from an older version that was never saved through the page is cleared on load.

When the app starts, the robot wakes even if it is not guarding. You then get live view immediately and can enroll a face. Patrol, detection, and the HomeKit motion sensor run when Guard is on or the schedule is open. `/api/status` sets `guard_reason` to `guard`, `schema`, or `null`.

By default it stays awake for the whole app run (`guard.idle_sleep_s: 0`). Set that to a number of seconds to sleep after that long without guarding. With no camera frame, the page sends a JPEG that says ASLEEP, not a broken icon.

While guarding, a patrol runs (poses in degrees, the same yaw and pitch as `create_head_pose`). A detection then uses one absolute pose: current yaw plus the offset, clamped to head yaw ±35° and pitch −10°…+15°, minimum jerk for about 1 s. Then a short antenna wiggle (±15°, about 1 s, back to neutral, no sound) and, after a pause, the next patrol pose. `look_at_image` and `look_at_world` are no longer used for detection; those added each offset onto the previous pose.

Sound counts only when `speech_detected` stays on for about 1.5 s in a 2 s window, with a stable direction. The daemon gives no separate sound level, only that flag. There are 10 s between two sound turns, and the direction is ignored while the robot itself is moving. Motion counts only when a local blob stays for a few frames. A bbox larger than about 60% of the frame, or changed pixels spread evenly across the frame, is noise or a lighting jump. The mask stays on during and shortly after the robot's own movement.

Only a local motion blob raises the HomeKit motion sensor, and only while Guard is on or the schedule is open. Outside both, or if only sound turns the head, there is no notification and no `detection` line; the log then sets `notify_why` (`guard off and outside the schedule`, or `sound only`). No beep and no speech. The wake sound at startup still comes from the SDK.

A `goto` can come back from the daemon as `time value is out of range [0,1]`. That is a known race at the end of a movement (the clock is read twice). The duration we send is always positive, the antenna wiggle waits until the head goto is done, and that one error counts as a finished movement instead of an aborted task.

The measured yaw of −170°…95° in 0.1.5 was real accumulation, not a units bug. With Detection off, measured yaw stayed inside −24°…22°, on the ±25° patrol points, so the Euler reader and the degrees from `create_head_pose` are right. Body yaw is separate (the first joint) and is not added into that head yaw. An Euler wrap would jump yaw only near a pitch of ±90°; the patrol does not do that. `look_at_image` / `look_at_world` started from the current pose, with no clamp and no return, and 35 turns in three minutes walked out of range.

## SDK-grens

Aangeroepen, en gedocumenteerd door Pollen / Hugging Face:

- `ReachyMini(host="reachy-mini.local", connection_mode="localhost_only"|"network", media_backend=..., automatic_body_yaw=True)`
- `wake_up`, `goto_sleep`, `goto_target`, `create_head_pose`
- `look_at_world` and `get_current_head_pose` as in the official direction-of-arrival example: point `[sin θ, cos θ, 0]`, θ with 0 = left, π/2 = front/back, π = right
- `look_at_image(u, v)` voor beeld (u naar rechts, v naar beneden, strikt binnen de resolutie)
- `media.get_frame`, `media.get_DoA`, `media.play_sound`
- `GET /api/state/doa` (`angle`, `speech_detected`) en `GET /api/daemon/status` (`backend_status.motor_control_mode`)

`get_DoA` is tried first on the media object, without `start_recording()`, because that call marks the audio devices as busy. If that fails, the REST route from the example is used.

Niet zeker, daarom geïsoleerd:

- `get_frame` is documented in Python only as “uint8, HxWx3”. The media stack describes raw BGR over IPC. The encoder assumes BGR. If the SDK is RGB, the colors in Home are swapped.
- Detection turns go through `goto_target` with an absolute head pose (yaw ±35°, pitch −10°…+15°, `body_yaw=None` so the body stays). The 40° yaw limit and the 160° body limit remain only in `doa_to_yaw` for the old fallback path. The pitch sign of the pixel offset is an assumption.
- `goto_target(..., method="minjerk")` follows the public examples. If the installed enum rejects a string, the adapter tries `InterpolationTechnique.MIN_JERK` and then the default.
- `wake_up()` alone does not enable the motors. The daemon accepts the pose, plays `wake_up.wav`, and leaves `motor_control_mode` at `disabled`. The head then hangs limp against the body and the camera looks black inward. Pollen's own troubleshooting: first `enable_motors()` (or `POST /api/motors/set_mode/enabled`), then `wake_up()`. This app does those two steps at startup.
- Haar plus a 16×16 cosine is a household matcher, not a deep network. Without OpenCV there is only a center crop, usable for the mock and for a tightly framed photo, not as a detector.

## Niet getest op hardware

There is no Reachy and no Apple home hub here. What was tested: switch and schedule, the mask during own movement, DoA to yaw, prebuffer, fMP4 boxes, faces on synthetic images, and that the HAP camera advertises the recording service, the motion sensor, and the switch with a 4 s prebuffer.

Niet getest:

- Pairing, live view, and a real HKSV clip in iCloud
- Whether a bridge (two accessories behind one code) is accepted by your iOS version for Secure Video. Set `homekit.bridge: false` if the camera pairs but does not offer recording; the switch then sits on the camera
- Heat, Wi-Fi contention between the daemon WebRTC and the HomeKit RTP, and motor wear from patrol
- Whether `look_at_image` has calibration on your daemon version (otherwise the yaw fallback path)
- Colors (BGR/RGB) and whether iOS accepts the video without audio packets. The stream advertises Opus but sends video only, to avoid a second encode and the microphone lock

## Risico's

- **HKSV on an uncertified accessory.** Apple can reject the camera, recordings can be empty, and a hub update can change the TLV requirements. HAP-python 5.1+ implements the classic path (not the experimental 17.99 WebRTC path). The fMP4 muxer here is a minimal ISO-BMFF and has not been validated against a hub.
- **Encoder.** One hardware encoder. This app does not open it. Software x264 at 640×480/8 fps should fit; if the Pi gets hot, lower `camera.fps` and `bitrate_kbps` and make the patrol slower.
- **Motors and heat.** Patrol and looking toward sound are real movements. The schedule and the switch exist so that does not run all day.
- **The web page has no login.** Anyone on the LAN can see the HomeKit code until pairing and can enroll faces. Do not port-forward it.
- **Sleep while the app holds the lock.** The daemon can reset the pose or stop the app. If the robot wakes again right after “sleep”, that is this interaction.

## English

Reachy Guard turns a Reachy Mini Wireless into a HomeKit camera that runs on the robot. Guarding is on when the HomeKit switch **Guard** is on (your Home automations should set it when the last person leaves and clear it when someone arrives) or the on-device schedule window is open. The default schedule has no windows, so only Guard guards until you save one.

The stack is HAP-python ≥ 5.1 because that release speaks classic HomeKit Secure Video (recording management, a linked motion sensor, fragmented MP4 over the HomeKit Data Stream) inside the Python app. Scrypted and HAP-NodeJS are heavier than the Mini’s RAM budget. go2rtc is small, but stable HKSV is not there yet. The base install does not download a face model and does not depend on OpenCV. Numpy, PyYAML and zeroconf are already required by current `reachy-mini`, so a fresh pip install into `/venvs/apps_venv` adds roughly 20–40 MB plus an `ffmpeg` apt install.

Default host is `reachy-mini.local`. Documented fallbacks are `reachy-mini.home` and `reachy-mini.local`. On the robot, localhost is tried first. Install with the steps above, `ffmpeg` required for live view and recording. Run `python3 -m reachy_homekit_camera --mock` without hardware. The app wakes the robot on startup even when Guard is off, and stays awake until the app exits. Set `guard.idle_sleep_s` to a positive number of seconds to sleep after that long without guarding. Patrol, detection and HKSV motion run when Guard is on or the schedule is open. `/api/status` reports `guard_reason` as `guard`, `schema`, or `null`. Detection turns use one clamped absolute head pose (yaw ±35°, pitch −10°…+15°). Sound turns require about 1.5 s of `speech_detected` with a stable direction, then a 10 s cooldown, and they never raise HomeKit motion or write a detection event. Full-frame or evenly spread motion is ignored. HomeKit motion is only a localized blob while Guard is on or the schedule is open. A real detection wiggles the antennas and makes no sound. The −170°…95° yaw in 0.1.5 was `look_at_image` / `look_at_world` stacking offsets; with detection off the same yaw reader stayed inside the ±25° patrol.

Nothing here was tested on a real robot or a Home hub. The known risks are an uncertified HKSV accessory, software-encoder heat next to the daemon’s hardware encoder, and motor wear from patrol. SDK calls are limited to documented methods; uncertain behavior sits behind `SdkRobot` and is listed above.
