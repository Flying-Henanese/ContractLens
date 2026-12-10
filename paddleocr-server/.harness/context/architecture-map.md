# Architecture Map

## Production components

```text
ContractLens api (:8888, business API)
  -> paddleocr-vl-api (:8080 inside Compose, PaddleX Pipeline)
       -> paddleocr-vlm-server (:8118 inside Compose, vLLM DP ranks)
```

- The root `api` validates inputs and normalizes public output. It sends first-pass
  parsing requests to `http://paddleocr-vl-api:8080`. When ID document enhancement
  is enabled, the gateway classifies candidate crops through the configured systemone
  endpoint and sends matching crops to `http://paddleocr-vlm-server:8118` for OCR.
  See the [gateway data flow](../../../.harness/architecture/README.md#系统边界与当前数据流).
- `paddleocr-vl-api` performs document preprocessing, PP-DocLayoutV4 analysis,
  crop preparation, request fan-out, and result assembly.
- `paddleocr-vlm-server` exposes one OpenAI-compatible internal API and schedules
  complete PaddleOCR-VL model instances through data parallelism.

The diagram shows the single Pipeline topology. In Ascend replica or
colocated mode, `paddleocr-vl-api` is Nginx and forwards requests to the Pipeline workers.
Workers wait for VLM health, Nginx waits for worker health, and the gateway waits
for Nginx health. Root `docker compose` manages all services selected by the
[root topology](../../../.harness/architecture/README.md#compose-拓扑).

## Inference-module boundary

This module owns `PaddleOCR-VL-1.8.yaml`, the CUDA VLM configuration template,
and the inference startup scripts. Root Compose mounts the complete directory read-only at
`/opt/paddleocr-server` in Pipeline and vLLM containers. `PaddleOCR-VL-1.8.yaml` keeps
the VLM URL at `http://paddleocr-vlm-server:8118/v1`.

The local `compose.yaml` omits the gateway and is retained only as a
historical CUDA configuration reference. It is not a valid ContractLens production
topology.

## Device mapping

- CUDA colocated services reserve host GPUs through Compose device IDs. Each Pipeline
  container addresses its one visible device as `gpu:0`.
- The base Ascend services use privileged containers with `ASCEND_RT_VISIBLE_DEVICES`.
  The replica overlay sets explicit worker device mounts. A Pipeline process addresses
  its visible NPU as `npu:0`. See the [current mappings](runtime-and-config.md#huawei-ascend).
- VLM device-list length must equal `VLM_DATA_PARALLEL_SIZE`. Split placement uses
  separate Pipeline and VLM devices. Colocated mode puts one worker and
  one VLM rank on each selected card.

Static configuration cannot establish device availability or runtime compatibility.
Both four-card colocated topologies require validation on the target hardware.
