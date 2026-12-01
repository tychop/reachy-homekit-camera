"""Map the microphone-array direction of arrival to a head yaw.

De Reachy-documentatie legt de Direction of Arrival zo vast: 0 radialen is
links, π/2 is voor/achter, π is rechts. Het wereldframe van `look_at_world`
heeft +x naar voren en +y naar links, dus een positieve yaw (rechtshandig
omhoog) kijkt naar links.

Daaruit volgt:

    yaw = -(doa - π/2)

Front (π/2) is yaw 0. Left (0) is +90°. Right (π) is −90°.
The Mini head cannot always take that angle alone; the remainder goes to
de body-yaw. De limieten zijn een voorzichtige softwarecap voor dit
not a quote from a mechanical table.
"""

from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass(frozen=True)
class YawTarget:
    desired_yaw_deg: float
    head_yaw_deg: float
    body_yaw_deg: float


def _wrap_deg(angle: float) -> float:
    return (angle + 180.0) % 360.0 - 180.0


def doa_to_yaw(
    angle_rad: float,
    head_limit_deg: float = 40.0,
    body_limit_deg: float = 160.0,
) -> YawTarget:
    if not math.isfinite(angle_rad):
        raise ValueError("DoA-hoek moet eindig zijn.")
    if head_limit_deg < 0 or body_limit_deg < 0:
        raise ValueError("Yaw limits must be >= 0.")
    desired = _wrap_deg(-math.degrees(angle_rad - math.pi / 2.0))
    head = max(-head_limit_deg, min(head_limit_deg, desired))
    body = max(-body_limit_deg, min(body_limit_deg, desired - head))
    return YawTarget(desired_yaw_deg=desired, head_yaw_deg=head, body_yaw_deg=body)


def offset_to_yaw_pitch(
    cx: float,
    cy: float,
    yaw_gain_deg: float = 35.0,
    pitch_gain_deg: float = 20.0,
) -> tuple[float, float]:
    """Beeldverschuiving naar yaw/pitch.

    `cx` loopt van −1 (links in beeld) tot +1 (rechts). Rechts in beeld is
    is negative yaw, the same convention as `doa_to_yaw`. `cy` runs from −1
    (top) to +1 (bottom); down in the image becomes negative pitch. The
    pitch sign is an assumption for the fallback path. On the robot, image
    beeldvolgen bij voorkeur via `look_at_image`.
    """

    yaw = -float(cx) * float(yaw_gain_deg)
    pitch = -float(cy) * float(pitch_gain_deg)
    return yaw, pitch


def norm_to_pixel(cx: float, cy: float, width: int, height: int) -> tuple[int, int]:
    """Zet een genormaliseerd beeldpunt om naar een pixel die `look_at_image` accepteert.

    Die SDK-methode eist `0 < u < breedte` en `0 < v < hoogte`.
    """

    if width < 2 or height < 2:
        raise ValueError("Beeld is te klein.")
    u = int(round((float(cx) + 1.0) / 2.0 * (width - 1)))
    v = int(round((float(cy) + 1.0) / 2.0 * (height - 1)))
    u = min(max(u, 1), width - 1)
    v = min(max(v, 1), height - 1)
    return u, v
