"""Room patterns: a name, a loop, numeric steps, and an optional sound reaction.

The file lives beside config.yaml. The control page rewrites config.yaml and
drops comments, so patterns stay in their own file. A missing file is written
once. A pattern someone deleted stays deleted.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from pathlib import Path

import yaml

from reachy_sentry.aiming import PITCH_MAX_DEG, PITCH_MIN_DEG
from reachy_sentry.scan import ScanConfig, scan_poses, scan_stops

PATTERN_ON_DEFAULT = "sweep"
PATTERN_OFF_DEFAULT = "pet"

# Antenna degree signs are not verified. The installed code only wiggles a
# pair of opposite radian values and then returns to zero. Nothing in that
# path says which sign sits low. The numbers below are explicit examples.

_STEP_KEYS = {
    "yaw_deg",
    "pitch_deg",
    "body_yaw_deg",
    "z_mm",
    "antennas_deg",
    "move_s",
    "hold_s",
    "turn_to_sound",
}


class PatternError(ValueError):
    """patterns.yaml could not be read."""


@dataclass(frozen=True)
class Step:
    yaw_deg: float | None = None
    pitch_deg: float | None = None
    body_yaw_deg: float | None = None
    z_mm: float | None = None
    antennas_deg: tuple[float, float] | None = None
    move_s: float = 1.0
    hold_s: float = 0.0
    turn_to_sound: bool = False
    yaw_set: bool = False
    pitch_set: bool = False
    body_set: bool = False
    z_set: bool = False
    antennas_set: bool = False


@dataclass(frozen=True)
class Glance:
    """Bounds for an occasional look. The player picks a value inside each range."""

    after_s: tuple[float, float]
    yaw_deg: tuple[float, float]
    antenna_deg: tuple[float, float]
    move_s: float
    hold_s: float


@dataclass(frozen=True)
class Pattern:
    name: str
    loop: bool
    steps: tuple[Step, ...]
    on_sound: tuple[Step, ...] | None
    glance: Glance | None = None


@dataclass(frozen=True)
class ResolvedStep:
    """A step with omitted pose fields left as None so the current value stays."""

    yaw_deg: float | None
    pitch_deg: float | None
    body_yaw_deg: float | None
    z_mm: float | None
    antennas_deg: tuple[float, float] | None
    move_s: float
    hold_s: float


def _num(value: float) -> str:
    text = f"{float(value):.2f}".rstrip("0").rstrip(".")
    return "0" if text in {"", "-0"} else text


def _pose_step(
    yaw: float,
    pitch: float,
    body: float | None,
    move_s: float,
    hold_s: float,
    antennas: tuple[float, float] = (0.0, 0.0),
) -> Step:
    return Step(
        yaw_deg=float(yaw),
        pitch_deg=float(pitch),
        body_yaw_deg=None if body is None else float(body),
        z_mm=0.0,
        antennas_deg=antennas,
        move_s=float(move_s),
        hold_s=float(hold_s),
        yaw_set=True,
        pitch_set=True,
        body_set=body is not None,
        z_set=True,
        antennas_set=True,
    )


def sweep_steps() -> tuple[Step, ...]:
    """The scan the app already runs: ping-pong, pitch 0 / +8 / -4, body follows."""

    steps = []
    for pose in scan_poses(ScanConfig()):
        steps.append(
            _pose_step(
                pose.yaw_deg,
                pose.pitch_deg,
                pose.body_yaw_deg if pose.body_yaw_deg is not None else pose.yaw_deg,
                pose.duration_s,
                pose.hold_s,
            )
        )
    return tuple(steps)


def _travel(previous: float, yaw: float) -> float:
    return max(0.8, abs(float(yaw) - float(previous)) / 30.0)


def lawnmower_steps() -> tuple[Step, ...]:
    """Right-hand pass at +8°, return pass at -4°."""

    stops = scan_stops(ScanConfig())
    right = [(yaw, 8.0) for yaw in stops]
    back = [(yaw, -4.0) for yaw in list(reversed(stops))[1:]]
    path = right + back
    previous = path[-1][0]
    steps = []
    for yaw, pitch in path:
        steps.append(_pose_step(yaw, pitch, yaw, _travel(previous, yaw), 3.0))
        previous = yaw
    return tuple(steps)


def up_down_steps() -> tuple[Step, ...]:
    """At every yaw stop: level, up, then down, before the next sideways move."""

    stops = scan_stops(ScanConfig())
    path = stops + stops[-2:0:-1] if len(stops) > 2 else stops
    previous = path[-1]
    steps = []
    for yaw in path:
        arrive = _travel(previous, yaw)
        steps.append(_pose_step(yaw, 0.0, yaw, arrive, 2.0))
        steps.append(_pose_step(yaw, 8.0, yaw, 0.6, 2.0))
        steps.append(_pose_step(yaw, -4.0, yaw, 0.6, 2.0))
        previous = yaw
    return tuple(steps)


def side_hold_steps() -> tuple[Step, ...]:
    """The sweep, with a longer hold at the far left and the far right."""

    steps = []
    for step in sweep_steps():
        hold = 8.0 if step.yaw_deg is not None and abs(step.yaw_deg) >= 90 else step.hold_s
        steps.append(
            Step(
                yaw_deg=step.yaw_deg,
                pitch_deg=step.pitch_deg,
                body_yaw_deg=step.body_yaw_deg,
                z_mm=0.0,
                antennas_deg=step.antennas_deg,
                move_s=step.move_s,
                hold_s=hold,
                yaw_set=True,
                pitch_set=True,
                body_set=True,
                z_set=True,
                antennas_set=True,
            )
        )
    return tuple(steps)


def door_watch_steps() -> tuple[Step, ...]:
    """A long hold on one spot, a short glance at another, then back."""

    spot = _pose_step(25, 0, 25, 1.5, 40)
    glance = _pose_step(-35, 0, -35, 1.2, 4)
    return (spot, glance, spot)


def occasional_scan_steps() -> tuple[Step, ...]:
    """A long hold, one full sweep, then the long hold again."""

    hold = _pose_step(0, 0, 0, 1.5, 45)
    return (hold, *sweep_steps(), hold)


# Sleep height is z = -0.044 m. Half of that, rounded, is a small drop
# that is not the sleep pose. Pitch stays 0 so the head stays level.
CURIOUS_REST_Z_MM = -20.0
CURIOUS_NORMAL_Z_MM = 0.0
# SDK antenna order is [right, left]. 0° is vertical: the tip is above the head.
# INIT_ANTENNAS is about [-10, 10] degrees, a small offset from that vertical
# pose so the ears do not shake. SLEEP_ANTENNAS is [-3.05, 3.05] radians,
# about [-175, 175] degrees, which folds the ears down below the head.
# [-35, 35] is the sleep sign but only a small step off vertical, so the ears
# still point up. 130° is well past horizontal and short of the sleep fold.
CURIOUS_EARS_DOWN = (-130.0, 130.0)
CURIOUS_EARS_UP = (-10.0, 10.0)


def pet_steps() -> tuple[Step, ...]:
    """Same lowered rest as curious-pet. Glances are not steps in this list."""

    return curious_pet_steps()


def _curious_pose(z_mm: float, antennas: tuple[float, float], move_s: float, hold_s: float) -> Step:
    return Step(
        yaw_deg=0.0,
        pitch_deg=0.0,
        body_yaw_deg=0.0,
        z_mm=z_mm,
        antennas_deg=antennas,
        move_s=move_s,
        hold_s=hold_s,
        yaw_set=True,
        pitch_set=True,
        body_set=True,
        z_set=True,
        antennas_set=True,
    )


def curious_pet_steps() -> tuple[Step, ...]:
    """One lowered rest, head level. Glances are not steps in this list."""

    return (_curious_pose(CURIOUS_REST_Z_MM, CURIOUS_EARS_DOWN, 1.5, 2),)


def curious_pet_glance() -> Glance:
    """Random gap, then one small yaw inside the range. Not a left/right cycle."""

    return Glance(
        after_s=(8.0, 32.0),
        yaw_deg=(-40.0, 40.0),
        antenna_deg=(30.0, 55.0),
        move_s=1.5,
        hold_s=5.0,
    )


def curious_pet_sound() -> tuple[Step, ...]:
    """Rise to normal height, look toward the sound, then settle back down."""

    rise = Step(
        pitch_deg=0.0,
        z_mm=CURIOUS_NORMAL_Z_MM,
        antennas_deg=CURIOUS_EARS_UP,
        pitch_set=True,
        z_set=True,
        antennas_set=True,
        move_s=0.8,
    )
    look = Step(
        pitch_deg=0.0,
        z_mm=CURIOUS_NORMAL_Z_MM,
        antennas_deg=CURIOUS_EARS_UP,
        pitch_set=True,
        z_set=True,
        antennas_set=True,
        turn_to_sound=True,
        move_s=1.2,
        hold_s=5.0,
    )
    settle = _curious_pose(CURIOUS_REST_Z_MM, CURIOUS_EARS_DOWN, 1.5, 0)
    return (rise, look, settle)


def saved_viewpoint_steps() -> tuple[Step, ...]:
    """Straight ahead until Save this view appends a spot."""

    return (_pose_step(0, 0, 0, 1.5, 60),)


def static_steps() -> tuple[Step, ...]:
    return (_pose_step(0, 0, 0, 1.0, 60),)


def builtin_patterns() -> dict[str, Pattern]:
    return {
        "sweep": Pattern("sweep", True, sweep_steps(), None),
        "lawnmower": Pattern("lawnmower", True, lawnmower_steps(), None),
        "up-down": Pattern("up-down", True, up_down_steps(), None),
        "saved-viewpoints": Pattern("saved-viewpoints", True, saved_viewpoint_steps(), None),
        "side-holds": Pattern("side-holds", True, side_hold_steps(), None),
        "door-watch": Pattern("door-watch", True, door_watch_steps(), None),
        "occasional-scan": Pattern("occasional-scan", True, occasional_scan_steps(), None),
        "pet": Pattern("pet", True, pet_steps(), None, curious_pet_glance()),
        "curious-pet": Pattern(
            "curious-pet", True, curious_pet_steps(), curious_pet_sound(), curious_pet_glance()
        ),
        "static": Pattern("static", True, static_steps(), None),
    }


def _format_step(step: Step) -> str:
    parts: list[str] = []
    if step.turn_to_sound:
        parts.append("turn_to_sound: true")
    if step.yaw_set and step.yaw_deg is not None:
        parts.append(f"yaw_deg: {_num(step.yaw_deg)}")
    if step.pitch_set and step.pitch_deg is not None:
        parts.append(f"pitch_deg: {_num(step.pitch_deg)}")
    if step.body_set and step.body_yaw_deg is not None:
        parts.append(f"body_yaw_deg: {_num(step.body_yaw_deg)}")
    if step.z_set and step.z_mm is not None:
        parts.append(f"z_mm: {_num(step.z_mm)}")
    if step.antennas_set and step.antennas_deg is not None:
        left, right = step.antennas_deg
        parts.append(f"antennas_deg: [{_num(left)}, {_num(right)}]")
    parts.append(f"move_s: {_num(step.move_s)}")
    if step.hold_s:
        parts.append(f"hold_s: {_num(step.hold_s)}")
    return "- {" + ", ".join(parts) + "}"


PATTERN_DESCRIPTIONS = {
    "sweep": "Looks left and right across the room, pausing about every 30 degrees, with the body following.",
    "lawnmower": "Sweeps to the right at pitch +8 degrees, then back at pitch -4 degrees. Positive pitch looks down.",
    "up-down": "At each stop, sets pitch to 0, then +8, then -4, before moving sideways. Positive pitch looks down.",
    "saved-viewpoints": "Holds spots saved from the live view. Until one is saved, it stays straight ahead.",
    "side-holds": "The same left-to-right sweep, with a longer pause at the far left and the far right.",
    "door-watch": "Holds one spot, takes a short glance at another, then returns.",
    "occasional-scan": "Holds still, makes one full sweep, then holds still again.",
    "pet": "Rests with the whole head lowered a little and level, antennas down. Glances a small random amount, then returns. A sound does not move it.",
    "curious-pet": "Rests with the whole head lowered a little, still level, and both antennas down. Every so often it glances a small random amount, then returns. On a sound, even when Detection is off, the head rises to its normal height, the antennas rise, it looks toward the sound, then it settles back down.",
    "static": "Stays straight ahead. A sound does not move it.",
}


def describe_pattern(name: str, pattern: Pattern | None = None) -> str:
    known = PATTERN_DESCRIPTIONS.get(name)
    if known:
        return known
    if pattern is None:
        return "A list of poses from the patterns file."
    sound = "A sound runs its reaction." if pattern.on_sound else "A sound does not move it."
    return f"{len(pattern.steps)} pose steps. {sound}"


def builtin_patterns_text() -> str:
    """Explicit numeric steps."""

    lines = [
        "# z_mm is vertical height. 0 is the normal height. -20 is a small drop.",
        "# The SDK sleep pose is about -44 mm and also tilts. This drop does not tilt.",
        "# Antennas are [right, left] degrees. 0 is vertical, ears up.",
        "# Ears down is [-130, 130], toward the sleep pose near [-175, 175], not the small [-35, 35] offset.",
        "# Ears up for a sound is [-10, 10], the SDK upright offset.",
        "# glance_after_s, glance_yaw_deg, and glance_antenna_deg are low then high.",
        "# A glance picks one yaw inside that range after a random wait. It is not a fixed left/right list.",
        "# A field left out of a step keeps the current pose.",
        "# loop omitted means the list repeats. loop: false holds the last step.",
        "patterns:",
    ]
    for pattern in builtin_patterns().values():
        lines.append(f"  {pattern.name}:")
        lines.append("    loop: true")
        lines.append("    steps:")
        lines.extend(f"      {_format_step(step)}" for step in pattern.steps)
        if pattern.on_sound:
            lines.append("    on_sound:")
            lines.extend(f"      {_format_step(step)}" for step in pattern.on_sound)
        lines.extend(_format_glance(pattern.glance))
    lines.append("")
    return "\n".join(lines)


def _format_glance(glance: Glance | None) -> list[str]:
    if glance is None:
        return []
    return [
        f"    glance_after_s: [{_num(glance.after_s[0])}, {_num(glance.after_s[1])}]",
        f"    glance_yaw_deg: [{_num(glance.yaw_deg[0])}, {_num(glance.yaw_deg[1])}]",
        f"    glance_antenna_deg: [{_num(glance.antenna_deg[0])}, {_num(glance.antenna_deg[1])}]",
        f"    glance_move_s: {_num(glance.move_s)}",
        f"    glance_hold_s: {_num(glance.hold_s)}",
    ]


def pattern_yaml_block(name: str) -> str:
    pattern = builtin_patterns()[name]
    lines = [f"  {name}:", "    loop: true", "    steps:"]
    lines.extend(f"      {_format_step(step)}" for step in pattern.steps)
    if pattern.on_sound:
        lines.append("    on_sound:")
        lines.extend(f"      {_format_step(step)}" for step in pattern.on_sound)
    lines.extend(_format_glance(pattern.glance))
    return "\n".join(lines)


def curious_pet_yaml_block() -> str:
    return pattern_yaml_block("curious-pet")


def _is_side_look(step: Step) -> bool:
    if not step.yaw_set or step.yaw_deg is None:
        return False
    return abs(abs(step.yaw_deg) - 20.0) < 0.5 and (step.pitch_deg or 0.0) == 0.0


def curious_pet_has_side_looks(pattern: Pattern) -> bool:
    return any(_is_side_look(step) for step in pattern.steps)


def curious_pet_is_pitched_rest(pattern: Pattern) -> bool:
    """The previous curious-pet: one tilted rest, no vertical field."""

    if any(step.z_set for step in list(pattern.steps) + list(pattern.on_sound or ())):
        return False
    return any(
        step.pitch_set and step.pitch_deg is not None and abs(step.pitch_deg - 12.0) < 0.5
        for step in pattern.steps
    )


def curious_pet_needs_replacement(pattern: Pattern) -> bool:
    return (
        curious_pet_has_side_looks(pattern)
        or curious_pet_is_pitched_rest(pattern)
        or curious_pet_is_short_ears(pattern)
    )


def _near(value: float | None, expected: float, tol: float = 0.6) -> bool:
    return value is not None and abs(value - expected) < tol


def _antennas_near(pair: tuple[float, float] | None, expected: tuple[float, float]) -> bool:
    return pair is not None and _near(pair[0], expected[0]) and _near(pair[1], expected[1])


def _is_previous_short_ear_rest(pattern: Pattern) -> bool:
    """The 0.1.34 rest: z -20, pitch 0, antennas [-35, 35], small glance bounds."""

    glance = pattern.glance
    if glance is None or len(pattern.steps) != 1:
        return False
    if not (
        _near(glance.after_s[0], 8)
        and _near(glance.after_s[1], 32)
        and _near(glance.yaw_deg[0], -15)
        and _near(glance.yaw_deg[1], 15)
        and _near(glance.antenna_deg[0], 4)
        and _near(glance.antenna_deg[1], 12)
    ):
        return False
    rest = pattern.steps[0]
    return _near(rest.z_mm, -20) and _near(rest.pitch_deg, 0) and _antennas_near(rest.antennas_deg, (-35.0, 35.0))


def curious_pet_is_short_ears(pattern: Pattern) -> bool:
    if not _is_previous_short_ear_rest(pattern) or not pattern.on_sound:
        return False
    return any(_antennas_near(step.antennas_deg, (25.0, -25.0)) for step in pattern.on_sound)


def pet_is_short_ears(pattern: Pattern) -> bool:
    return _is_previous_short_ear_rest(pattern) and pattern.on_sound is None


def pet_is_old(pattern: Pattern) -> bool:
    """The previous pet: pitch -4, a sound reaction, and no vertical drop."""

    if pattern.glance is not None or pattern.on_sound is None:
        return False
    if any(step.z_set for step in list(pattern.steps) + list(pattern.on_sound)):
        return False
    return any(
        step.pitch_set and step.pitch_deg is not None and abs(step.pitch_deg + 4.0) < 0.5
        for step in pattern.steps
    )


def _insert_normal_height(line: str) -> str:
    """Add z_mm: 0 to one flow-style step. A step that already sets it is unchanged."""

    code, marker, comment = line.partition("#")
    if "z_mm" in code or "{" not in code or "}" not in code:
        return line
    closing = code.rfind("}")
    prefix = code[:closing].rstrip()
    joiner = "" if prefix.endswith("{") else ", "
    updated = prefix + joiner + "z_mm: 0" + code[closing:]
    if marker:
        return updated + marker + comment
    return updated


def fill_omitted_height(text: str) -> str:
    """Command normal height where a non-pet step left z_mm out.

    Pet and curious-pet are skipped, so their lowered rest stays. A step that
    already writes z_mm is not changed. Comments stay where they are.
    """

    lines = text.splitlines()
    current: str | None = None
    in_list = False
    list_indent = 0
    updated: list[str] = []
    for line in lines:
        code = line.split("#", 1)[0]
        if not code.strip():
            updated.append(line)
            continue
        indent = len(code) - len(code.lstrip(" "))
        stripped = code.strip()
        if indent <= 2 and stripped.endswith(":") and not stripped.startswith("-"):
            current = stripped[:-1].strip()
            in_list = False
            updated.append(line)
            continue
        if current in {"pet", "curious-pet"}:
            updated.append(line)
            continue
        if stripped in {"steps:", "on_sound:"}:
            in_list = True
            list_indent = indent
            updated.append(line)
            continue
        if in_list and indent <= list_indent and not stripped.startswith("-"):
            in_list = False
        if in_list and stripped.startswith("-"):
            updated.append(_insert_normal_height(line))
            continue
        updated.append(line)
    suffix = "\n" if text.endswith("\n") else ""
    return "\n".join(updated) + suffix


def replace_pattern_block(text: str, name: str, block: str) -> str:
    """Replace one pattern mapping. Comments outside that block stay."""

    lines = text.splitlines()
    key = f"  {name}:"
    start = None
    for index, line in enumerate(lines):
        if line.split("#", 1)[0].rstrip() == key:
            start = index
            break
    if start is None:
        return text
    end = len(lines)
    for index in range(start + 1, len(lines)):
        raw = lines[index]
        if not raw.strip():
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        if raw.lstrip().startswith("#") and indent > 2:
            continue
        if indent <= 2:
            end = index
            break
    replacement = block.splitlines()
    updated = lines[:start] + replacement + lines[end:]
    suffix = "\n" if text.endswith("\n") or text == "" else ""
    return "\n".join(updated) + suffix


def _clamp_pitch(value: float) -> float:
    return max(PITCH_MIN_DEG, min(PITCH_MAX_DEG, float(value)))


def _step_from_raw(raw: dict) -> Step:
    if not isinstance(raw, dict):
        raise PatternError("A step must be a mapping of numbers.")
    unknown = set(raw) - _STEP_KEYS
    if unknown:
        raise PatternError(f"Unknown step field: {', '.join(sorted(unknown))}.")
    turn = bool(raw.get("turn_to_sound", False))
    antennas = None
    antennas_set = "antennas_deg" in raw and raw.get("antennas_deg") is not None
    if antennas_set:
        pair = raw.get("antennas_deg")
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            raise PatternError("antennas_deg needs two numbers.")
        antennas = (float(pair[0]), float(pair[1]))
    yaw_set = "yaw_deg" in raw and raw.get("yaw_deg") is not None
    pitch_set = "pitch_deg" in raw and raw.get("pitch_deg") is not None
    body_set = "body_yaw_deg" in raw and raw.get("body_yaw_deg") is not None
    z_set = "z_mm" in raw and raw.get("z_mm") is not None
    move = float(raw.get("move_s", 1.0) if raw.get("move_s") is not None else 1.0)
    hold = float(raw.get("hold_s", 0.0) if raw.get("hold_s") is not None else 0.0)
    if move < 0 or hold < 0:
        raise PatternError("move_s and hold_s must be >= 0.")
    return Step(
        yaw_deg=float(raw["yaw_deg"]) if yaw_set else None,
        pitch_deg=_clamp_pitch(raw["pitch_deg"]) if pitch_set else None,
        body_yaw_deg=float(raw["body_yaw_deg"]) if body_set else None,
        z_mm=float(raw["z_mm"]) if z_set else None,
        antennas_deg=antennas,
        move_s=move,
        hold_s=hold,
        turn_to_sound=turn,
        yaw_set=yaw_set and not turn,
        pitch_set=pitch_set,
        body_set=body_set,
        z_set=z_set,
        antennas_set=antennas_set,
    )


def _range_pair(raw: dict, key: str, name: str) -> tuple[float, float]:
    value = raw.get(key)
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise PatternError(f"Pattern '{name}' {key} needs two numbers, low then high.")
    low, high = float(value[0]), float(value[1])
    if low > high:
        raise PatternError(f"Pattern '{name}' {key} must list the low number first.")
    return low, high


def _glance_from_raw(body: dict, name: str) -> Glance | None:
    keys = ("glance_after_s", "glance_yaw_deg", "glance_antenna_deg", "glance_move_s", "glance_hold_s")
    present = [key for key in keys if key in body]
    if not present:
        return None
    missing = [key for key in keys if key not in body]
    if missing:
        raise PatternError(f"Pattern '{name}' is missing {', '.join(missing)}.")
    move = float(body["glance_move_s"])
    hold = float(body["glance_hold_s"])
    if move < 0 or hold < 0:
        raise PatternError(f"Pattern '{name}' glance times must be >= 0.")
    return Glance(
        after_s=_range_pair(body, "glance_after_s", name),
        yaw_deg=_range_pair(body, "glance_yaw_deg", name),
        antenna_deg=_range_pair(body, "glance_antenna_deg", name),
        move_s=move,
        hold_s=hold,
    )


def parse_patterns(text: str) -> dict[str, Pattern]:
    try:
        raw = yaml.safe_load(text) if text.strip() else {}
    except yaml.YAMLError as exc:
        raise PatternError(str(exc)) from exc
    if not isinstance(raw, dict) or not isinstance(raw.get("patterns"), dict):
        raise PatternError("The file needs a patterns mapping.")
    patterns: dict[str, Pattern] = {}
    for name, body in raw["patterns"].items():
        if not isinstance(body, dict):
            raise PatternError(f"Pattern '{name}' must be a mapping.")
        allowed = {
            "loop",
            "steps",
            "on_sound",
            "glance_after_s",
            "glance_yaw_deg",
            "glance_antenna_deg",
            "glance_move_s",
            "glance_hold_s",
        }
        unknown = set(body) - allowed
        if unknown:
            raise PatternError(f"Pattern '{name}' has unknown fields: {', '.join(sorted(unknown))}.")
        loop = True if "loop" not in body else bool(body.get("loop"))
        steps_raw = body.get("steps") or []
        if not isinstance(steps_raw, list) or not steps_raw:
            raise PatternError(f"Pattern '{name}' needs at least one step.")
        sound_raw = body.get("on_sound")
        on_sound = None
        if sound_raw is not None:
            if not isinstance(sound_raw, list):
                raise PatternError(f"Pattern '{name}' on_sound must be a list.")
            on_sound = tuple(_step_from_raw(item) for item in sound_raw)
        patterns[str(name)] = Pattern(
            name=str(name),
            loop=loop,
            steps=tuple(_step_from_raw(item) for item in steps_raw),
            on_sound=on_sound,
            glance=_glance_from_raw(body, name),
        )
    return patterns


def format_step_line(step: Step) -> str:
    return _format_step(step)


def step_from_view(yaw: float, pitch: float, body: float | None, antennas: tuple[float, float]) -> Step:
    return _pose_step(yaw, _clamp_pitch(pitch), 0.0 if body is None else body, 1.0, 0.0, antennas)


def append_step_text(text: str, name: str, step: Step) -> str:
    """Insert one step into `name` without rewriting the rest of the file."""

    newline = "\n" if text.endswith("\n") or not text else ""
    lines = text.splitlines()
    key = f"  {name}:"
    start = None
    for index, line in enumerate(lines):
        stripped = line.split("#", 1)[0].rstrip()
        if stripped == key or stripped == f"  {name}":
            start = index
            break
    if start is None:
        raise PatternError(f"Unknown pattern '{name}'.")
    end = len(lines)
    for index in range(start + 1, len(lines)):
        raw = lines[index]
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        if indent <= 2:
            end = index
            break
    steps_at = None
    for index in range(start + 1, end):
        if lines[index].split("#", 1)[0].strip() == "steps:":
            steps_at = index
            break
    step_line = "      " + _format_step(step)
    if steps_at is None:
        lines.insert(end, "    steps:")
        lines.insert(end + 1, step_line)
    else:
        steps_indent = len(lines[steps_at]) - len(lines[steps_at].lstrip(" "))
        last_item = steps_at
        stop = end
        for index in range(steps_at + 1, end):
            raw = lines[index]
            if not raw.strip() or raw.lstrip().startswith("#"):
                continue
            indent = len(raw) - len(raw.lstrip(" "))
            if indent <= steps_indent:
                stop = index
                break
            if raw.lstrip().startswith("-"):
                last_item = index
                item_indent = " " * indent
                step_line = item_indent + _format_step(step)
        lines.insert(last_item + 1 if last_item != steps_at else stop, step_line)
    return "\n".join(lines) + ("\n" if text.endswith("\n") or newline or text else "")


class PatternPlayer:
    """Walks a pattern. Omitted fields are not filled in here."""

    def __init__(self, pattern: Pattern, rng: random.Random | None = None) -> None:
        self.pattern = pattern
        self.index = 0
        self.next_mono = 0.0
        self._sound: list[Step] | None = None
        self._sound_yaw: float | None = None
        self.holding_last = False
        self._resume_hold = False
        self._rng = rng or random.Random()
        self._glance: list[Step] | None = None
        self.idle_until: float | None = None

    def defer(self, now: float, seconds: float) -> None:
        self.next_mono = max(self.next_mono, float(now) + max(0.0, float(seconds)))

    def resume_near(self, now: float, yaw: float | None) -> None:
        steps = self.pattern.steps
        if steps and yaw is not None:
            aimed = [index for index, step in enumerate(steps) if step.yaw_set and step.yaw_deg is not None]
            if aimed:
                self.index = min(aimed, key=lambda index: abs(float(steps[index].yaw_deg or 0) - float(yaw)))
        self._sound = None
        self.holding_last = False
        self.next_mono = float(now)

    def begin_sound(self, now: float, yaw_deg: float | None) -> bool:
        """Start on_sound. False when this pattern has no sound list or one is already running."""

        if not self.pattern.on_sound or self._sound is not None:
            return False
        self._resume_hold = self.holding_last
        self._sound = list(self.pattern.on_sound)
        self._sound_yaw = None if yaw_deg is None else float(yaw_deg)
        self._glance = None
        self.idle_until = None
        self.holding_last = False
        self.next_mono = float(now)
        return True

    def due(self, now: float) -> ResolvedStep | None:
        if now < self.next_mono:
            return None
        if self.idle_until is not None and self._sound is None and self._glance is None:
            if now < self.idle_until:
                return None
            self._glance = self._make_glance()
            self.idle_until = None
        step = self._take_sound()
        if step is None:
            step = self._take_glance()
        armed = False
        if step is None:
            step = self._take_main()
            armed = step is not None and self.pattern.glance is not None
        if step is None:
            return None
        yaw = self._sound_yaw if step.turn_to_sound else step.yaw_deg
        yaw_set = step.turn_to_sound or step.yaw_set
        resolved = ResolvedStep(
            yaw_deg=yaw if yaw_set else None,
            pitch_deg=step.pitch_deg if step.pitch_set else None,
            body_yaw_deg=step.body_yaw_deg if step.body_set else None,
            z_mm=step.z_mm if step.z_set else None,
            antennas_deg=step.antennas_deg if step.antennas_set else None,
            move_s=step.move_s,
            hold_s=step.hold_s,
        )
        if resolved.pitch_deg is not None:
            resolved = ResolvedStep(
                yaw_deg=resolved.yaw_deg,
                pitch_deg=_clamp_pitch(resolved.pitch_deg),
                body_yaw_deg=resolved.body_yaw_deg,
                z_mm=resolved.z_mm,
                antennas_deg=resolved.antennas_deg,
                move_s=resolved.move_s,
                hold_s=resolved.hold_s,
            )
        self.next_mono = float(now) + resolved.move_s + resolved.hold_s
        if armed or (self._glance is not None and not self._glance):
            self._arm_idle(self.next_mono)
            if self._glance is not None and not self._glance:
                self._glance = None
        return resolved

    def _arm_idle(self, ready_at: float) -> None:
        glance = self.pattern.glance
        if glance is None:
            self.idle_until = None
            return
        wait = self._rng.uniform(glance.after_s[0], glance.after_s[1])
        self.idle_until = float(ready_at) + wait

    def _make_glance(self) -> list[Step]:
        glance = self.pattern.glance
        rest = self.pattern.steps[0]
        if glance is None:
            return []
        yaw = self._rng.uniform(glance.yaw_deg[0], glance.yaw_deg[1])
        lift = self._rng.uniform(glance.antenna_deg[0], glance.antenna_deg[1])
        antennas = rest.antennas_deg
        if antennas is not None:
            antennas = (antennas[0] + lift, antennas[1] - lift)
        look = Step(
            yaw_deg=yaw,
            pitch_deg=0.0,
            body_yaw_deg=0.0,
            z_mm=rest.z_mm,
            antennas_deg=antennas,
            move_s=glance.move_s,
            hold_s=glance.hold_s,
            yaw_set=True,
            pitch_set=True,
            body_set=True,
            z_set=rest.z_set,
            antennas_set=antennas is not None,
        )
        return [look, rest]

    def _take_glance(self) -> Step | None:
        if not self._glance:
            return None
        step = self._glance.pop(0)
        return step

    def _take_sound(self) -> Step | None:
        if self._sound is None:
            return None
        if not self._sound:
            self._sound = None
            self.holding_last = self._resume_hold
            return None
        return self._sound.pop(0)

    def _take_main(self) -> Step | None:
        if self._sound is not None:
            self._sound = None
        steps = self.pattern.steps
        if not steps or self.holding_last:
            return None
        step = steps[self.index]
        if self.index + 1 >= len(steps):
            if self.pattern.loop:
                self.index = 0
            else:
                self.holding_last = True
        else:
            self.index += 1
        return step


class PatternBook:
    """Last good patterns stay in use when a later read fails."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.patterns: dict[str, Pattern] = {}
        self.error: str | None = None
        self._mtime: float | None = None
        self._good: dict[str, Pattern] = {}

    def ensure(self) -> None:
        """Write the built-in file only when it is missing."""

        if not self.path.exists():
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(builtin_patterns_text(), encoding="utf-8")
            self._mtime = None
        self.reload_if_changed(force=True)

    def reload_if_changed(self, force: bool = False) -> bool:
        try:
            mtime = self.path.stat().st_mtime
        except OSError as exc:
            self.error = str(exc)
            return False
        if not force and self._mtime is not None and mtime == self._mtime:
            return False
        try:
            text = self.path.read_text(encoding="utf-8")
            parsed = parse_patterns(text)
        except (OSError, PatternError) as exc:
            self._mtime = mtime
            self.error = str(exc)
            if self._good:
                self.patterns = self._good
            return False
        rewritten = text
        current = parsed.get("curious-pet")
        if current is not None and curious_pet_needs_replacement(current):
            rewritten = replace_pattern_block(rewritten, "curious-pet", curious_pet_yaml_block())
        old_pet = parsed.get("pet")
        if old_pet is not None and (pet_is_old(old_pet) or pet_is_short_ears(old_pet)):
            rewritten = replace_pattern_block(rewritten, "pet", pattern_yaml_block("pet"))
        rewritten = fill_omitted_height(rewritten)
        if rewritten != text:
            self.path.write_text(rewritten, encoding="utf-8")
            try:
                parsed = parse_patterns(rewritten)
                mtime = self.path.stat().st_mtime
            except (OSError, PatternError) as exc:
                self._mtime = mtime
                self.error = str(exc)
                if self._good:
                    self.patterns = self._good
                return False
        self._mtime = mtime
        self.error = None
        self.patterns = parsed
        self._good = parsed
        return True

    def save_view(self, name: str, step: Step) -> None:
        if name not in self.patterns and name not in self._good:
            raise PatternError(f"Unknown pattern '{name}'.")
        text = self.path.read_text(encoding="utf-8") if self.path.is_file() else ""
        self.path.write_text(append_step_text(text, name, step), encoding="utf-8")
        self._mtime = None
        self.reload_if_changed(force=True)
        if self.error:
            raise PatternError(self.error)
