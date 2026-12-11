"""Validate the resolved Ascend topology without a Docker daemon or NPU."""

import json
from pathlib import Path

import pytest

EXPECTED_ASCEND_PIPELINE_COMMAND = [
    "paddlex",
    "--serve",
    "--pipeline",
    "/opt/paddleocr-server/PaddleOCR-VL-1.8.yaml",
    "--device",
    "npu:0",
    "--host",
    "0.0.0.0",
    "--port",
    "8080",
]


@pytest.mark.parametrize("workers", [0, 2, 4])
def test_resolved_ascend_split_topology(compose_config, workers):
    options = ["--env-file", ".env.ascend.template", "-f", "compose.ascend.yaml"]
    if workers:
        options += ["-f", "compose.replicas.ascend.yaml"]
    if workers == 4:
        options += ["-f", "compose.replicas4.ascend.yaml"]

    result = compose_config(
        *options,
        overrides={
            "VLM_NPU_IDS": "1,2",
            "VLM_DATA_PARALLEL_SIZE": "2",
            "VLM_DATA_PARALLEL_BACKEND": "ray",
            "VLM_GPU_MEMORY_UTILIZATION": "0.42",
            "COLOCATED_VLM_GPU_MEMORY_UTILIZATION": "0.9",
        },
    )
    assert result.returncode == 0, result.stderr
    services = json.loads(result.stdout)["services"]
    worker_names = {f"pipeline-{index}" for index in range(1, workers + 1)}
    assert set(services) == worker_names | {"api", "paddleocr-vl-api", "paddleocr-vlm-server"}
    assert services["api"]["environment"]["PDF_PARSER_ENDPOINT"] == "http://paddleocr-vl-api:8080"
    assert services["api"]["environment"]["PDF_PARSER_VLM_MODEL"] == "PaddleOCR-VL-1.8-0.9B"

    vlm = services["paddleocr-vlm-server"]
    assert vlm["environment"]["ASCEND_RT_VISIBLE_DEVICES"] == "1,2"
    argv = vlm["entrypoint"] + vlm["command"]
    assert argv[:3] == ["vllm", "serve", "/models/PaddleOCR-VL"]
    assert argv[argv.index("--served-model-name") + 1] == "PaddleOCR-VL-1.8-0.9B"
    assert argv[argv.index("--data-parallel-size") + 1] == "2"
    assert argv[argv.index("--data-parallel-backend") + 1] == "ray"
    assert argv[argv.index("--gpu-memory-utilization") + 1] == "0.42"

    pipeline = services["paddleocr-vl-api"]
    if not workers:
        assert pipeline["image"].endswith(":paddleocr3.8-huawei-npu")
        assert pipeline["environment"]["ASCEND_RT_VISIBLE_DEVICES"] == "7"
        assert set(pipeline["depends_on"]) == {"paddleocr-vlm-server"}
        assert pipeline["ports"][0]["published"] == "8880"
        return

    assert pipeline["image"].startswith("nginx:")
    assert not pipeline.get("devices")
    assert not pipeline.get("privileged")
    assert not pipeline.get("command")
    assert set(pipeline["depends_on"]) == worker_names
    template = next(
        Path(volume["source"])
        for volume in pipeline["volumes"]
        if volume["target"] == "/etc/nginx/templates/default.conf.template"
    )
    nginx_config = template.read_text(encoding="utf-8")
    assert "client_max_body_size 256m;" in nginx_config
    assert "proxy_read_timeout 1200s;" in nginx_config
    for name in worker_names:
        worker = services[name]
        assert worker["image"].endswith(":paddleocr3.8-huawei-npu")
        assert worker["command"] == EXPECTED_ASCEND_PIPELINE_COMMAND
        assert "PIPELINE_SUBGRAPH_CONCURRENCY" not in worker["environment"]
        assert "CUDA_VISIBLE_DEVICES" not in worker["environment"]
        assert not worker.get("ports")
        assert worker["environment"]["ASCEND_RT_VISIBLE_DEVICES"] == "3"
        assert "/dev/davinci7" in _device_sources(worker)
        assert "paddleocr-vlm-server" in worker["depends_on"]


def _device_sources(service):
    return {
        device["source"] if isinstance(device, dict) else device.split(":")[0]
        for device in service["devices"]
    }


@pytest.mark.parametrize(
    ("overrides", "device_ids", "worker_rt_ids", "vlm_rt_ids", "memory_budget"),
    [
        ({}, ["4", "5", "6", "7"], ["4", "5", "6", "7"], "4,5,6,7", "0.3"),
        (
            {
                "CONTRACTLENS_COLOCATED_DEVICE_1": "7",
                "CONTRACTLENS_COLOCATED_DEVICE_2": "9",
                "CONTRACTLENS_COLOCATED_DEVICE_3": "10",
                "CONTRACTLENS_COLOCATED_DEVICE_4": "3",
                "CONTRACTLENS_COLOCATED_WORKER_RT_1": "0",
                "CONTRACTLENS_COLOCATED_WORKER_RT_2": "0",
                "CONTRACTLENS_COLOCATED_WORKER_RT_3": "0",
                "CONTRACTLENS_COLOCATED_WORKER_RT_4": "0",
                "CONTRACTLENS_COLOCATED_VLM_RT_IDS": "0,1,3,11",
                "COLOCATED_VLM_GPU_MEMORY_UTILIZATION": "0.36",
                "VLM_GPU_MEMORY_UTILIZATION": "0.8",
                "VLM_DATA_PARALLEL_SIZE": "3",
                "VLM_DATA_PARALLEL_BACKEND": "ray",
                "VLM_NPU_IDS": "7,8,9",
            },
            ["7", "9", "10", "3"],
            ["0", "0", "0", "0"],
            "0,1,3,11",
            "0.36",
        ),
    ],
)
def test_resolved_ascend_colocated(
    compose_config, overrides, device_ids, worker_rt_ids, vlm_rt_ids, memory_budget
):
    result = compose_config("--env-file", ".env.ascend.template", overrides=overrides)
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
    assert services["api"]["environment"]["PDF_PARSER_VLM_MODEL"] == "PaddleOCR-VL-1.8-0.9B"
    for index, (physical_id, visible_id) in enumerate(
        zip(device_ids, worker_rt_ids, strict=True), start=1
    ):
        worker = services[f"pipeline-{index}"]
        assert worker["image"].endswith(":paddleocr3.8-huawei-npu")
        assert worker["command"] == EXPECTED_ASCEND_PIPELINE_COMMAND
        assert "PIPELINE_SUBGRAPH_CONCURRENCY" not in worker["environment"]
        assert worker["environment"]["ASCEND_RT_VISIBLE_DEVICES"] == visible_id
        assert set(worker["depends_on"]) == {"paddleocr-vlm-server"}
        assert not worker.get("ports")
        assert _device_sources(worker) == {
            f"/dev/davinci{physical_id}",
            "/dev/davinci_manager",
            "/dev/devmm_svm",
            "/dev/hisi_hdc",
        }
    vlm = services["paddleocr-vlm-server"]
    assert vlm["environment"]["ASCEND_RT_VISIBLE_DEVICES"] == vlm_rt_ids
    assert not vlm.get("ports")
    argv = vlm["entrypoint"] + vlm["command"]
    assert argv[:3] == ["vllm", "serve", "/models/PaddleOCR-VL"]
    for option, expected in {
        "--served-model-name": "PaddleOCR-VL-1.8-0.9B",
        "--tensor-parallel-size": "1",
        "--data-parallel-size": "4",
        "--data-parallel-backend": "mp",
        "--gpu-memory-utilization": memory_budget,
        "--api-server-count": "1",
    }.items():
        assert argv.count(option) == 1
        assert argv[argv.index(option) + 1] == expected
