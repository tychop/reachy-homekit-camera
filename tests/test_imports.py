"""Import every module so a broken indent cannot ship again."""

import importlib
import pkgutil

import reachy_homekit_camera


def test_every_package_module_imports():
    prefix = reachy_homekit_camera.__name__ + "."
    names = []
    for module in pkgutil.walk_packages(reachy_homekit_camera.__path__, prefix):
        importlib.import_module(module.name)
        names.append(module.name)
    assert "reachy_homekit_camera.main" in names
    assert len(names) > 10
