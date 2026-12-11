# 华为昇腾 NPU 推理模块参考

`paddleocr-server/` 已导入 ContractLens 单仓库。它仍保存昇腾推理配置，但不再是
ContractLens 的独立部署项目。生产环境使用仓库根目录的统一生命周期。单 Pipeline 拓扑如下：

```text
ContractLens api -> PaddleX Pipeline -> PaddleOCR-VL / vLLM
```

本目录旧有的 `paddleocr-server/compose.ascend.yaml` 与 `vlm-entrypoint-ascend.sh` 已移除；
Ascend 部署从仓库根目录通过原生 `docker compose` 管理，`.env` 的 `COMPOSE_FILE` 以
`compose.ascend.yaml` 开头并按需叠加副本配置。

## 当前验证状态

根 Ascend Compose 已通过静态配置和脚本语法检查，但尚未在昇腾主机验证镜像、驱动挂载、启动、
健康检查或真实解析。此前的推理模块双服务验证（如有）仅是历史参考，不能作为根三服务栈已验证的
证据。

## 生产前置条件

- Linux、Docker Engine 与 Docker Compose v2.24.4 或以上版本。
- 兼容的昇腾 910B、驱动、固件和 NPU 容器运行环境。
- 宿主机可执行 `npu-smi info`，并提供 `/usr/local/Ascend/driver`、
  `/usr/local/bin/npu-smi` 与 `/usr/local/dcmi`。
- 已确认网关、PaddleX 与 vLLM 镜像可用，以及 `PADDLEX_CACHE_DIR` 存在且不得清理。
- 使用模板前，确认设备编号 `4,5,6,7` 可用。共卡模式每卡运行一个 Pipeline worker 和一个 vLLM rank。
  `single` 和 `replicas` 模式使用 NPU `7` 运行 Pipeline，使用 NPU `4,5,6` 运行三个 vLLM rank。
  使用其他编号时须核对容器可见编号和设备挂载的对应关系。

所选昇腾推理镜像预期提供适配的 PaddlePaddle、NPU 插件与 vLLM 运行环境；不要替换为
NVIDIA 镜像，并在目标主机上验证该预期。

## 根目录生产启动

新部署从仓库根目录将模板复制为 `.env`，按已核对的 NPU 分配调整变量。模板的
`COMPOSE_FILE` 选择四卡共卡。迁移已有部署时，基于原环境文件保留现场参数，再按
[拓扑列表](../docs/container-deployment.md#compose-configuration)设置 `COMPOSE_FILE`。

```bash
cp .env.ascend.template .env
docker compose config --quiet
```

首次启动或网关 `pyproject.toml`、`uv.lock`、Dockerfile、镜像构建参数变化时才构建网关镜像：

```bash
docker compose build --pull
```

无论是否构建，都通过同一入口启动并检查所选拓扑的服务。

```bash
docker compose up -d --remove-orphans
docker compose ps
```

确认网关 `http://127.0.0.1:8888/openapi.json`、PaddleX
`http://127.0.0.1:8880/health`、各容器的 healthy 状态与 `npu-smi info`。vLLM 的
healthcheck 本身请求容器内 `/v1/models`。根 Ascend Compose 不发布 `8118`，需要诊断该端点时，
通过对应 vLLM 容器内的请求检查。随后使用一个获准的真实输入执行解析烟测。异常时读取对应服务的
有限日志，不循环重启。

## 推理配置说明

根 [Compose](../compose.ascend.yaml) 的基础推理容器使用特权模式，通过
`ASCEND_RT_VISIBLE_DEVICES` 选择运行时设备。副本 overlay 的 worker 默认以
`ASCEND_PRIVILEGED=false` 运行，并显式挂载 NPU 和管理设备。
普通副本模式使用 `PIPELINE_NPU_ID` 选择设备节点，worker 的 CANN 可见编号固定为 `3`。
四卡共卡模式可以分别配置每个 worker 的设备节点和可见编号。Pipeline 在容器内使用 `npu:0`。
单 Pipeline、普通副本和共卡 worker 均直接读取 `/opt/paddleocr-server/PaddleOCR-VL-1.8.yaml`（调整 `max_concurrency` 等参数后重启对应 Pipeline 容器即可生效）。

## 多 Pipeline 静态适配

此功能尚未在昇腾主机验证。需要 Docker Compose >= 2.24.4（支持 `!override`）。
Nginx 模板需要 Nginx >= 1.27.3；默认 `nginx:1.29.7-alpine`，直接由 Compose 拉取，
没有自定义 Dockerfile。ARM/x86 主机应核对所选标签或 digest 的 CPU 架构。
可通过 `PIPELINE_PROXY_IMAGE` 固定目标架构或多架构索引 digest。

两 worker 分卡部署在根 `.env` 中设置下列值。四 worker 分卡在文件列表末尾添加
`:compose.replicas4.ascend.yaml`。

```dotenv
COMPOSE_FILE=compose.ascend.yaml:compose.replicas.ascend.yaml
```

```bash
docker compose config --quiet
docker compose up -d --remove-orphans
docker compose ps
```

默认多个 Pipeline 共享 NPU 7，VLM 保持 NPU 4/5/6、DP=3。
副本没有独立宿主机端口。应核对 `PIPELINE_NPU_ID` 对应的设备和固定可见编号，确保
普通副本的物理设备与 VLM 分离。
所有 worker 继承当前 Ascend 驱动、缓存与设备管理挂载，网关仍连接原服务名。
Nginx 不挂载 NPU，不自动重发 POST。普通副本和共卡模式共用的 Nginx 读取超时为 1200 秒。

同事验收：先核对镜像、驱动、设备、端口和共享 NPU 内存容量；启动后确认全部容器健康，
检查网关 `/openapi.json`、代理 `/health`、容器内 VLM `/v1/models`，再执行真实 PDF
烟测和并发测试，核对结果质量、超时、NPU 内存与重启次数。静态检查不代表这些项目通过。
真实结果仅写入 `output/smoke/`。网关重试仍由原有 `PDF_PARSER_RETRIES` 控制。

恢复单 Pipeline 时，使用当前配置执行 `docker compose down --remove-orphans` 释放设备。
将 `.env` 的 `COMPOSE_FILE` 改为 `compose.ascend.yaml`，再校验并启动整套服务。

## 四卡共卡部署

每张卡运行一个 PaddleX worker 和一个 vLLM rank。四个 worker 共用
`http://paddleocr-vlm-server:8118/v1`。单个 vLLM API Server 以 `TP=1`、`DP=4`、`mp`
启动并在四个 rank 间分发版面块。Nginx 继续在四个 PaddleX worker 间分发文档请求。

模板中的 `COMPOSE_FILE` 按顺序叠加两层副本配置和共卡配置。填写实际卡号后，在根目录用
以下命令核对配置。

```bash
docker compose config --quiet
docker compose config --format json
```

下列编号必须对应同一组物理卡。普通副本模式曾用 `/dev/davinci7` 配合可见编号 `3`，共卡
变量按现场映射填写。[华为 CANN 可见设备说明](https://www.hiascend.com/doc_center/source/en/CANNCommunityEdition/900/maintenref/envvar/envref_07_0028.html)

| 环境变量 | 用途 |
| --- | --- |
| `CONTRACTLENS_COLOCATED_DEVICE_{1..4}` | 对应四个 worker 的互异 `/dev/davinciN` 设备编号 |
| `CONTRACTLENS_COLOCATED_WORKER_RT_{1..4}` | 各 worker 容器中的 CANN 可见编号，独立容器的编号可以重复 |
| `CONTRACTLENS_COLOCATED_VLM_RT_IDS` | vLLM 所见的四个互异 CANN 编号，按数值升序填写 |
| `COLOCATED_VLM_GPU_MEMORY_UTILIZATION` | 每个 vLLM rank 的 HBM 预算比例，默认 `0.3` |

迁移已有昇腾共卡部署时，将旧配置生效的 `VLM_GPU_MEMORY_UTILIZATION` 填到共卡预算变量。
现场确认设备编号后，执行 `docker compose up -d --remove-orphans` 和 `docker compose ps`。
用 `npu-smi info` 核对每张物理卡上的 PaddleX 和 vLLM 进程，检查 `/v1/models`，再用代表性 PDF
验证完整页数、耗时、各 rank 的负载和每张卡的 HBM 峰值。当前共卡模式仅通过静态配置检查。

恢复分卡部署时，先用当前配置停掉共卡服务并确认释放设备，再恢复原分卡的 `COMPOSE_FILE`
和参数，校验并启动。分卡拓扑沿用 `VLM_NPU_IDS`、`VLM_DATA_PARALLEL_SIZE` 和
`VLM_GPU_MEMORY_UTILIZATION`。

## 网关镜像构建：文件描述符不足

若 `uv python install` 在标准库字节码编译时报 `No file descriptors available
(os error 24)`，表示构建进程触及文件描述符上限；不是 PaddleOCR 或 NPU 推理错误。
`Dockerfile.ascend` 关闭可选的 uv 字节码预编译（`UV_COMPILE_BYTECODE=0`），
避免该编译阶段；依赖和 Python 版本保持原配置。未预编译可能增加 Python 冷启动耗时。
修改后从仓库根目录用已选的昇腾拓扑执行：

```bash
docker compose build --pull
docker compose up -d --remove-orphans
```

无需清空模型缓存或全量禁用 Docker 构建缓存。此变更仍需目标 ARM 构建器重建验证；
若其他阶段也出现同类错误，应进一步检查构建器进程的 nofile 限制。
