# Architecture

## 系统边界与当前数据流

根目录 `src/pdf_parser/` 是业务网关，`paddleocr-server/` 是独立维护推理运行时的配置模块。
两者各有 Python 依赖和运行职责，由根目录 Compose 作为一套服务管理。

`POST /api/v1/documents/parse` 同步解析 PDF 或受支持的图像。上传暂存和初步校验完成后，
路由以 `DOCUMENT_TIMEOUT_SECONDS` 为解析等待和 PaddleX 客户端超时配置，当前为 1200 秒。
解析等待超时返回 HTTP 504。`PDF_PARSER_TIMEOUT_SECONDS` 配置独立 CLI 的默认单次请求超时
（默认 120 秒，可由 `--timeout` 覆盖）。`POST /api/v1/receipts/recognize` 校验扩展名和
Content-Type 后返回 HTTP 501，1200 秒是预留配置。CLI 的 `parse` 命令处理 PDF。网关在
Compose 网络内通过 `http://paddleocr-vl-api:8080` 请求 PaddleX。

PDF 的 HTTP 提交粒度由路由决定。`/api/v1/documents/parse` 和 CLI 采用逐页请求，
`/api/v1/documents/parse-whole` 提交原始完整 PDF，`/api/v1/documents/parse-split` 将 PDF 划分为
最多四个连续非空分段并发提交。整份和分段请求校验远端页数，再按原文页号归一化和合并。

```text
外部调用方
  -> api（根目录网关；业务 API）
       -> paddleocr-vl-api（PaddleX Pipeline；Compose 内部 DNS）
            -> paddleocr-vlm-server（PaddleOCR-VL / vLLM）
```

三个文档解析入口和 CLI 可按请求启用证件增强。首轮结果返回后，网关从该页的
`markdown.images` 提取候选子图，在内存中生成 JPEG 缩略图交给 systemone 分类，再将命中子图
交给同栈 vLLM 的 OCR 接口。每份文档共享连接池和两路并发限额。证件详情在页面归一化阶段
进入正文和引用，增强调用失败时整份解析失败。

三个文档 HTTP 入口可启用页级 OCR。网关将完整页渲染为有界 JPEG，交给 systemone
分类，同时运行现有解析支路。每个命中页经同栈 vLLM 整页 OCR 后，编排层按原页码将
页标签和文本合并到 `PageResult`。实体证件补读在汇合后独立处理，复用常规布局的导出子图，
必要时回查单页。识别的单面字段、验证及证据写入 `page_credentials`。按请求开启有效期限
视觉复核时，对已定位单面或首轮裁图定位的国徽面复核仍为单来源的有效期限，视觉不一致时按需
补读目标子图一次，判定与归属状态写入 `field_verifications`。补读完成后可按请求启用证件文本
分段，按原文顺序拆分并标记 `page_ocr_contents` 的 `document_type`，空串拼接无损还原原文。

`PDF_PARSER_PORT`、`API_PORT` 分别控制宿主机的业务网关和 PaddleX 端口，默认 `8888` 和
`8880`。CUDA 另发布 vLLM 诊断端口 `VLM_PORT`（默认 `8118`），Ascend 的 `8118` 只在
Compose 网络内使用。Pipeline 和 vLLM 容器将 `./paddleocr-server` 只读挂载到
`/opt/paddleocr-server`。副本模式的 Nginx 容器单独挂载代理配置模板。

```text
逐页入口的 PDF
  -> ingestion/pdf.py::count_pdf_pages：读取 PDF，校验输入并取得总页数
  -> ingestion/pdf.py：再次读取和校验，再拆成带 1-based 页码的单页 PDF
  -> service.py：按 Settings.concurrency 有界分批
  -> clients/paddlex.py：每页 POST /layout-parsing，要求恰好返回一页
  -> normalization/paddlex.py：按当前回退规则完成页面、OCR、版面和表格归一化
  -> normalization/seal.py：逐项绑定印章结果/区域，生成坐标、编号和正文引用
  -> service.py：恢复 page_num 顺序并组装 ParseResponse
  -> cli.py / api.py：文件或 HTTP 交付边界

本地图像（BMP/JPEG/PNG/TIFF/WEBP）
  -> api.py：按扩展名和 Content-Type 选择图像路径，并校验文件非空和二进制签名
  -> ingestion/image.py：识别受支持的图像格式
  -> service.py：读取并再次校验图像，作为单页文档编排
  -> clients/paddlex.py：一次 POST /layout-parsing，使用 fileType=1 并要求恰好返回一页
  -> normalization/paddlex.py / normalization/seal.py：复用页面归一化和印章处理
  -> service.py / api.py：组装 page_num=1 的 ParseResponse 并同步返回
```

跨页表格候选检测是对已生成结果 JSON 的独立只读分析，不在上述主解析链路中。

## Compose 拓扑

- `scripts/docker.sh` 按 `CONTRACTLENS_PLATFORM` 选择 `compose.yaml`（CUDA）或
  `compose.ascend.yaml`，平台值缺省时使用 CUDA。`up` 与 `down` 均传递 `--remove-orphans`。
  详见[环境文件和平台选择规则](../../paddleocr-server/.harness/context/runtime-and-config.md#configuration-layering)。
- CUDA 使用单 Pipeline。Ascend 的 `CONTRACTLENS_PIPELINE_MODE` 先取非空 Shell 值，再取所选
  环境文件的值，两处均无非空值时使用 `single`。`CONTRACTLENS_PIPELINE_WORKERS` 和
  `CONTRACTLENS_COLOCATED_*` 使用同样的取值顺序。`.env.ascend.template` 自带平台 `ascend`
  和模式 `colocated`，可通过 `CONTRACTLENS_ENV_FILE` 选用，或复制为 `.env`（也可在无 `.env` 时
  复制为 `.env.ascend`）。单 Pipeline 模式下网关等待 `paddleocr-vl-api`，Pipeline 等待 vLLM 健康。
- 选择 `CONTRACTLENS_PIPELINE_MODE=replicas` 时，可通过
  `CONTRACTLENS_PIPELINE_WORKERS=2` 或 `4` 选择副本数。Overlay 将 `paddleocr-vl-api` 替换为
  Nginx，Nginx 等待所有 Pipeline worker 健康，再为请求做 `least_conn` 分发。各 worker 共享
  Pipeline 设备配置与一个 vLLM 服务。网关沿用原服务名和协议。
- 选择 `CONTRACTLENS_PIPELINE_MODE=colocated` 时，四个 Pipeline worker 分别挂载四张 NPU，
  各卡同时运行共享 vLLM API Server 的一个 DP rank；`scripts/docker.sh` 会校验四卡配置并
  强制导出 `VLM_DATA_PARALLEL_SIZE=4`、`VLM_DATA_PARALLEL_BACKEND=mp` 及升序排列的
  `VLM_NPU_IDS`。Nginx 按上游 HTTP 请求分流，请求可包含单页、分段或整份 PDF。vLLM 按版面块
  在 rank 间分流。设备节点与 CANN 可见编号由启动参数映射。
- Ascend 的启动、设备映射、并发容量和真实解析仍需目标主机验证。见
  [推理验证清单](../../paddleocr-server/.harness/checklists/verification.md)。

正文回退、普通元素/印章坐标和印章绑定等稳定行为只在 [`invariants.md`](invariants.md)
定义，本页不复制规则细节。

## 模块职责

| 关注点 | 权威模块 | 对应离线测试 |
| --- | --- | --- |
| FastAPI 的 PDF/图像上传、同步解析、票据占位路由和 HTTP 错误 | `src/pdf_parser/api.py` | `tests/test_api.py`、`tests/test_api_timeout.py`、`tests/test_image_input.py` |
| CLI 参数、输出路径、终端消息 | `src/pdf_parser/cli.py` | `tests/test_cli.py` |
| 环境变量、地址、超时、重试、并发和代理 | `src/pdf_parser/config.py` | `tests/test_config.py`、`tests/test_client.py` |
| `/health`、PDF/图像请求体、重试和响应协议 | `src/pdf_parser/clients/paddlex.py` | `tests/test_client.py`、`tests/test_image_input.py` |
| PDF 校验、整份读取和按页分段 | `src/pdf_parser/ingestion/pdf.py` | `tests/test_ingestion.py`、`tests/test_multipage_api.py` |
| 图像签名识别 | `src/pdf_parser/ingestion/image.py` | `tests/test_image_input.py` |
| PDF 逐页、整份、分段编排，图像单页编排和失败策略 | `src/pdf_parser/service.py` | `tests/test_service.py`、`tests/test_multipage_api.py`、`tests/test_image_input.py` |
| 标签、阅读顺序和分阶段 OCR/Markdown 回退 | `src/pdf_parser/normalization/paddlex.py` | `tests/test_normalization.py` |
| 印章逐项绑定、坐标、编号和引用 | `src/pdf_parser/normalization/seal.py` | `tests/test_normalization.py` |
| 证件子图处理、systemone 分类和 vLLM 二次 OCR | `src/pdf_parser/id_card_ocr.py`、`src/pdf_parser/clients/systemone.py`、`src/pdf_parser/clients/vlm.py` | `tests/test_id_card_ocr.py` |
| 裁图过滤、漏读判定、按需回查、证件字段合并与视觉复核 | `src/pdf_parser/credential_fallback.py`、`src/pdf_parser/normalization/credential_crops.py`、`src/pdf_parser/normalization/credentials.py` | `tests/test_page_ocr.py`、`tests/test_credential_valid_period.py` |
| 整页 OCR 证件文本分段 | `src/pdf_parser/normalization/credential_segments.py` | `tests/test_credential_segments.py`、`tests/test_page_ocr.py` |
| 整页渲染、页级分类与 OCR 编排 | `src/pdf_parser/ingestion/`、`src/pdf_parser/page_ocr.py`、`src/pdf_parser/service.py` | `tests/test_page_ocr.py` |
| 证件字段提取、校验及详情生成 | `src/pdf_parser/normalization/id_card.py` | `tests/test_id_card_normalization.py` |
| 跨页表格候选检测 | `src/pdf_parser/cross_page_tables.py` | `tests/test_cross_page_tables.py` |
| 最终 JSON 类型和字段 | `src/pdf_parser/models.py` | 归一化、服务测试与 `tests/test_harness.py` |
| 用户可见领域异常 | `src/pdf_parser/errors.py` | 最接近异常来源的测试 |
| PaddleX Pipeline、vLLM、CUDA/Ascend 设备与推理镜像配置 | `paddleocr-server/` | 推理模块静态检查与目标硬件验证 |
| 网关与推理模块的共同生命周期 | `compose.yaml`、`compose.ascend.yaml`、`compose.replicas*.ascend.yaml`、`compose.colocated.ascend.yaml`、`scripts/docker.sh` | `tests/test_container_config.py`、`tests/test_ascend_replicas.py` |

稳定行为只在 [`invariants.md`](invariants.md) 定义。具体远端配置不是架构事实，见 [`../operations/remote-state.md`](../operations/remote-state.md)。
