"""Store metadata, and the first-start ffmpeg and reboot setup."""

import ast
import re
from pathlib import Path

import yaml

from reachy_sentry.support import (
    APP_NAME,
    CRON_MARKER,
    apply_reboot,
    boot_script,
    crontab_with_boot,
    ensure_ffmpeg,
    features_from_output,
    install_reboot_cron,
    prepare_robot,
    prepend_path,
    release_archive_name,
    systemd_autostart_present,
)

# Same pattern the daemon uses in _get_custom_app_url_from_file. re.search returns the first match.
DAEMON_APP_URL = re.compile(
    r'custom_app_url\s*(?::\s*[^=]+)?\s*=\s*["\']([^"\']+)["\']'
)

ROOT = Path(__file__).resolve().parents[1]


def _readme_metadata() -> dict:
    lines = (ROOT / "README.md").read_text(encoding="utf-8").splitlines()
    assert lines[0].strip() == "---"
    body = []
    for line in lines[1:]:
        if line.strip() == "---":
            break
        body.append(line.strip())
    metadata = yaml.safe_load("\n".join(body))
    assert isinstance(metadata, dict)
    return metadata


def test_readme_metadata_passes_the_reachy_store_check():
    metadata = _readme_metadata()
    assert metadata["title"].strip()
    assert metadata["sdk"] == "static"
    assert "reachy_mini" in metadata["tags"]
    assert "reachy_mini_python_app" in metadata["tags"]
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    install = readme.split("## Install", 1)[1].split("\n## ", 1)[0]
    assert "Reachy Mini store" in install
    assert "Hugging Face" in install
    assert "does not change the daemon startup app" in install
    assert "Run after reboot" in install
    assert "install-reachy-sentry" not in readme
    assert "192.168" not in readme
    assert (ROOT / "index.html").is_file()
    assert (ROOT / "style.css").is_file()


def test_store_dependencies_include_opencv_4_and_the_robot_onnxruntime():
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    dependencies = text.split("[project.optional-dependencies]", 1)[0]
    assert "opencv-python-headless>=4.8,<5" in dependencies
    assert "onnxruntime==1.27.0" in dependencies
    assert "numpy>=2.2.5" in dependencies
    import tomllib

    project = tomllib.loads(text)
    assert project["project"]["name"] == "reachy_sentry"
    entry_points = project["project"]["entry-points"]["reachy_mini_apps"]
    assert entry_points == {"reachy_sentry": "reachy_sentry.main:ReachySentry"}
    main = (ROOT / "reachy_sentry" / "main.py").read_text(encoding="utf-8")
    assert "class ReachySentry(ReachyMiniApp)" in main
    assert main.count("prepare_robot(") == 1


def test_daemon_regex_reads_the_quoted_control_page_url():
    main = (ROOT / "reachy_sentry" / "main.py").read_text(encoding="utf-8")
    assert "custom_app_url = None" in main
    assert 'custom_app_url: str | None = "http://0.0.0.0:8091"' in main
    assert "self.custom_app_url = f" not in main
    assert DAEMON_APP_URL.findall(main) == ["http://0.0.0.0:8091"]
    assert DAEMON_APP_URL.search(main).group(1) == "http://0.0.0.0:8091"
    from urllib.parse import urlparse

    from reachy_sentry.main import ReachySentry

    advertised = urlparse(ReachySentry.custom_app_url)
    assert advertised.hostname == "0.0.0.0"
    assert advertised.port == 8091


def test_ffmpeg_features_require_libx264_and_srtp_not_srt():
    encoders = " V..... libx264              H.264\n V..... libx264rgb           RGB\n"
    protocols = "Input:\n  file\n  srtp\n  srt\n"
    assert features_from_output(encoders, protocols) is True
    assert features_from_output("libx265", protocols) is False
    assert features_from_output(encoders, "Input:\n  srt\n  rtp\n") is False
    assert features_from_output("libx264rgb", protocols) is False


def test_release_archive_matches_the_cpu():
    assert release_archive_name("aarch64") == "ffmpeg-release-arm64-static.tar.xz"
    assert release_archive_name("x86_64") == "ffmpeg-release-amd64-static.tar.xz"
    assert release_archive_name("armv7l") is None


def test_system_ffmpeg_is_kept_when_it_already_has_x264_and_srtp(tmp_path):
    def fetch(_directory):
        raise AssertionError("should not download")

    found = ensure_ffmpeg(tmp_path, which=lambda _name: "/usr/bin/ffmpeg", probe=lambda _binary: True, fetch=fetch)
    assert found is None


def test_local_ffmpeg_is_used_when_the_system_binary_is_not_enough(tmp_path):
    downloaded = tmp_path / "ffmpeg"
    downloaded.write_text("binary", encoding="utf-8")

    def fetch(_directory):
        raise AssertionError("should not download when the local binary is already usable")

    found = ensure_ffmpeg(tmp_path, which=lambda _name: None, probe=lambda binary: binary == str(downloaded), fetch=fetch)
    assert found == downloaded


def test_missing_ffmpeg_is_fetched_without_sudo(tmp_path):
    destination = tmp_path / "ffmpeg"

    def fetch(directory):
        binary = directory / "ffmpeg"
        binary.write_text("static", encoding="utf-8")
        return binary

    found = ensure_ffmpeg(tmp_path, which=lambda _name: None, probe=lambda binary: binary == str(destination), fetch=fetch)
    assert found == destination
    assert "sudo" not in (ROOT / "reachy_sentry" / "support.py").read_text(encoding="utf-8").split("def ensure_ffmpeg", 1)[1].split("def prepend_path", 1)[0]


def test_boot_script_starts_the_name_the_daemon_already_uses():
    assert APP_NAME == "reachy_sentry"
    script = boot_script(APP_NAME, 8000)
    ast.parse(script)
    assert "reachy_sentry" in script
    assert "reachy-sentry-camera" not in script
    assert "/api/apps/current-app-status" in script
    assert "/api/apps/start-app/" in script
    assert "sudo" not in script
    assert ".config/reachy-sentry" not in script
    assert "/api/apps/startup-app" not in script
    assert "APP = 'reachy_sentry'" in script
    assert 'BASE + "/api/apps/start-app/" + APP' in script


def test_crontab_keeps_other_lines_and_is_idempotent():
    script = Path("/home/pollen/.local/share/reachy-sentry/reachy-sentry-autostart.py")
    existing = "0 3 * * * /usr/bin/backup\n"
    once = crontab_with_boot(existing, script, "/usr/bin/python3")
    twice = crontab_with_boot(once, script, "/usr/bin/python3")
    assert twice == once
    assert "/usr/bin/backup" in twice
    assert twice.count("@reboot") == 1
    assert "sudo" not in twice
    assert "# reachy-sentry-autostart" in twice


def test_install_reboot_cron_writes_the_script_and_not_the_config(tmp_path):
    script = tmp_path / "reachy-sentry" / "reachy-sentry-autostart.py"
    written = {}

    def read_crontab():
        return written.get("cron", "")

    def write_crontab(text):
        written["cron"] = text

    text = boot_script(APP_NAME, 8000)
    first = install_reboot_cron(script, text, executable="/usr/bin/python3", read_crontab=read_crontab, write_crontab=write_crontab)
    second = install_reboot_cron(script, text, executable="/usr/bin/python3", read_crontab=read_crontab, write_crontab=write_crontab)
    assert first == "installed"
    assert second == "already"
    assert script.read_text(encoding="utf-8") == text
    assert script.stat().st_mode & 0o111
    assert "@reboot" in written["cron"]
    assert not (tmp_path / ".config").exists()


def test_prepend_path_puts_the_directory_first(monkeypatch):
    monkeypatch.setenv("PATH", "/usr/bin")
    prepend_path(Path("/home/pollen/.local/share/reachy-sentry/bin"))
    import os

    assert os.environ["PATH"].split(os.pathsep)[0] == "/home/pollen/.local/share/reachy-sentry/bin"
    prepend_path(Path("/home/pollen/.local/share/reachy-sentry/bin"))
    assert os.environ["PATH"].split(os.pathsep).count("/home/pollen/.local/share/reachy-sentry/bin") == 1


class _Robot:
    port = 8000


class _Sentry:
    run_after_reboot = False


class _Config:
    def __init__(self, root: Path, reboot: bool = False) -> None:
        self.root = root
        self.robot = _Robot()
        self.sentry = _Sentry()
        self.sentry.run_after_reboot = reboot

    def data_dir(self) -> Path:
        return self.root


def _crontab_box(initial: str = ""):
    state = {"cron": initial, "writes": 0}

    def read():
        return state["cron"]

    def write(text: str) -> None:
        state["writes"] += 1
        state["cron"] = text

    return state, read, write


def test_default_off_and_first_start_do_not_create_a_crontab(tmp_path, monkeypatch):
    state, read, write = _crontab_box("0 3 * * * /usr/bin/backup\n")
    monkeypatch.setattr("reachy_sentry.support._read_crontab", read)
    monkeypatch.setattr("reachy_sentry.support._write_crontab", write)
    monkeypatch.setattr("reachy_sentry.support.ensure_ffmpeg", lambda *_a, **_k: None)

    def refuse_startup(*_args, **_kwargs):
        raise AssertionError("starting the app must not write the daemon startup app")

    monkeypatch.setattr("urllib.request.urlopen", refuse_startup)
    assert apply_reboot(False, tmp_path / "reachy-sentry-autostart.py", 8000, read_crontab=read, write_crontab=write) == "absent"
    assert state["writes"] == 0
    prepare_robot(_Config(tmp_path))
    assert state["writes"] == 0
    assert "@reboot" not in state["cron"]
    assert CRON_MARKER not in state["cron"]


def test_reboot_toggle_on_adds_one_marked_line_and_off_removes_it(tmp_path):
    state, read, write = _crontab_box("0 3 * * * /usr/bin/backup\n")
    script = tmp_path / "reachy-sentry-autostart.py"
    first = apply_reboot(True, script, 8000, executable="/usr/bin/python3", read_crontab=read, write_crontab=write)
    second = apply_reboot(True, script, 8000, executable="/usr/bin/python3", read_crontab=read, write_crontab=write)
    assert first == "installed"
    assert second == "already"
    assert state["cron"].count("@reboot") == 1
    assert state["cron"].count(CRON_MARKER) == 1
    assert "/usr/bin/backup" in state["cron"]
    assert "reachy_sentry" in script.read_text(encoding="utf-8")
    assert "sudo" not in state["cron"]
    removed = apply_reboot(False, script, 8000, executable="/usr/bin/python3", read_crontab=read, write_crontab=write)
    assert removed == "removed"
    assert "@reboot" not in state["cron"]
    assert CRON_MARKER not in state["cron"]
    assert "/usr/bin/backup" in state["cron"]
    assert apply_reboot(False, script, 8000, executable="/usr/bin/python3", read_crontab=read, write_crontab=write) == "absent"


def test_systemd_unit_file_blocks_a_second_boot_path(tmp_path):
    unit = tmp_path / "reachy-sentry-autostart.service"
    unit.write_text("[Unit]\n", encoding="utf-8")

    def refuse(*_args, **_kwargs):
        raise AssertionError("systemctl should not be asked when the unit file exists")

    assert systemd_autostart_present(unit, run=refuse) is True


def test_enabled_unit_without_the_file_still_counts_as_installed(tmp_path):
    class Result:
        stdout = "enabled\n"
        returncode = 0

    assert systemd_autostart_present(tmp_path / "missing.service", run=lambda *_a, **_k: Result()) is True


def test_saved_reboot_choice_is_applied_on_start_without_installing_systemd(tmp_path, monkeypatch):
    state, read, write = _crontab_box("")
    monkeypatch.setattr("reachy_sentry.support._read_crontab", read)
    monkeypatch.setattr("reachy_sentry.support._write_crontab", write)
    monkeypatch.setattr("reachy_sentry.support.ensure_ffmpeg", lambda *_a, **_k: None)

    def refuse_startup(*_args, **_kwargs):
        raise AssertionError("starting the app must not write the daemon startup app")

    monkeypatch.setattr("urllib.request.urlopen", refuse_startup)
    prepare_robot(_Config(tmp_path, reboot=True))
    assert state["cron"].count("@reboot") == 1
    body = (ROOT / "reachy_sentry" / "support.py").read_text(encoding="utf-8")
    prepare = body.split("def prepare_robot", 1)[1].split("\ndef ", 1)[0]
    assert "set_startup_app" not in prepare
    assert "startup-app" not in prepare
    source = body
    assert "systemctl disable" not in source
    assert "systemctl stop" not in source
    assert "systemctl enable" not in source
