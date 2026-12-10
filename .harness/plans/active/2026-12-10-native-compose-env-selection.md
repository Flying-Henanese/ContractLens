---
status: active
owner: Codex
created: 2026-12-10
updated: 2026-12-10
scope:
  - AGENTS.md
  - compose.yaml
  - compose.cuda.yaml
  - compose.ascend.yaml
  - compose.pipeline.yaml
  - compose.replicas.ascend.yaml
  - compose.replicas4.ascend.yaml
  - compose.colocated.cuda.yaml
  - compose.colocated.ascend.yaml
  - .env.template
  - .env.ascend.template
  - scripts/docker.sh
  - tests/conftest.py
  - tests/test_container_config.py
  - tests/test_ascend_replicas.py
  - README.md
  - docs/container-deployment.md
  - paddleocr-server/AGENTS.md
  - paddleocr-server/ASCEND.md
  - paddleocr-server/README.md
  - paddleocr-server/compose.yaml
  - paddleocr-server/.harness
  - .harness/architecture
  - .harness/workflows/remote-deploy-and-smoke.md
  - .harness/operations/remote-targets.md
  - .harness/operations/remote-state.md
supersedes:
  - scripts/docker.sh 的平台、环境文件与拓扑探测规则，以及整个脚本封装入口
  - AGENTS.md、paddleocr-server/AGENTS.md 与架构不变量中“scripts/docker.sh 是唯一受支持生命周期入口”和“根目录 compose.yaml 为 CUDA 基础文件”的表述；改为原生 docker compose 配合根目录 .env 中的 COMPOSE_FILE 直接管理
blocked_by: []
---

# CUDA 与昇腾四卡共卡及原生 Compose 迁移

## 目标与边界

每台部署主机在仓库根目录维护一份 `.env`，用 `COMPOSE_FILE` 指定完整拓扑，日常与生产统一直接使用原生 `docker compose` 命令启停和管理整套服务，移除 `scripts/docker.sh` 封装层。CUDA 和昇腾新部署均采用四卡共卡，每张卡运行一个 PaddleX worker 和一个 vLLM rank，两边共用 Nginx 代理，四个 rank 共用一个 vLLM 服务。

改造范围覆盖根 Compose 编排、环境模板、移除旧脚本、离线测试与相关文档/规则。现有部署以迁移前实际生效的项目名、镜像、模型、端口、业务变量、挂载和设备映射作为迁移基线。 [部署约束](../../../AGENTS.md) · [当前架构](../../architecture/README.md#compose-拓扑)

## 当前基线

- 阶段 0 的 CUDA 四卡共卡配置与本地验证改动位于当前未提交工作区，将与阶段 1、2 同批提交发布。两份模板已选用 `colocated`，CUDA 和昇腾共用 [Pipeline 与代理定义](../../../compose.pipeline.yaml)，但目前仍依赖 `scripts/docker.sh` 解析平台、模式与设备列表并拼接 `-f` 参数。
- 2026-12-10 的只读快照中，T4 运行单 PaddleX 对四个 vLLM rank 的分卡配置：PaddleX 使用 GPU 0，vLLM 使用 GPU 1–4，每卡显存预算为 `0.35`，三个健康端点均返回 HTTP 200。切换前重新确认分支、容器、设备占用和镜像。 [远端目标](../../operations/remote-targets.md) · [历史运行状态](../../operations/remote-state.md)
- 当前四卡共卡的证据仅覆盖 Compose 渲染和离线测试；CUDA 与昇腾分别在各自目标机验收设备映射、启动、显存/HBM 和真实 PDF 解析。

## 目标 Compose 组合

部署主机在仓库根目录 `.env` 中填写对应行的 `COMPOSE_FILE`（Linux 下按表内顺序使用冒号分隔）。根目录不提供默认 Compose 文件。缺少 `COMPOSE_FILE` 时，Compose 会向上查找默认文件，在根目录和各级父目录均无默认文件时才报找不到配置。部署目录需避开其他 Compose 项目，执行前核对 Shell 覆盖、项目名及服务列表。Overlay 需要支持 `!override` 的 Compose v2.24.4 或以上版本。

| 平台和模式 | `COMPOSE_FILE` | 模板 |
| --- | --- | --- |
| CUDA 单 Pipeline | `compose.cuda.yaml` | |
| CUDA 四卡共卡 | `compose.cuda.yaml:compose.colocated.cuda.yaml` | `.env.template` |
| 昇腾单 Pipeline | `compose.ascend.yaml` | |
| 昇腾两 worker 分卡 | `compose.ascend.yaml:compose.replicas.ascend.yaml` | |
| 昇腾四 worker 分卡 | `compose.ascend.yaml:compose.replicas.ascend.yaml:compose.replicas4.ascend.yaml` | |
| 昇腾四卡共卡 | `compose.ascend.yaml:compose.replicas.ascend.yaml:compose.replicas4.ascend.yaml:compose.colocated.ascend.yaml` | `.env.ascend.template` |

原生命令约定（在仓库根目录执行）：

- 校验配置：`docker compose config --quiet`（或 `docker compose config --format json`）
- 按需构建：`docker compose build --pull`
- 启动/更新：`docker compose up -d --remove-orphans`
- 停机清理：`docker compose down --remove-orphans`
- 查看状态/日志：`docker compose ps`、`docker compose logs -f --tail 200`、`docker compose restart`

## 实施阶段

### 阶段 0　双平台四卡共卡，本地已完成（待随阶段 1–2 一并提交）

CUDA 通过 [共卡 overlay](../../../compose.colocated.cuda.yaml) 配置四个互异的 GPU，worker 各自只看到一张卡，vLLM 预留同一组卡并运行 DP4。复用昇腾的四 worker 代理，保留 CUDA 单 Pipeline 作为分卡和回滚模式。CUDA 共卡显存预算初值为 `0.35`，由 `COLOCATED_VLM_GPU_MEMORY_UTILIZATION` 配置。

### 阶段 1　让原生 Compose 独立解析六种拓扑

1. 将根 `compose.yaml` 重命名为 `compose.cuda.yaml`，不再保留根 `compose.yaml`（部署主机仓库父目录不放置无关 Compose 文件）。同步更新各 overlay 顶部注释中对旧文件名与脚本的引用。
2. 更新 `.env.template` 与 `.env.ascend.template`：
   - 写入表中对应的四卡共卡 `COMPOSE_FILE`；
   - 清理模板中旧脚本专用的选择与拆分变量（`CONTRACTLENS_PLATFORM`、`CONTRACTLENS_PIPELINE_MODE`、`CONTRACTLENS_PIPELINE_WORKERS`、`CONTRACTLENS_COLOCATED_GPU_IDS`、`CONTRACTLENS_COLOCATED_NPU_IDS`、`CONTRACTLENS_COLOCATED_PIPELINE_RT_IDS`）；
   - 在 `.env.template` 补齐 `PIPELINE_PROXY_IMAGE=nginx:1.29.7-alpine` 与昇腾模板对齐；
   - 开发与离线测试使用 `docker compose --env-file <template>`，部署根目录使用 `.env`。
3. 两份共卡模板显式列出 `CONTRACTLENS_COLOCATED_DEVICE_{1..4}`，昇腾另外填写 `CONTRACTLENS_COLOCATED_WORKER_RT_{1..4}` 与按 CANN 要求数值升序排列的 `CONTRACTLENS_COLOCATED_VLM_RT_IDS`。两份共卡 overlay 继续用 `:?` 强制校验必填项，并将过时的报错提示从 `Use scripts/docker.sh in colocated mode` 改为提示在 `.env` 中配置对应变量。
4. 昇腾共卡 overlay 从 `CONTRACTLENS_COLOCATED_VLM_RT_IDS` 读取 `ASCEND_RT_VISIBLE_DEVICES`，并固定 DP4、`mp`。将 `compose.ascend.yaml` 中 vLLM 的通用启动参数移入 `entrypoint`，将 `--data-parallel-size`、`--data-parallel-backend` 和 `--gpu-memory-utilization` 放入 `command` 供共卡 overlay 替换（共卡通过 `COLOCATED_VLM_GPU_MEMORY_UTILIZATION`，初值 `0.3`，与分卡的 `VLM_GPU_MEMORY_UTILIZATION` 隔离）。分卡继续按 `VLM_NPU_IDS`、`VLM_DATA_PARALLEL_SIZE`、`VLM_DATA_PARALLEL_BACKEND` 与 `VLM_GPU_MEMORY_UTILIZATION` 渲染。

### 阶段 2　移除封装脚本、更新测试并同步文档

1. 移除 `scripts/docker.sh`。不再在仓库维护 dotenv 解析、平台/拓扑自动探测、`.env.ascend` 回退或额外的生产脚本预检层；卡号互异、昇腾 VLM RT 数值升序以及设备数与 DP 一致性通过模板注释、人工 `docker compose config` 复核和离线测试保障。
2. 更新 `tests/test_container_config.py` 与 `tests/test_ascend_replicas.py`：
   - 移除旧 `scripts/docker.sh` / Docker stub / `.env.ascend` 回退用例；
   - 直接使用原生 `docker compose --env-file` 与显式 `-f` 覆盖全部六种拓扑、两份模板渲染（确认各自 7 个服务）、非连续 GPU/NPU 编号、以及缺少 `COMPOSE_FILE` 或共卡必填变量时的明确报错；
   - 同步静态断言中的 `compose.cuda.yaml` 与文档检查项。
3. 阶段 0、1、2 同批提交发布，并同步全部引用旧入口和 `compose.yaml` 的文档与规则：
   - 根 [AGENTS.md](../../../AGENTS.md)、[README.md](../../../README.md)、[部署指南](../../../docs/container-deployment.md)；
   - [当前架构](../../architecture/README.md)、[架构不变量](../../architecture/invariants.md)、[T4 运维流程](../../workflows/remote-deploy-and-smoke.md)、[远端目标](../../operations/remote-targets.md)；
   - [推理模块指南](../../../paddleocr-server/AGENTS.md)、[昇腾指南](../../../paddleocr-server/ASCEND.md)、[paddleocr-server/README.md](../../../paddleocr-server/README.md)、[paddleocr-server/compose.yaml](../../../paddleocr-server/compose.yaml) 头部注释；
   - `paddleocr-server/.harness/` 下的校验清单与配置说明（`checklists/verification.md`、`checklists/pre-change.md`、`context/runtime-and-config.md`、`context/project-overview.md`、`context/vllm-configuration.md`、`context/architecture-map.md`）。

### 阶段 3　迁移现有部署到原生 Compose 入口（保持原分卡拓扑）

1. **在 `git pull` 之前**按 [T4 部署流程](../../workflows/remote-deploy-and-smoke.md) 只读核对分支、工作区、项目名与当前容器。备份旧 `.env`（或 `.env.ascend`）到受限宿主机目录，并用旧版 `scripts/docker.sh config --format json` 导出迁移前的完整渲染 JSON，内容留在受限目录内。
2. 基于旧环境文件生成最小改动的候选 `.env`，保留原有业务与运行参数（镜像、模型、`PDF_PARSER_SYSTEMONE_ENDPOINT`、端口、缓存目录、设备、显存及自定义 `COMPOSE_PROJECT_NAME`）。移除旧拓扑选择变量并补充与原部署相同的 `COMPOSE_FILE`（T4 首次迁移用 `compose.cuda.yaml`）。迁移已有昇腾共卡部署时，将旧渲染命令中的有效 `--gpu-memory-utilization` 值写入 `COLOCATED_VLM_GPU_MEMORY_UTILIZATION`，按有效设备映射填写新的物理和运行时变量。
3. 确认 T4 上游分支及当前提交均是目标提交的祖先，将目标提交沿 T4 原部署分支发布。远端对该分支执行 `git pull --ff-only` 并核对目标 SHA。用 `docker compose --env-file <候选文件> config --format json` 与旧渲染逐项对照，确认无意外漂移后再原子替换根 `.env`。
4. 依次执行 `docker compose config --quiet`、`docker compose up -d --remove-orphans`、`docker compose ps`，确认全部容器健康。完成真实 PDF 烟测与契约校验，并在分卡状态采集与阶段 4 同口径的对照基线（成功页吞吐、P95、超时、重启、每卡显存峰值），将结果记录到 [远端运行状态](../../operations/remote-state.md)。
5. 昇腾现有部署按同样流程对照迁移（注：阶段 1 拆分 Ascend vLLM `entrypoint`/`command` 会在本次迁移触发 `paddleocr-vlm-server` 容器重建一次）。

### 阶段 4　验收四卡共卡并切换 T4

1. 停机前准备并渲染共卡候选 `.env`。将 `COMPOSE_FILE` 改为 `compose.cuda.yaml:compose.colocated.cuda.yaml`，填写四个互异物理卡号 `CONTRACTLENS_COLOCATED_DEVICE_{1..4}` 与 `COLOCATED_VLM_GPU_MEMORY_UTILIZATION`。核对项目名、七个服务、设备和显存预算（候选 GPU 1–4 和 `0.35`，以现场为准），确认所需镜像已就绪（代理默认 `nginx:1.29.7-alpine`）。
2. 在可容纳容器重建的窗口，**先用旧 `.env` 停旧栈释放设备**。执行 `docker compose down --remove-orphans`，确认旧 Pipeline 和 vLLM 释放设备。旧 `paddleocr-vl-api` 可能在新 worker 健康前继续占卡，跨拓扑直接 `up` 会引发抢卡或 OOM。
3. 原子替换 `.env` 后运行 `docker compose config --quiet`、`docker compose up -d --remove-orphans` 与 `docker compose ps`。确认网关、代理、四个 worker 和 vLLM 共七个服务健康，用 `nvidia-smi` 核对每张卡的进程映射。
4. 用与阶段 3 分卡基线相同的代表性 PDF、入口和并发做烟测与对照，记录成功页吞吐、P95、超时、重启和每卡显存峰值，并将结果写入 [远端运行状态](../../operations/remote-state.md)。出现 OOM、容器异常重启、新增超时或解析契约回归时按回滚步骤恢复分卡。
5. 昇腾在目标 NPU 主机完成相同的先 `down`、切换 `.env`、确认 `CONTRACTLENS_COLOCATED_VLM_RT_IDS` 互异且数值升序、`up`、健康检查、`npu-smi info` 映射、HBM 与真实 PDF 解析验收。

## 验证与验收

- 对六种拓扑分别比较迁移前后的 `docker compose config --format json`：检查项目名、服务集合、依赖、镜像、模型、端口、挂载、设备列表和显存预算。昇腾 vLLM 以最终生效启动参数（`entrypoint + command`）的值为口径；入口迁移与共卡拓扑切换分别验收。
- 离线测试覆盖全部六种拓扑、非连续 GPU/NPU 编号、缺失 `COMPOSE_FILE` 或缺失共卡必填变量时的报错行为。
- 入口切换完成后，对两份模板直接运行原生命令确认各自渲染出七个服务：
  - `docker compose --env-file .env.template config --services`
  - `docker compose --env-file .env.ascend.template config --services`
- 每个待发布版本执行以下本地检查。远端烟测从本机明确选择目标端点，结果按工作流写入 `output/smoke/`：

```sh
uv run python .harness/scripts/harness_lint.py
uv run ruff format --check .
uv run ruff check .
uv run pytest --basetemp .pytest-tmp
```

## 进度记录

- 2026-12-10，CUDA 四卡共卡通过本机渲染，原有五种拓扑的渲染 JSON 一致。部署测试 29 项通过，Harness、Ruff 和全量 320 项测试通过。T4 完成分卡服务的只读健康核对（阶段 0 改动暂留本地工作区）。
- 2026-12-10，审阅并定稿为纯原生 Compose 路线：移除 `scripts/docker.sh` 与额外预检脚本，删除根 `compose.yaml`，补齐跨拓扑切换先 `down` 释卡、Ascend 共卡 HBM 预算隔离及完整文档影响范围。
- 2026-12-10，原生入口通过六种拓扑的迁移前后渲染对照。昇腾对照将 `entrypoint + command` 合并并以启动选项和值为准。两份模板均渲染七个服务，缺失设备字段时 Compose 报对应变量。
- 2026-12-10，T4 只读复核确认部署分支为 `codex/ascend-npu-colocated`，工作区干净，`6d14891` 是开发分支 `codex/credential-ocr` 上 `6d78152` 的祖先。发布沿 T4 当前分支快进，T4 保留原分支。Compose 为 v2.35.1，三个服务健康，GPU 1–4 上的计算进程均属于当前 vLLM，代理镜像已存在。
- 2026-12-10，双轴评审核对了规范和计划覆盖。针对 Compose 父目录回退修正了负例测试，并将发布前的远端预检顺序写入工作流。Harness、Ruff 和全量 321 项测试通过。T4 已将旧环境和分卡渲染保存在权限受限目录。
- 2026-12-10，T4 的 `codex/ascend-npu-colocated` 从 `6d14891` 快进到 `0cb16fa`。原生分卡配置与旧渲染一致，三个容器复用并通过 CLI 和网关真实解析。
- 2026-12-10，T4 切换到 GPU 1–4 共卡，七个服务均健康，设备进程与配置匹配。两种拓扑各完成 8 次请求和 64 页严格契约校验。共卡由 1.478 提升到 3.044 页/秒，请求 P95 由 11.000 降为 6.912 秒，两边均为零超时、零重启。详见 [T4 对照记录](../../operations/remote-state.md#2026-12-10-t4-原生-compose-迁移与四卡共卡对照)。

## 意外发现与处理

- 旧脚本曾将 Ascend 共卡的 VLM 编号自动排序并把 DP3 覆盖为 DP4。迁移后不再由脚本改写变量，须在 `.env` 中显式填写数值升序的 `CONTRACTLENS_COLOCATED_VLM_RT_IDS`，迁移对照以旧入口渲染结果为准。
- Compose 在缺失 `COMPOSE_FILE` 时会查找父目录。仓库移除默认 Compose 文件后，操作前仍需核对 `.env` 的拓扑选择及项目名。
- 现有模板的 VLM 模型名和镜像标签与 Compose 缺省值有历史差异。迁移基于旧 `.env` 副本最小增量修改并核对渲染 JSON，保留既有部署的有效值；模板版本对齐单独处理。
- 单 Pipeline 与共卡复用服务名 `paddleocr-vl-api`，而共卡版 `paddleocr-vl-api`（Nginx）依赖 `pipeline-1..4` 健康后才重建；跨拓扑直接 `up` 会使旧 `paddleocr-vl-api` 在新容器启动期间持续占卡。通过切换前先执行 `docker compose down --remove-orphans` 规避。

## 决策记录

- 统一默认新部署为四个 PaddleX worker 与共享 vLLM DP4，保留现有分卡拓扑用于迁移、容量受限主机和回滚。
- 全面转向原生 `docker compose` + 根目录 `.env` 中的 `COMPOSE_FILE`，移除 `scripts/docker.sh` 与自定义预检封装；不保留默认根 `compose.yaml`，依赖规范使用与 `docker compose config` 核对。
- T4 先迁移到原生入口并采集分卡基线，再在停机窗口先 `down` 后切换共卡；两次变更分别验收并保留独立恢复路径。

## 恢复与回滚

- **共卡切换失败**：先执行 `docker compose down --remove-orphans` 释放共卡容器和显存/HBM，恢复阶段 3 已验收的原生分卡 `.env`，再依次执行 `docker compose config --quiet`、`docker compose up -d --remove-orphans`、`docker compose ps`，检查健康与代表性 PDF。
- **原生入口迁移失败**：在分支提交并推送 `git revert` 回退提交以兼容远端 `git pull --ff-only`，远端同步后恢复备份的旧环境文件（含原文件名与内容），再用旧版 `scripts/docker.sh` 依次执行 `config`、`up`、`ps` 和烟测，核对项目名与旧设备映射。

## 结果总结

阶段 0–2 已通过本地门槛和评审。阶段 3 和 4 的 T4 分卡迁移与四卡共卡验收已完成，T4 运行共卡。昇腾已完成原生配置验证，现有部署迁移及共卡启动、设备映射、真实解析和 HBM 对照留待目标 NPU 主机。
