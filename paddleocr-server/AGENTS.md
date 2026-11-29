# Imported PaddleOCR Inference Module

## Scope and production boundary

`paddleocr-server/` is the imported PaddleOCR-VL inference module inside the
ContractLens monorepo. It owns PaddleX Pipeline, vLLM, CUDA/Ascend device and
model configuration; it does not own the public document API or the production
deployment lifecycle.

For ContractLens production, the only supported lifecycle entry is the repository
root:

```bash
CONTRACTLENS_PLATFORM={cuda|ascend} bash scripts/docker.sh <config|build|up|ps|logs|restart|down>
```

The default root Compose topology runs three services:

```text
api -> paddleocr-vl-api -> paddleocr-vlm-server
```

Ascend `replicas` mode runs Nginx as `paddleocr-vl-api` and adds two or four
Pipeline workers sharing one NPU; Ascend `colocated` mode (the default in
`../.env.ascend.template`) runs four Pipeline workers paired 1:1 with four vLLM
DP ranks across four NPUs. For Ascend, `scripts/docker.sh` reads topology settings
from `../.env.ascend` (when not overridden by non-empty shell env vars) and manages
the selected topology.

The local `compose*.yaml` files and `start_vl.sh` remain imported inference-only
references. They may help inspect the original hardware configuration, but must not
be used to deploy ContractLens or manage its production containers: they omit the
gateway and can conflict with the root Compose service names and ports.

## Verification status

- The root CUDA stack completed a 2026-09-11 startup, health, and real-parse smoke
  validation; see `../.harness/operations/remote-state.md`.
- The root Ascend stack has passed static Compose and shell checks only. Its image
  compatibility, driver mounts, startup, health checks, and real parsing have not
  been verified on an Ascend host.
- Historical validation of the inference-only setup covers the deployment documented
  in that run.

## Module responsibilities and constraints

The default inference chain has one PaddleX Pipeline and one vLLM API Server with
multiple data-parallel model ranks. The optional Ascend Nginx topology uses the same
vLLM service. Further proxy, Ray Serve, or VLM addressing changes require explicit
user direction.

- Keep Pipeline and VLM physical assignments separate in the default and replica
  topologies. The Ascend `colocated` mode pairs a Pipeline worker and a vLLM
  DP rank per physical NPU and retains a single vLLM API Server.
- The number of `VLM_GPU_IDS` or `VLM_NPU_IDS` must equal
  `VLM_DATA_PARALLEL_SIZE`. CUDA checks this at container startup in
  `docker/vlm-entrypoint.sh`. Root Ascend starts `vllm serve` directly from
  `../compose.ascend.yaml` without a container entrypoint check: verify `VLM_NPU_IDS`
  and `VLM_DATA_PARALLEL_SIZE` before launch in `single`/`replicas` mode; in
  `colocated` mode, `scripts/docker.sh` validates the 4-NPU ID lists and exports
  `VLM_DATA_PARALLEL_SIZE=4`, `VLM_DATA_PARALLEL_BACKEND=mp`, and ascending
  `VLM_NPU_IDS`.
- Do not change model versions, image tags, inference dependencies, NCCL settings,
  Ascend driver mounts, `privileged`, shared memory, or model caches without explicit
  user direction and target-hardware evidence.
- Root Compose read-only mounts this complete directory at
  `/opt/paddleocr-server` in Pipeline and vLLM containers. Keep the entrypoints and
  Pipeline paths compatible with that mount.
- Never delete or alter the host PaddleX model cache, commit generated runtime YAML,
  logs, model files, `.env` files, or real user inputs/results.

## Key files

- `../compose.yaml`, `../compose.ascend.yaml`: supported CUDA/Ascend production
  orchestration (`../compose.ascend.yaml` passes `vllm serve` CLI flags directly).
- `../compose.replicas.ascend.yaml`, `../compose.replicas4.ascend.yaml`,
  `../compose.colocated.ascend.yaml`: Ascend multi-worker and 4-NPU colocated
  Compose overlays.
- `../.env.template`, `../.env.ascend.template`: supported deployment templates.
- `docker/vlm-entrypoint.sh`: CUDA VLM startup validation and temporary config
  generation from `vllm_config.yaml` (`docker/vlm-entrypoint-ascend.sh` is retained
  only for the historical inference-only `compose.ascend.yaml`).
- `docker/pipeline-replicas-entrypoint-ascend.sh`, `nginx/replicas.conf.template`:
  Ascend worker startup and Nginx proxy template used by replica/colocated overlays.
- `PaddleOCR-VL-1.6.yaml`: Pipeline configuration. Its Compose VLM URL must remain
  `http://paddleocr-vlm-server:8118/v1`.
- `vllm_config.yaml`: CUDA vLLM template (and historical inference-only Ascend
  template); `docker/vlm-entrypoint.sh` generates a temporary copy rather than
  modifying this file.
- `.harness/context/`: inference-internal configuration explanations. Root
  architecture and operations documents take precedence for deployment facts.

## Change and validation requirements

Keep changes small and update the matching root template, root Compose file,
documentation, and static tests when a shared configuration contract changes. Shell
scripts use Bash with `set -Eeuo pipefail`; quote paths and variables.

For an Ascend-related change, first validate the root topology:

```bash
CONTRACTLENS_PLATFORM=ascend bash scripts/docker.sh config
bash -n scripts/docker.sh
bash -n paddleocr-server/docker/pipeline-replicas-entrypoint-ascend.sh
git diff --check
```

On an approved Ascend host, first check NPU availability, driver mounts, images and
ports; then use the root lifecycle helper to start and inspect every selected service.
Confirm gateway `/openapi.json`, PaddleX `/health`, VLM `/v1/models`, and a real
parse before claiming Ascend support. Do not report unavailable hardware as a
configuration failure.
