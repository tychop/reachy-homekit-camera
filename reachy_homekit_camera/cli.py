"""Opdrachtregel: de app draaien, of een gezicht inschrijven vanuit een foto."""

from __future__ import annotations

import argparse
import logging
import sys

from reachy_homekit_camera.config import load_config
from reachy_homekit_camera.faces import FaceEncoder, Gallery
from reachy_homekit_camera.frames import load_image_bgr, scale_bgr


def main(argv: list[str] | None = None) -> None:
    argv = list(sys.argv[1:] if argv is None else argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if argv and argv[0] == "enroll":
        _enroll(argv[1:])
        return
    parser = argparse.ArgumentParser(description="Reachy Guard, a HomeKit camera on a Reachy Mini.")
    parser.add_argument("--mock", action="store_true", help="Mock robot and mock camera, no hardware.")
    parser.add_argument("--config", help="Pad naar config.yaml")
    parser.add_argument("--host", help="Skip the search list and use only this host.")
    args = parser.parse_args(argv)
    config = load_config(args.config)
    if args.host:
        config.robot.host = args.host
        config.robot.prefer_localhost = False
        config.robot.fallbacks = ()
    if args.mock:
        from reachy_homekit_camera.main import run_mock

        run_mock(config)
        return
    from reachy_homekit_camera.main import ReachyHomekitApp

    ReachyHomekitApp(config).wrapped_run()


def _enroll(argv: list[str]) -> None:
    parser = argparse.ArgumentParser(prog="reachy-homekit enroll")
    parser.add_argument("--name", required=True)
    parser.add_argument("--image", required=True, help="Photo, local, no cloud.")
    parser.add_argument("--config")
    args = parser.parse_args(argv)
    config = load_config(args.config)
    frame = scale_bgr(load_image_bgr(args.image), config.camera.width, config.camera.height)
    embedding = FaceEncoder().embed(frame)
    if not embedding:
        raise SystemExit("No face found in that photo.")
    person = Gallery(config.data_dir() / "faces.json", config.faces.threshold, config.faces.max_samples).enroll(
        args.name, embedding
    )
    print(f"Ingeschreven: {person.name} ({person.id}), {len(person.embeddings)} voorbeeld(en).")
