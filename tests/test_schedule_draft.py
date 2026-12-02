import shutil
import subprocess
from pathlib import Path

import pytest


def test_schedule_draft_logic_in_node():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is required for the schedule draft unit test")
    script = Path(__file__).with_name("test_schedule_draft.js")
    subprocess.run([node, str(script)], check=True, cwd=Path(__file__).resolve().parents[1])
