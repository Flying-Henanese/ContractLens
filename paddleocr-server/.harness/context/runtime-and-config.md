# Runtime And Configuration

## Scope and authority

This directory documents the imported inference module. ContractLens production
configuration is authoritative at the repository root in `compose.cuda.yaml`,
`compose.ascend.yaml`, their overlays, `.env.template`, and `.env.ascend.template`.
The local `compose.yaml` is a historical CUDA
inference-only reference and is not a deployment entry point.

## Supported production environments

### CUDA

- Linux, Docker Compose, NVIDIA drivers and NVIDIA Container Toolkit.
- `.env.template` selects `colocated` and supplies example host indices `0,1,2,3`.
  Each PaddleX worker gets one GPU specified by `CONTRACTLENS_COLOCATED_DEVICE_{1..4}`
  and addresses it as `gpu:0`. The shared vLLM service reserves the four host GPUs
  and sees them as `0,1,2,3`, with DP4 and the `mp` backend.
  `COLOCATED_VLM_GPU_MEMORY_UTILIZATION` sets the per-rank CUDA memory budget.
- CUDA `single` defaults to Pipeline GPU `4` and VLM GPUs `5,6` (DP `2`).
  `docker/vlm-entrypoint.sh` checks the visible-device count and generates
  a temporary configuration from `vllm_config.yaml` for `paddleocr genai_server`.

### Huawei Ascend

- Linux, Docker Compose, Ascend 910B with compatible driver, firmware and
  container runtime.
- The host must provide the Ascend driver, `npu-smi`, DCMI mount paths, and local
  model files under `/data1/models/PaddlePaddle/PaddleOCR-VL`. Compose mounts that
  model directory read-only at `/models/PaddleOCR-VL`.
- The base Compose runs both inference services with `privileged: true`. The
  Pipeline sets `ASCEND_RT_VISIBLE_DEVICES` from `PIPELINE_NPU_ID` (default `7`).
  vLLM sets it from `VLM_NPU_IDS` (default `4,5,6`), with DP `3` and HBM-use parameter `0.3`.
- Ascend vLLM uses `quay.io/ascend/vllm-ascend:v0.30.0rc2` and starts `vllm serve`
  directly. Compose supplies the model path and serving flags. The effective
  image is set by `image:` in the root Ascend Compose.
- Replica workers default to `ASCEND_PRIVILEGED=false`. Their device mount uses
  `/dev/davinci${PIPELINE_NPU_ID:-7}` while their `ASCEND_RT_VISIBLE_DEVICES` is fixed
  at `3`. Check which physical device the target runtime exposes before enabling
  replicas. Changing `PIPELINE_NPU_ID` changes the worker mount only.
- `colocated` mode uses four replica workers with a separate physical NPU per
  worker and uses those same cards for one vLLM API Server with DP4.
  The overlay uses `mp` and takes the per-rank HBM budget from
  `COLOCATED_VLM_GPU_MEMORY_UTILIZATION`. Set each worker's physical and runtime
  IDs and supply four distinct CANN IDs in ascending numerical order in
  `CONTRACTLENS_COLOCATED_VLM_RT_IDS`.

## Configuration layering

1. Use the root `.env` to set `COMPOSE_FILE` and deployment parameters. Both
   templates select four-card colocation and can be previewed with `--env-file`.
   Exported shell values take precedence over file values. For the complete file
   combinations, see the [root deployment guide](../../../docs/container-deployment.md#compose-configuration).
2. Root Compose manages the gateway, Pipeline, and VLM in one lifecycle. The
   gateway calls `http://paddleocr-vl-api:8080`; this service runs Nginx when
   `colocated` or Ascend `replicas` mode is selected.
3. Root Compose mounts this directory read-only at `/opt/paddleocr-server` in
   the inference containers. PaddleX reads its Pipeline YAML there, and the CUDA
   VLM entrypoint reads its configuration template there.
4. `PaddleOCR-VL-1.8.yaml` configures Pipeline behavior and reaches vLLM at
   `http://paddleocr-vlm-server:8118/v1`.

`VLM_NPU_IDS` or `VLM_GPU_IDS` must contain exactly
`VLM_DATA_PARALLEL_SIZE` devices in split modes. Assign Pipeline and vLLM to separate
physical devices in `single` and Ascend `replicas` modes. Colocated placement uses
four distinct physical IDs. Ascend also requires four
distinct shared vLLM runtime IDs. Per-worker runtime IDs can repeat across isolated
containers, for example `0,0,0,0`. Verify the physical correspondence on the host.

## Operational entry

From the repository root:

```bash
docker compose config --quiet
docker compose up -d --remove-orphans
docker compose ps
```

Build only when the gateway image inputs (`pyproject.toml`, `uv.lock`, Dockerfile,
or build arguments) change. Changes to this module's mounted entrypoint or Pipeline
configuration require the affected inference service to restart or be recreated;
they do not require an image rebuild.

## Verification limit

Static Compose parsing does not prove image availability, NPU drivers, mounted-device
compatibility, entrypoint execution, health checks, or parsing behavior. Record image
digests, device state, health endpoints, and a real parse result on each target platform.
See [remote observations](../../../.harness/operations/remote-state.md) for completed checks.
