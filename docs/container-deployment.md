# Unified Docker Compose deployment

The repository contains the ContractLens gateway and an imported
`paddleocr-server` inference module. A single root Compose command manages their
shared lifecycle:

1. `paddleocr-vlm-server` starts the PaddleOCR-VL vLLM replicas;
2. `paddleocr-vl-api` waits for the model process, starts PaddleX, and exposes
   `/layout-parsing` on container port `8080`; and
3. `api` waits for PaddleX health, then exposes the ContractLens document API on
   port `8888`.

The gateway uses `http://paddleocr-vl-api:8080` only inside the Compose network.
`API_PORT` (default `8880`) is a host mapping for operator access and must not be
used as the internal URL. The CUDA Compose also retains `VLM_PORT` (default `8118`)
from the imported inference configuration. These raw ports are preserved for this
initial integration and must be reviewed before an Internet-facing release.

## Gateway images

### CUDA

The default `Dockerfile` uses two CUDA stages:

- `nvidia/cuda:12.2.2-devel-ubuntu22.04` installs the uv-managed Python 3.11 runtime
  and locked production dependencies.
- `nvidia/cuda:12.2.2-runtime-ubuntu22.04` receives only the managed Python runtime
  and completed virtual environment.

### Huawei Ascend

`Dockerfile.ascend` uses a multi-stage Ubuntu base and supports Docker's native
`linux/amd64` and `linux/arm64` builds. It intentionally does not install CANN,
Ascend drivers, or Paddle NPU packages because inference stays in the imported
PaddleOCR module. `ASCEND_BASE_IMAGE` can replace the default `ubuntu:22.04` base
when an organization requires an approved internal Ubuntu-derived image.

Both final gateway images run as UID/GID `10001`, use a read-only root filesystem,
and write temporary uploaded PDFs under the `/tmp` tmpfs.

## Compose configuration

Run `docker compose` from the repository root. For a new deployment, copy the
CUDA `.env.template` or Ascend `.env.ascend.template` to `.env`. Review the image
tags, model, ports, device assignments, and model cache on the target host. Use a
copy of the deployed environment file when migrating an existing stack.

Set `COMPOSE_FILE` to the complete list of files in merge order. These values use
the Linux/macOS separator. Compose uses `;` on Windows unless `COMPOSE_PATH_SEPARATOR`
is configured.

| Platform and placement | `COMPOSE_FILE` |
| --- | --- |
| CUDA single Pipeline | `compose.cuda.yaml` |
| CUDA four-card colocation | `compose.cuda.yaml:compose.colocated.cuda.yaml` |
| Ascend single Pipeline | `compose.ascend.yaml` |
| Ascend two workers with split placement | `compose.ascend.yaml:compose.replicas.ascend.yaml` |
| Ascend four workers with split placement | `compose.ascend.yaml:compose.replicas.ascend.yaml:compose.replicas4.ascend.yaml` |
| Ascend four-card colocation | `compose.ascend.yaml:compose.replicas.ascend.yaml:compose.replicas4.ascend.yaml:compose.colocated.ascend.yaml` |

Compose gives exported Shell values precedence over `.env`. Preserve the existing
`COMPOSE_PROJECT_NAME` if set, and verify the selected project and services before
updating a stack. This repository has no default root Compose file. Without an
explicit selection, Compose can search ancestor directories for a default file.
Keep deployment checkouts outside unrelated Compose project trees.

Both templates select four-card colocation with a shared vLLM DP4 service and
an Nginx proxy. Assign four distinct physical cards using
`CONTRACTLENS_COLOCATED_DEVICE_1` through `CONTRACTLENS_COLOCATED_DEVICE_4`.
On Ascend, also set `CONTRACTLENS_COLOCATED_WORKER_RT_1` through
`CONTRACTLENS_COLOCATED_WORKER_RT_4` and fill `CONTRACTLENS_COLOCATED_VLM_RT_IDS`
with four distinct runtime IDs in ascending numerical order. Verify each mapping
on the target host. `COLOCATED_VLM_GPU_MEMORY_UTILIZATION` sets the per-rank budget
in colocation, with template values of `0.35` on CUDA and `0.3` on Ascend.
When migrating an existing Ascend colocated stack, copy its effective HBM budget
to this variable explicitly.

Split placement uses `PIPELINE_GPU_ID` and `VLM_GPU_IDS` on CUDA or
`PIPELINE_NPU_ID` and `VLM_NPU_IDS` on Ascend. Keep Pipeline and vLLM on separate
cards and match the VLM device count to `VLM_DATA_PARALLEL_SIZE`. Use
`VLM_GPU_MEMORY_UTILIZATION` for the split budget. See the
[Ascend guide](../paddleocr-server/ASCEND.md) for device mounts and runtime checks.

## Host prerequisites

For either host, confirm:

1. Docker Engine and Docker Compose v2.24.4 or later are installed. The overlays
   use the Compose `!override` tag.
2. the host can pull the selected images;
3. the target host has the appropriate NVIDIA or Ascend container support and device
   drivers for the selected inference topology;
4. the PaddleX model-cache path exists and must not be cleared by deployment; and
5. an ARM64 Ascend host builds the gateway natively rather than forcing
   `linux/amd64` emulation.

## Active-iteration source and inference mounts

Both Compose files bind-mount `./src` read-only at `/app/src`, set
`PYTHONPATH=/app/src`, and start Uvicorn with reload restricted to that directory.
Python source changes are therefore detected without rebuilding the gateway image.

Pipeline and vLLM containers also bind-mount `./paddleocr-server` read-only at
`/opt/paddleocr-server`. The vLLM entrypoint and PaddleX Pipeline configuration are
read from that directory, so the imported module remains the owner of inference
startup and device settings. After changing a mounted inference entrypoint or
Pipeline configuration, restart or recreate the affected service so it reads the
new file.

Neither mount replaces the image-managed Python interpreter or locked dependencies.
Changes to `pyproject.toml`, `uv.lock`, a Dockerfile, or image build arguments require
a gateway image build. A change limited to `./src` is picked up by Uvicorn reload;
Compose/environment changes require a container update or recreation, while mounted
`paddleocr-server` entrypoint or Pipeline configuration requires an inference-service
restart or recreation. None of those latter changes requires an image rebuild.

## Review and lifecycle commands

Validate the selected environment. To preview a template without installing it as `.env`,
pass it to `--env-file` and inspect the rendered service list.

```bash
docker compose config --quiet
docker compose --env-file .env.template config --services
docker compose --env-file .env.ascend.template config --services
```

Build the gateway only when its Dockerfile, locked dependencies, or build arguments
changed; then start the gateway, PaddleX, and vLLM together:

```bash
docker compose build --pull
docker compose up -d --remove-orphans
docker compose ps
docker compose logs -f --tail 200
```

Stop the stack with `docker compose down --remove-orphans`. The gateway health check requests
`http://127.0.0.1:8888/openapi.json` inside its container. The external document API
is available at `http://<host>:${PDF_PARSER_PORT}`.

## T4 rollout

The T4 server uses the CUDA selection. Follow the repository remote workflow: inspect the
remote branch and worktree, pull with `--ff-only`, validate Compose, build when
the gateway image inputs require it, update the whole stack together, inspect all
health checks and logs, and run a real parse smoke test. Dependency synchronization
happens inside the gateway image build; do not run `uv sync` on the host.

For a topology switch, save the working `.env` and validate a separate candidate
with `docker compose --env-file "$candidate" config --quiet`. Use the resolved
configuration to verify the project name, image availability, device mapping,
and memory budget before scheduling downtime. Stop the old stack with its current
configuration before replacing `.env` and starting the new stack. This releases
the cards before the new Pipeline workers start. Check all seven services, GPU
placement, and the PDF smoke test. To roll back, bring down the colocated stack,
restore the verified split `.env`, and validate, start, and check it again.
See the [T4 deployment and smoke workflow](../.harness/workflows/remote-deploy-and-smoke.md).
