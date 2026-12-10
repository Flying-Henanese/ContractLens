# Imported PaddleOCR Inference Module

## Scope and production boundary

`paddleocr-server/` is the imported PaddleOCR-VL inference module inside the
ContractLens monorepo. It owns PaddleX Pipeline, vLLM, CUDA/Ascend device and
model configuration; it does not own the public document API or the production
deployment lifecycle.

For ContractLens production, set `COMPOSE_FILE` in the repository root `.env`
and operate the stack from that directory.

```bash
docker compose config --quiet
docker compose up -d --remove-orphans
docker compose ps
```

The root `single` topology runs three services:

```text
api -> paddleocr-vl-api -> paddleocr-vlm-server
```

Both root environment templates select `colocated`, which runs four Pipeline
workers behind Nginx and places one worker and one vLLM DP rank on each card.
Ascend `replicas` runs two or four Pipeline workers sharing one NPU. See the
[root deployment guide](../docs/container-deployment.md#compose-configuration)
for file combinations and topology switches.

The local `compose.yaml` and `start_vl.sh` remain imported CUDA inference-only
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

- Keep Pipeline and VLM physical assignments separate in the single Pipeline and
  ordinary replica topologies. Colocated mode pairs a Pipeline worker and a vLLM
  DP rank per physical card and retains a single vLLM API Server.
- The number of `VLM_GPU_IDS` or `VLM_NPU_IDS` must equal
  `VLM_DATA_PARALLEL_SIZE`. CUDA checks this at container startup in
  `docker/vlm-entrypoint.sh`. Root Ascend starts `vllm serve` directly from
  `../compose.ascend.yaml` without a container entrypoint check. Verify `VLM_NPU_IDS`
  and `VLM_DATA_PARALLEL_SIZE` before launching split placement. With the Ascend colocated
  overlay, specify four distinct physical cards and set `CONTRACTLENS_COLOCATED_VLM_RT_IDS`
  to the four distinct CANN IDs in ascending numerical order. The overlay uses DP4 with `mp`.
- Do not change model versions, image tags, inference dependencies, NCCL settings,
  Ascend driver mounts, `privileged`, shared memory, or model caches without explicit
  user direction and target-hardware evidence.
- Root Compose read-only mounts this complete directory at
  `/opt/paddleocr-server` in Pipeline and vLLM containers. Keep the entrypoints and
  Pipeline paths compatible with that mount.
- Never delete or alter the host PaddleX model cache, commit generated runtime YAML,
  logs, model files, `.env` files, or real user inputs/results.

## Key files

- `../compose.cuda.yaml`, `../compose.ascend.yaml`: supported CUDA/Ascend production
  orchestration (`../compose.ascend.yaml` passes `vllm serve` CLI flags directly).
- `../compose.replicas.ascend.yaml`, `../compose.replicas4.ascend.yaml` and
  `../compose.colocated.*.yaml`: multi-worker and four-card colocated overlays.
  `../compose.pipeline.yaml` supplies the shared proxy definition.
- `../.env.template`, `../.env.ascend.template`: supported deployment templates.
- `docker/vlm-entrypoint.sh`: CUDA VLM startup validation and temporary config
  generation from `vllm_config.yaml`.
- `docker/pipeline-replicas-entrypoint-ascend.sh`, `nginx/replicas.conf.template`:
  Ascend worker startup and Nginx proxy template used by replica/colocated overlays.
- `PaddleOCR-VL-1.8.yaml`: Pipeline configuration. Its Compose VLM URL must remain
  `http://paddleocr-vlm-server:8118/v1`.
- `vllm_config.yaml`: CUDA vLLM template; `docker/vlm-entrypoint.sh` generates a
  temporary copy rather than modifying this file.
- `.harness/context/`: inference-internal configuration explanations. Root
  architecture and operations documents take precedence for deployment facts.

## Change and validation requirements

Keep changes small and update the matching root template, root Compose file,
documentation, and static tests when a shared configuration contract changes. Shell
scripts use Bash with `set -Eeuo pipefail`; quote paths and variables.

For an Ascend-related change, first validate the root topology:

```bash
docker compose --env-file .env.ascend.template config --quiet
bash -n paddleocr-server/docker/pipeline-replicas-entrypoint-ascend.sh
git diff --check
```

On an approved Ascend host, first check NPU availability, driver mounts, images and
ports. Use root `docker compose` to start and inspect every selected service.
Confirm gateway `/openapi.json`, PaddleX `/health`, VLM `/v1/models`, and a real
parse before claiming Ascend support. Do not report unavailable hardware as a
configuration failure.
