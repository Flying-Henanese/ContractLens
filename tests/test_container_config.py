import json
import shutil
from pathlib import Path
from tomllib import loads

import pytest

from pdf_parser.config import Settings

ROOT = Path(__file__).resolve().parents[1]


def test_page_ocr_configuration_and_pdfium_wheels_cover_both_gateways():
    for filename, compose, env in (
        ("Dockerfile", "compose.cuda.yaml", ".env.template"),
        ("Dockerfile.ascend", "compose.ascend.yaml", ".env.ascend.template"),
    ):
        assert "COPY pyproject.toml uv.lock ./" in (ROOT / filename).read_text()
        compose_text = (ROOT / compose).read_text()
        env_text = (ROOT / env).read_text()
        for field_name, field in Settings.model_fields.items():
            if field_name.startswith("page_ocr_"):
                name = f"PDF_PARSER_{field_name.upper()}"
                default = (
                    format(field.default, "g")
                    if isinstance(field.default, float)
                    else str(field.default).lower()
                )
                assert f"{name}: ${{{name}:-{default}}}" in compose_text
                assert f"{name}={default}" in env_text

    project = loads((ROOT / "pyproject.toml").read_text())
    assert any(dep.startswith("pypdfium2>=") for dep in project["project"]["dependencies"])
    lock = loads((ROOT / "uv.lock").read_text())
    pdfium = next(package for package in lock["package"] if package["name"] == "pypdfium2")
    for arch in ("x86_64", "aarch64"):
        assert any(f"manylinux2014_{arch}.whl" in wheel["url"] for wheel in pdfium["wheels"])


def test_dockerfile_separates_cuda_build_and_runtime_stages():
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")

    assert "nvidia/cuda:${CUDA_VERSION}-devel-ubuntu${UBUNTU_VERSION} AS builder" in dockerfile
    assert "nvidia/cuda:${CUDA_VERSION}-runtime-ubuntu${UBUNTU_VERSION} AS runtime" in dockerfile
    assert dockerfile.index(" AS builder") < dockerfile.index(" AS runtime")
    runtime = dockerfile.split(" AS runtime", maxsplit=1)[1]
    assert "COPY --from=builder" in runtime
    assert "COPY --from=uv" not in runtime
    assert "USER 10001:10001" in runtime
    assert "HEALTHCHECK" in runtime
    assert "http://127.0.0.1:8888/openapi.json" in runtime
    assert 'ENTRYPOINT ["pdf-parser-api"]' in runtime


def test_ascend_dockerfile_is_multi_arch_and_separates_build_from_runtime():
    dockerfile = (ROOT / "Dockerfile.ascend").read_text(encoding="utf-8")

    assert "ARG ASCEND_BASE_IMAGE=ubuntu:22.04" in dockerfile
    assert "FROM ${ASCEND_BASE_IMAGE} AS builder" in dockerfile
    assert "FROM ${ASCEND_BASE_IMAGE} AS runtime" in dockerfile
    assert dockerfile.index(" AS builder") < dockerfile.index(" AS runtime")
    runtime = dockerfile.split(" AS runtime", maxsplit=1)[1]
    assert "COPY --from=builder" in runtime
    assert "COPY --from=uv" not in runtime
    assert "USER 10001:10001" in runtime
    assert "HEALTHCHECK" in runtime
    assert "http://127.0.0.1:8888/openapi.json" in runtime
    assert 'ENTRYPOINT ["pdf-parser-api"]' in runtime


def test_unified_cuda_compose_starts_gateway_and_inference_stack_together():
    compose = (ROOT / "compose.cuda.yaml").read_text(encoding="utf-8")
    pipeline = (ROOT / "compose.pipeline.yaml").read_text(encoding="utf-8")

    assert "dockerfile: ${PDF_PARSER_DOCKERFILE:-Dockerfile}" in compose
    assert 'CUDA_VERSION: "12.2.2"' in compose
    assert '"${PDF_PARSER_PORT:-8888}:8888"' in compose
    assert "platform:" not in compose
    assert "read_only: true" in compose
    assert "PYTHONPATH: /app/src" in compose
    assert "- --reload" in compose
    assert "- --reload-dir" in compose
    assert "- /app/src" in compose
    assert "source: ./src" in compose
    assert "target: /app/src" in compose
    assert "paddleocr-vlm-server:" in compose
    assert "paddleocr-vl-api:" in compose
    assert "http://paddleocr-vl-api:8080" in compose
    assert "PDF_PARSER_ENDPOINT: http://paddleocr-vl-api:8080" in compose
    assert "PDF_PARSER_DOCKER_ENDPOINT" not in compose
    assert "paddleocr-vl-api:" in compose.split("depends_on:", maxsplit=1)[1]
    assert "./paddleocr-server:/opt/paddleocr-server:ro" in compose
    assert "file: compose.pipeline.yaml" in compose
    assert "service: cuda-pipeline" in compose
    assert "./paddleocr-server:/opt/paddleocr-server:ro" in pipeline
    assert "/opt/paddleocr-server/docker/vlm-entrypoint.sh" in compose


def test_cuda_single_loads_project_name_devices_and_ports_from_dotenv(compose_config, tmp_path):
    for filename in ("compose.cuda.yaml", "compose.pipeline.yaml"):
        shutil.copy(ROOT / filename, tmp_path)
    (tmp_path / ".env").write_text(
        "COMPOSE_FILE=compose.cuda.yaml\n"
        "COMPOSE_PROJECT_NAME=contractlens-test\n"
        "PIPELINE_GPU_ID=8\n"
        "VLM_GPU_IDS=2,5,9\n"
        "VLM_DATA_PARALLEL_SIZE=3\n"
        "VLM_GPU_MEMORY_UTILIZATION=0.45\n"
        "API_PORT=18880\n",
        encoding="utf-8",
    )
    result = compose_config(cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    project = json.loads(result.stdout)
    assert project["name"] == "contractlens-test"
    services = project["services"]
    assert set(services) == {"api", "paddleocr-vl-api", "paddleocr-vlm-server"}
    assert set(services["api"]["depends_on"]) == {"paddleocr-vl-api"}
    pipeline = services["paddleocr-vl-api"]
    assert set(pipeline["depends_on"]) == {"paddleocr-vlm-server"}
    assert pipeline["environment"]["CUDA_VISIBLE_DEVICES"] == "8"
    assert pipeline["ports"][0]["published"] == "18880"
    vlm = services["paddleocr-vlm-server"]["environment"]
    assert vlm["CUDA_VISIBLE_DEVICES"] == "2,5,9"
    assert vlm["VLM_DATA_PARALLEL_SIZE"] == "3"
    assert vlm["VLM_GPU_MEMORY_UTILIZATION"] == "0.45"


@pytest.mark.parametrize(
    ("overrides", "gpu_ids", "memory_budget"),
    [
        ({}, ["0", "1", "2", "3"], "0.35"),
        (
            {
                "CONTRACTLENS_COLOCATED_DEVICE_1": "7",
                "CONTRACTLENS_COLOCATED_DEVICE_2": "2",
                "CONTRACTLENS_COLOCATED_DEVICE_3": "10",
                "CONTRACTLENS_COLOCATED_DEVICE_4": "5",
                "COLOCATED_VLM_GPU_MEMORY_UTILIZATION": "0.4",
                "VLM_GPU_IDS": "8,9",
                "VLM_DATA_PARALLEL_SIZE": "2",
                "VLM_DATA_PARALLEL_BACKEND": "ray",
            },
            ["7", "2", "10", "5"],
            "0.4",
        ),
    ],
)
def test_cuda_colocated_reserves_the_same_four_gpus_for_workers_and_vllm(
    compose_config, overrides, gpu_ids, memory_budget
):
    result = compose_config("--env-file", ".env.template", overrides=overrides)
    assert result.returncode == 0, result.stderr
    services = json.loads(result.stdout)["services"]
    workers = {f"pipeline-{index}": device for index, device in enumerate(gpu_ids, start=1)}
    assert set(services) == set(workers) | {"api", "paddleocr-vl-api", "paddleocr-vlm-server"}
    assert services["api"]["environment"]["PDF_PARSER_ENDPOINT"] == "http://paddleocr-vl-api:8080"
    assert services["api"]["environment"]["PDF_PARSER_VLM_MODEL"] == "PaddleOCR-VL-1.8-0.9B"
    proxy = services["paddleocr-vl-api"]
    assert proxy["image"].startswith("nginx:")
    assert "deploy" not in proxy
    assert set(proxy["depends_on"]) == set(workers)
    assert proxy["ports"][0]["published"] == "8880"
    assert "server pipeline-4:8080" in proxy["environment"]["PIPELINE_EXTRA_UPSTREAMS"]

    for name, gpu_id in workers.items():
        worker = services[name]
        assert worker["image"].endswith(":paddleocr3.8-nvidia-gpu")
        assert not worker.get("ports")
        assert set(worker["depends_on"]) == {"paddleocr-vlm-server"}
        assert worker["environment"]["CUDA_VISIBLE_DEVICES"] == "0"
        assert worker["deploy"]["resources"]["reservations"]["devices"] == [
            {"driver": "nvidia", "device_ids": [gpu_id], "capabilities": ["gpu"]}
        ]

    vlm = services["paddleocr-vlm-server"]
    assert vlm["image"].endswith(":paddleocr3.8-nvidia-gpu-vllm0.19.0")
    assert vlm["environment"]["VLM_MODEL"] == "PaddleOCR-VL-1.8-0.9B"
    assert vlm["environment"]["CUDA_VISIBLE_DEVICES"] == "0,1,2,3"
    assert vlm["environment"]["VLM_DATA_PARALLEL_SIZE"] == "4"
    assert vlm["environment"]["VLM_DATA_PARALLEL_BACKEND"] == "mp"
    assert vlm["environment"]["VLM_GPU_MEMORY_UTILIZATION"] == memory_budget
    assert vlm["deploy"]["resources"]["reservations"]["devices"] == [
        {"driver": "nvidia", "device_ids": gpu_ids, "capabilities": ["gpu"]}
    ]


def test_unified_ascend_compose_keeps_gateway_and_inference_in_one_lifecycle():
    compose = (ROOT / "compose.ascend.yaml").read_text(encoding="utf-8")

    assert "api:" in compose
    assert "paddleocr-vlm-server:" in compose
    assert "paddleocr-vl-api:" in compose
    assert "http://paddleocr-vl-api:8080" in compose
    assert "PDF_PARSER_ENDPOINT: http://paddleocr-vl-api:8080" in compose
    assert "PDF_PARSER_DOCKER_ENDPOINT" not in compose
    assert "ASCEND_RT_VISIBLE_DEVICES" in compose
    assert "./paddleocr-server:/opt/paddleocr-server:ro" in compose
    assert compose.count("./paddleocr-server:/opt/paddleocr-server:ro") == 2
    assert "/models/PaddleOCR-VL" in compose
    assert "vlm-entrypoint-ascend.sh" not in compose
    assert "ASCEND_VLM_IMAGE_TAG" not in compose
    assert "${VLM_NPU_IDS:-4,5,6}" in compose
    assert "${VLM_DATA_PARALLEL_SIZE:-3}" in compose
    assert "${VLM_GPU_MEMORY_UTILIZATION:-0.3}" in compose
    assert "${PIPELINE_NPU_ID:-7}" in compose


def test_ascend_environment_template_preserves_inference_defaults():
    env_template = (ROOT / ".env.ascend.template").read_text(encoding="utf-8")
    cuda_env_template = (ROOT / ".env.template").read_text(encoding="utf-8")

    assert "COMPOSE_FILE=compose.cuda.yaml:compose.colocated.cuda.yaml" in cuda_env_template
    assert "VLM_MODEL=PaddleOCR-VL-1.8-0.9B" in cuda_env_template
    assert "PDF_PARSER_VLM_MODEL=PaddleOCR-VL-1.8-0.9B" in cuda_env_template
    assert "API_IMAGE_TAG=paddleocr3.8-nvidia-gpu" in cuda_env_template
    assert "VLM_IMAGE_TAG=paddleocr3.8-nvidia-gpu-vllm0.19.0" in cuda_env_template
    assert "COMPOSE_FILE=compose.ascend.yaml:" in env_template
    assert "VLM_MODEL=PaddleOCR-VL-1.8-0.9B" in env_template
    assert "PDF_PARSER_VLM_MODEL=PaddleOCR-VL-1.8-0.9B" in env_template
    assert "ASCEND_API_IMAGE_TAG=paddleocr3.8-huawei-npu" in env_template
    assert "PIPELINE_SUBGRAPH_CONCURRENCY" not in env_template
    assert "ASCEND_VLM_IMAGE_TAG" not in env_template
    assert "PIPELINE_NPU_ID=7" in env_template
    assert "VLM_NPU_IDS=4,5,6" in env_template
    assert "VLM_DATA_PARALLEL_SIZE=3" in env_template
    assert "VLM_GPU_MEMORY_UTILIZATION=0.3" in env_template


def test_docker_build_context_excludes_user_data_and_local_environment():
    dockerignore = (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()

    assert ".env" in dockerignore
    assert "resources" in dockerignore
    assert "output" in dockerignore
    assert ".venv" in dockerignore
    assert "paddleocr-server" in dockerignore


def test_no_implicit_compose_file_without_selection(compose_config, tmp_path):
    defaults = ("compose.yaml", "compose.yml", "docker-compose.yaml", "docker-compose.yml")
    assert not any((ROOT / filename).is_file() for filename in defaults)
    if any((parent / filename).is_file() for parent in ROOT.parents for filename in defaults):
        pytest.skip("Compose searches ancestor directories for a default file")
    empty_env = tmp_path / "empty.env"
    empty_env.touch()
    result = compose_config("--env-file", str(empty_env))
    assert result.returncode != 0
    assert "no configuration file provided" in result.stderr


@pytest.mark.parametrize(
    ("template", "setting"),
    [(".env.template", f"CONTRACTLENS_COLOCATED_DEVICE_{index}") for index in range(1, 5)]
    + [
        (".env.ascend.template", f"CONTRACTLENS_COLOCATED_{setting}_{index}")
        for setting in ("DEVICE", "WORKER_RT")
        for index in range(1, 5)
    ]
    + [(".env.ascend.template", "CONTRACTLENS_COLOCATED_VLM_RT_IDS")],
)
def test_colocation_requires_explicit_device_settings(compose_config, tmp_path, template, setting):
    env = tmp_path / "missing.env"
    env.write_text(
        "\n".join(
            line
            for line in (ROOT / template).read_text().splitlines()
            if not line.startswith(f"{setting}=")
        )
        + "\n",
        encoding="utf-8",
    )
    result = compose_config("--env-file", str(env))
    assert result.returncode != 0
    assert f"Set {setting} in .env" in result.stderr


def test_imported_inference_module_defers_production_lifecycle_to_root():
    agent_instructions = (ROOT / "paddleocr-server" / "AGENTS.md").read_text(encoding="utf-8")
    ascend_guide = (ROOT / "paddleocr-server" / "ASCEND.md").read_text(encoding="utf-8")
    cuda_reference = (ROOT / "paddleocr-server" / "compose.yaml").read_text(encoding="utf-8")

    assert "docker compose" in agent_instructions
    assert "COMPOSE_FILE=compose.ascend.yaml" in ascend_guide
    assert (
        "The root Ascend stack has passed static Compose and shell checks only."
        in agent_instructions
    )
    assert "尚未在昇腾主机验证" in ascend_guide
    assert "设备编号 `4,5,6,7` 可用" in ascend_guide
    assert "`pyproject.toml`、`uv.lock`、Dockerfile" in ascend_guide
    assert "ContractLens production must use the root" in cuda_reference
    assert not (ROOT / "paddleocr-server" / "compose.ascend.yaml").exists()
    assert not (ROOT / "paddleocr-server" / "docker" / "vlm-entrypoint-ascend.sh").exists()
    assert not (ROOT / "paddleocr-server" / ".env.ascend.example").exists()
    assert not (
        ROOT / "paddleocr-server" / "docker" / "pipeline-replicas-entrypoint-ascend.sh"
    ).exists()
