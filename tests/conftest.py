import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="session")
def compose_config():
    if not (docker := shutil.which("docker")):
        pytest.skip("Docker Compose CLI required (no daemon needed)")
    env = {
        name: os.environ[name]
        for name in ("PATH", "HOME", "TMPDIR", "DOCKER_CONFIG")
        if name in os.environ
    }
    compose = [docker, "compose"]
    if subprocess.run(compose + ["version"], env=env, capture_output=True).returncode:
        pytest.skip("Docker Compose CLI required (no daemon needed)")

    def config(
        *options: str,
        cwd: Path = ROOT,
        overrides: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [*compose, *options, "config", "--format", "json"],
            cwd=cwd,
            env=env | (overrides or {}),
            capture_output=True,
            text=True,
        )

    return config
