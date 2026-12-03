"""Validate the resolved topology without Docker daemon or Ascend hardware."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("workers", [2, 4])
def test_resolved_ascend_replicas(workers):
    if not shutil.which("docker"):
        pytest.skip("Docker Compose CLI required (no daemon needed)")
    command = [
        "docker",
        "compose",
        "-f",
        "compose.ascend.yaml",
        "-f",
        "compose.replicas.ascend.yaml",
    ]
    if workers == 4:
        command += ["-f", "compose.replicas4.ascend.yaml"]
    result = subprocess.run(
        command + ["config", "--format", "json"],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    services = json.loads(result.stdout)["services"]
    proxy = services["paddleocr-vl-api"]
    assert proxy["image"].startswith("nginx:")
    assert not proxy.get("devices")
    assert not proxy.get("privileged")
    assert not proxy.get("command")
    assert len(proxy["depends_on"]) == workers
    template = next(
        Path(volume["source"])
        for volume in proxy["volumes"]
        if volume["target"] == "/etc/nginx/templates/default.conf.template"
    )
    nginx_config = template.read_text(encoding="utf-8")
    assert "client_max_body_size 256m;" in nginx_config
    assert "proxy_read_timeout 1200s;" in nginx_config
    assert services["api"]["environment"]["PDF_PARSER_ENDPOINT"] == "http://paddleocr-vl-api:8080"
    for index in range(1, workers + 1):
        worker = services[f"pipeline-{index}"]
        assert "paddleocr3.8-huawei-npu" in worker["image"]
        assert "CUDA_VISIBLE_DEVICES" not in worker["environment"]
        assert not worker.get("ports")
        assert worker["environment"]["ASCEND_RT_VISIBLE_DEVICES"] == "3"
        assert any(
            (device["source"] if isinstance(device, dict) else device.split(":")[0])
            == "/dev/davinci7"
            for device in worker["devices"]
        )
        assert "paddleocr-vlm-server" in worker["depends_on"]
    vlm_command = services["paddleocr-vlm-server"]["command"]
    assert vlm_command[vlm_command.index("--data-parallel-size") + 1] == "3"


def _colocated_config(**overrides: str) -> subprocess.CompletedProcess[str]:
    if not (bash := shutil.which("bash")):
        pytest.skip("Bash required for the deployment configuration script")
    return subprocess.run(
        [bash, "scripts/docker.sh", "config", "--format", "json"],
        cwd=ROOT,
        env=os.environ
        | {
            "CONTRACTLENS_PLATFORM": "ascend",
            "CONTRACTLENS_PIPELINE_MODE": "colocated",
            "CONTRACTLENS_PIPELINE_WORKERS": "2",
            "CONTRACTLENS_COLOCATED_NPU_IDS": "",
            "CONTRACTLENS_COLOCATED_PIPELINE_RT_IDS": "",
            "CONTRACTLENS_COLOCATED_VLM_RT_IDS": "",
            "VLM_DATA_PARALLEL_SIZE": "3",
            "VLM_DATA_PARALLEL_BACKEND": "ray",
            "VLM_NPU_IDS": "7,8,9",
        }
        | overrides,
        capture_output=True,
        text=True,
    )


@pytest.mark.parametrize(
    ("overrides", "device_ids", "pipeline_ids", "vlm_ids"),
    [
        ({}, "4,5,6,7", "4,5,6,7", "4,5,6,7"),
        (
            {
                "CONTRACTLENS_COLOCATED_NPU_IDS": "7,9,10,3",
                "CONTRACTLENS_COLOCATED_PIPELINE_RT_IDS": "0,0,0,0",
                "CONTRACTLENS_COLOCATED_VLM_RT_IDS": "3,11,1,0",
            },
            "7,9,10,3",
            "0,0,0,0",
            "0,1,3,11",
        ),
    ],
)
def test_resolved_ascend_colocated(overrides, device_ids, pipeline_ids, vlm_ids):
    if not shutil.which("docker"):
        pytest.skip("Docker Compose CLI required (no daemon needed)")
    result = _colocated_config(**overrides)
    assert result.returncode == 0, result.stderr
    services = json.loads(result.stdout)["services"]
    workers = {f"pipeline-{index}" for index in range(1, 5)}
    assert set(services) == workers | {"api", "paddleocr-vl-api", "paddleocr-vlm-server"}
    proxy = services["paddleocr-vl-api"]
    assert set(proxy["depends_on"]) == workers
    assert not proxy.get("devices")
    assert "server pipeline-3:8080" in proxy["environment"]["PIPELINE_EXTRA_UPSTREAMS"]
    assert "server pipeline-4:8080" in proxy["environment"]["PIPELINE_EXTRA_UPSTREAMS"]
    assert services["api"]["environment"]["PDF_PARSER_ENDPOINT"] == "http://paddleocr-vl-api:8080"
    for index, (physical_id, visible_id) in enumerate(
        zip(device_ids.split(","), pipeline_ids.split(","), strict=True), start=1
    ):
        worker = services[f"pipeline-{index}"]
        assert worker["environment"]["ASCEND_RT_VISIBLE_DEVICES"] == visible_id
        assert set(worker["depends_on"]) == {"paddleocr-vlm-server"}
        assert not worker.get("ports")
        mounted_devices = {
            device["source"] if isinstance(device, dict) else device.split(":")[0]
            for device in worker["devices"]
        }
        assert mounted_devices == {
            f"/dev/davinci{physical_id}",
            "/dev/davinci_manager",
            "/dev/devmm_svm",
            "/dev/hisi_hdc",
        }
    vlm = services["paddleocr-vlm-server"]
    assert vlm["environment"]["ASCEND_RT_VISIBLE_DEVICES"] == vlm_ids
    assert vlm["entrypoint"] == ["vllm"]
    assert vlm["command"][0] == "serve"
    assert not vlm.get("ports")
    for option, expected in {
        "--tensor-parallel-size": "1",
        "--data-parallel-size": "4",
        "--data-parallel-backend": "mp",
        "--api-server-count": "1",
    }.items():
        assert vlm["command"][vlm["command"].index(option) + 1] == expected


@pytest.mark.parametrize(
    ("variable", "value", "message"),
    [
        ("CONTRACTLENS_PLATFORM", "cuda", "requires Ascend"),
        ("CONTRACTLENS_COLOCATED_NPU_IDS", "4,5,6", "four comma-separated"),
        ("CONTRACTLENS_COLOCATED_NPU_IDS", "4,5,4,7", "distinct"),
        ("CONTRACTLENS_COLOCATED_PIPELINE_RT_IDS", "0,0,x,0", "four comma-separated"),
        ("CONTRACTLENS_COLOCATED_VLM_RT_IDS", "0,1,2,2", "distinct"),
    ],
)
def test_invalid_ascend_colocated_config(variable, value, message):
    result = _colocated_config(**{variable: value})
    assert result.returncode == 2
    assert message in result.stderr


def _run_docker_helper_stub(
    tmp_path: Path,
    action: str,
    *,
    files: dict[str, str | bytes] | None = None,
    env: dict[str, str] | None = None,
    extra_args: tuple[str, ...] = (),
) -> subprocess.CompletedProcess[str]:
    if not (bash := shutil.which("bash")):
        pytest.skip("Bash required for the deployment configuration script")

    scripts_dir = tmp_path / "scripts"
    scripts_dir.mkdir(parents=True, exist_ok=True)
    helper_path = scripts_dir / "docker.sh"
    shutil.copy2(ROOT / "scripts" / "docker.sh", helper_path)

    for rel_path, content in (files or {}).items():
        target = tmp_path / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            target.write_bytes(content)
        else:
            target.write_text(content, encoding="utf-8")

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    stub_docker = bin_dir / "docker"
    stub_docker.write_text(
        "#!/usr/bin/env bash\n"
        'if [[ "${1:-}" == "compose" && "${2:-}" == "version" ]]; then\n'
        "  exit 0\n"
        "fi\n"
        'printf "%s\\n" "$@"\n',
        encoding="utf-8",
    )
    stub_docker.chmod(0o755)

    clean_env = {k: v for k, v in os.environ.items() if not k.startswith("CONTRACTLENS_")}
    clean_env["PATH"] = f"{bin_dir}:{clean_env.get('PATH', '')}"
    if env:
        clean_env.update(env)

    return subprocess.run(
        [bash, str(helper_path), action, *extra_args],
        cwd=tmp_path,
        env=clean_env,
        capture_output=True,
        text=True,
    )


def _compose_files_from_stub(stdout: str) -> list[str]:
    lines = stdout.splitlines()
    return [Path(lines[i + 1]).name for i, tok in enumerate(lines) if tok == "-f"]


def _env_file_from_stub(stdout: str) -> str | None:
    lines = stdout.splitlines()
    for i, tok in enumerate(lines):
        if tok == "--env-file" and i + 1 < len(lines):
            return lines[i + 1]
    return None


@pytest.mark.parametrize(
    ("env", "expected_files"),
    [
        ({}, ["compose.yaml"]),
        (
            {"CONTRACTLENS_PLATFORM": "ascend", "CONTRACTLENS_PIPELINE_MODE": "single"},
            ["compose.ascend.yaml"],
        ),
        (
            {"CONTRACTLENS_PLATFORM": "ascend", "CONTRACTLENS_PIPELINE_MODE": "replicas"},
            ["compose.ascend.yaml", "compose.replicas.ascend.yaml"],
        ),
        (
            {"CONTRACTLENS_PLATFORM": "ascend", "CONTRACTLENS_PIPELINE_MODE": "colocated"},
            [
                "compose.ascend.yaml",
                "compose.replicas.ascend.yaml",
                "compose.replicas4.ascend.yaml",
                "compose.colocated.ascend.yaml",
            ],
        ),
    ],
)
def test_docker_helper_down_always_passes_remove_orphans(tmp_path: Path, env, expected_files):
    result = _run_docker_helper_stub(tmp_path, "down", env=env)
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert lines[0] == "compose"
    assert _compose_files_from_stub(result.stdout) == expected_files
    assert lines[-2:] == ["down", "--remove-orphans"]


def test_docker_helper_reads_platform_from_dotenv_and_dotenv_ascend(tmp_path: Path):
    # .env with ascend + colocated (no .env.ascend)
    case1_dir = tmp_path / "case1"
    res1 = _run_docker_helper_stub(
        case1_dir,
        "down",
        files={".env": "CONTRACTLENS_PLATFORM=ascend\nCONTRACTLENS_PIPELINE_MODE=colocated\n"},
    )
    assert res1.returncode == 0, res1.stderr
    assert _compose_files_from_stub(res1.stdout) == [
        "compose.ascend.yaml",
        "compose.replicas.ascend.yaml",
        "compose.replicas4.ascend.yaml",
        "compose.colocated.ascend.yaml",
    ]
    assert _env_file_from_stub(res1.stdout) == str(case1_dir / ".env")
    assert res1.stdout.splitlines()[-2:] == ["down", "--remove-orphans"]

    # .env.ascend with ascend + colocated (when .env is absent)
    case2_dir = tmp_path / "case2"
    res2 = _run_docker_helper_stub(
        case2_dir,
        "down",
        files={
            ".env.ascend": "CONTRACTLENS_PLATFORM=ascend\nCONTRACTLENS_PIPELINE_MODE=colocated\n"
        },
    )
    assert res2.returncode == 0, res2.stderr
    assert _compose_files_from_stub(res2.stdout) == [
        "compose.ascend.yaml",
        "compose.replicas.ascend.yaml",
        "compose.replicas4.ascend.yaml",
        "compose.colocated.ascend.yaml",
    ]
    assert _env_file_from_stub(res2.stdout) == str(case2_dir / ".env.ascend")
    assert res2.stdout.splitlines()[-2:] == ["down", "--remove-orphans"]

    # .env with cuda takes precedence over .env.ascend
    case3_dir = tmp_path / "case3"
    res3 = _run_docker_helper_stub(
        case3_dir,
        "down",
        files={
            ".env": "CONTRACTLENS_PLATFORM=cuda\n",
            ".env.ascend": "CONTRACTLENS_PLATFORM=ascend\nCONTRACTLENS_PIPELINE_MODE=colocated\n",
        },
    )
    assert res3.returncode == 0, res3.stderr
    assert _compose_files_from_stub(res3.stdout) == ["compose.yaml"]
    assert _env_file_from_stub(res3.stdout) == str(case3_dir / ".env")

    # CRLF line endings in .env.ascend
    case4_dir = tmp_path / "case4"
    res4 = _run_docker_helper_stub(
        case4_dir,
        "up",
        files={
            ".env.ascend": (
                b"CONTRACTLENS_PLATFORM=ascend\r\nCONTRACTLENS_PIPELINE_MODE=colocated\r\n"
            )
        },
    )
    assert res4.returncode == 0, res4.stderr
    assert _compose_files_from_stub(res4.stdout) == [
        "compose.ascend.yaml",
        "compose.replicas.ascend.yaml",
        "compose.replicas4.ascend.yaml",
        "compose.colocated.ascend.yaml",
    ]
    assert _env_file_from_stub(res4.stdout) == str(case4_dir / ".env.ascend")


def test_docker_helper_shell_env_and_explicit_env_file_precedence(tmp_path: Path):
    # Shell CONTRACTLENS_PLATFORM=cuda overrides .env ascend+colocated
    case1_dir = tmp_path / "case1"
    res1 = _run_docker_helper_stub(
        case1_dir,
        "down",
        files={".env": "CONTRACTLENS_PLATFORM=ascend\nCONTRACTLENS_PIPELINE_MODE=colocated\n"},
        env={"CONTRACTLENS_PLATFORM": "cuda"},
    )
    assert res1.returncode == 0, res1.stderr
    assert _compose_files_from_stub(res1.stdout) == ["compose.yaml"]
    assert _env_file_from_stub(res1.stdout) == str(case1_dir / ".env")

    # Explicit CONTRACTLENS_ENV_FILE selects ascend
    case2_dir = tmp_path / "case2"
    custom_env = case2_dir / "custom.env"
    res2 = _run_docker_helper_stub(
        case2_dir,
        "down",
        files={"custom.env": "CONTRACTLENS_PLATFORM=ascend\nCONTRACTLENS_PIPELINE_MODE=replicas\n"},
        env={"CONTRACTLENS_ENV_FILE": str(custom_env)},
    )
    assert res2.returncode == 0, res2.stderr
    assert _compose_files_from_stub(res2.stdout) == [
        "compose.ascend.yaml",
        "compose.replicas.ascend.yaml",
    ]
    assert _env_file_from_stub(res2.stdout) == str(custom_env)

    # Invalid platform in .env fails fast
    case3_dir = tmp_path / "case3"
    res3 = _run_docker_helper_stub(
        case3_dir,
        "config",
        files={".env": "CONTRACTLENS_PLATFORM=rocm\n"},
    )
    assert res3.returncode == 2
    assert "CONTRACTLENS_PLATFORM must be cuda or ascend" in res3.stderr
