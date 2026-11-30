---
status: completed
owner: Codex
created: 2026-11-30
updated: 2026-11-30
scope:
  - AGENTS.md
  - .harness/architecture/README.md
  - .harness/architecture/invariants.md
  - .harness/scripts/validate_result.py
  - pyproject.toml
  - compose.yaml
  - compose.ascend.yaml
  - .env.template
  - .env.ascend.template
  - src/pdf_parser/config.py
  - src/pdf_parser/errors.py
  - src/pdf_parser/models.py
  - src/pdf_parser/clients
  - src/pdf_parser/id_card_ocr.py
  - src/pdf_parser/normalization
  - src/pdf_parser/service.py
  - src/pdf_parser/api.py
  - src/pdf_parser/cli.py
  - tests
  - README.md
  - docs/api.md
supersedes:
  - AGENTS.md §1（网关仅调用 PaddleX、不直连 vLLM 或其他模型接口的限定特例）
  - .harness/architecture/invariants.md §仓库与部署边界 #3（身份证增强路径直连同栈 paddleocr-vlm-server:8118 与配置化调用 systemone）
blocked_by: []
---

# 身份证与境外证件子图筛查及二次识别增强计划

## 目标与用户价值

- 解决合同 PDF 或图像文档中内嵌的中国大陆居民身份证及港澳台/境外身份证件（台胞证、护照等）在首轮 PaddleOCR-VL 解析时被版面检测归类为 `image` 块（导致正文与结构化信息缺失），或单张证件子图经默认版面检测出现卡边漏行（例如丢失姓名、公民身份号码）的问题。
- 在业务网关层（`src/pdf_parser/`）提供请求级开关 `enable_id_card_ocr`（HTTP Query 参数，默认关闭零开销）；开启后依次执行本地轻量预过滤、`systemone`（`vllm-sr/d3-flash`）并发三分类筛选、Compose 内网 `paddleocr-vlm-server:8118` 直连 `"OCR:"` 二次识别、以及 Python 确定性结构化提取与 GB 11643 三层校验。
- 识别结果统一按既有 PascalCase 类型范式写入 `PageResult.document_details`（`IdCard` 与 `IdCardOffshore`），并在 `document_content` 中分别以 `[身份证N]` 和 `[境外证件N]` 嵌入结构化正文，同时建立精确的 `content_references` 偏移引用（不输出证件内部字段坐标）。

## 当前事实与约束

### 架构边界与拟替代特例

- 实施基线要求业务网关仅通过 PaddleX Pipeline 协议调用推理模块。本次变更将证件增强特例
  同步写入 [AGENTS.md](../../../AGENTS.md)、[架构说明](../../architecture/README.md)
  与 [稳定不变量](../../architecture/invariants.md)。
- **拟替代的限定特例（见 `supersedes`）**：仅当有效开关为 `true` 时，网关才会在首轮 PaddleX 解析返回后：
  1. 通过环境变量配置的 `PDF_PARSER_SYSTEMONE_ENDPOINT` 调用多模态决策服务筛选候选子图；
  2. 通过 Compose 内网 DNS `http://paddleocr-vlm-server:8118/v1/chat/completions` 直接调用同栈 vLLM 执行命中证件的二次 `"OCR:"` 识别。
- 有效开关由显式请求参数 `enable_id_card_ocr` 决定（`true` 和 `false` 均覆盖配置），省略时沿用服务端 `PDF_PARSER_ID_CARD_ENABLED`，环境变量未设置时默认关闭。开关关闭时和所有 PDF/图像首轮解析均沿用现有 PaddleX 路径。保留官方 `paddleocr-vl` 推理镜像和 PaddleX 内部实现。

### 前期实测证据（2026-11-30，已脱敏）

1. **PaddleX Worker 串行阻塞事实**：检查 T4 `contractlens-paddleocr-vl-api-1` 内部 `paddlex.inference.serving.basic_serving._app.PipelineWrapper` 源码与运行期标志，确认 `SERVING_SERIAL_PIPELINE_CALLS = True`（每个 PaddleX worker 使用单线程 FIFO `Queue()` 串行执行 `/layout-parsing`）。若在后处理阶段回打 PaddleX `/layout-parsing`，高并发下会被其他多页 PDF 队头阻塞 10–30+ 秒；直连同栈 `paddleocr-vlm-server:8118` 可利用 vLLM Continuous Batching 与多卡 DP 并发槽位避免队头阻塞，且 CUDA（[compose.yaml](../../../compose.yaml)）与 Ascend（[compose.ascend.yaml](../../../compose.ascend.yaml)）内网均原生可达 `http://paddleocr-vlm-server:8118`。
2. **PaddleX 子图分辨率与预处理特征**：PaddleX 读取 PDF 默认 `PDF_RENDER_SCALE = 2.0`（144 DPI），`CropByBoxes` 对版面检测出的 `image` 块做原分辨率 1:1 切片，仅在序列化到 `markdown.images` 时按 `DEFAULT_MAX_OUTPUT_IMG_SIZE = (2000, 2000)` 限制上限。合同页中的证件与插图子图常在 400–1200+ px 范围；因此发给 `systemone` 前需在内存按 `max(w, h) > 336` 等比缩放到 JPEG（1–3 ms/张），命中后的二次 OCR 则直接使用原分辨率子图字节以保证小字清晰度。
3. **`PaddleOCR-VL-1.6-0.9B` vLLM 能力边界**：该模型为固定任务提示词专用 OCR VLM，会忽略自由 JSON 提取指令；由于业务不要求证件内部字段坐标，二次识别统一发送 `"OCR:"`（`temperature=0`，`max_completion_tokens=512`），防止复杂非证件图或异常图像触发超长循环输出。
4. **`systemone`（`vllm-sr/d3-flash`）并发与批处理特征**：该服务仅暴露 `/v1/systemone`、`/v1/decisions`、`/pooling`、`/classify`（无 `/v1/chat/completions`，`output_tokens=0`）。压测显示把多张图塞进同一请求会引发 $O(N^2)$ Token 膨胀和跨图误判（8 图达 5,888 tokens、耗时 733 ms 且出现错判）；而单图并发请求（1 个 `choice` 问题）充分利用 Continuous Batching，在 `N=8` 达到满载拐点（8 张总计 243.8 ms、均摊 30.5 ms/张、吞吐 32.8 img/s、准确率 100%）。
5. **真实 3 页测试文档端到端验证**：对包含台胞证正反面、大陆身份证人像面与国徽面、页眉徽章、小图标、印章及非证件大图共 8 张真实子图的 PDF 验证：`336px` 缩放后 `d3-flash` 三分类 8/8 全部精准命中/排除（台胞证正面 `0.9980`、背面 `0.9768`；大陆身份证人像面 `0.9943`、国徽面 `0.9990`；非证件大图 `0.9943` 排除——该大图若强行送 vLLM `"OCR:"` 会耗时 16.5 s 产生 316 行噪声）；直连 vLLM `"OCR:"` 在 0.67–1.38 s 内完整还原正反面文本，人像面 6 项字段齐全且通过 GB 11643 校验。

### 安全与失败策略约束

- **严格 fail-fast**：当有效开关为 `true` 时，若服务端未配置必要端点或 `systemone` / vLLM 二次 OCR 超时或失败，必须直接抛出领域异常并返回 HTTP 502，不得擅自降级跳过。
- **PII 与大载荷脱敏**：日志、异常信息、测试夹具及文档记录严禁输出子图 Base64、模型原始返回文本、姓名、住址、完整身份证号或 MRZ 明文。
- **分类请求体处理**：网关在内存构造与发送 systemone 请求。分类客户端的 INFO 日志可记录
  请求 ID、模型、分类值、置信度、阈值和耗时。真实烟测在内存中验证响应，只记录脱敏汇总。

## 总体思路与详细设计

### 1. 整体数据流与异步并发编排

```text
客户端 POST /api/v1/documents/parse*?enable_id_card_ocr=true（PDF 或图像）
  -> api.py：校验文件、读取 Query 开关并结合 Settings 计算有效开关
  -> service.py：执行首轮 PaddleX /layout-parsing（保持 parse-split 的 part_count=4 不变）
       |
       +-->（开关关闭）：直接 normalize_page 组装返回，零额外开销
       |
       +-->（开关开启，分段/逐页返回即刻异步增强）：
              1) 提取 markdown.images 中 img_in_image_box_<x0>_<y0>_<x1>_<y1>.* 子图
              2) 匹配对应 Picture 块并做本地尺寸预过滤（跳过过小图标）
              3) 内存缩略图（<=336px JPEG）通过文档共享并发池（Semaphore=8）打 systemone
              4) 命中 id_card / id_card_offshore 且 confidence >= 阈值时：
                 原分辨率子图通过并发池（Semaphore=4）直连 paddleocr-vlm-server:8118（"OCR:"）
              5) normalization/id_card.py：文本清洗、结构化抽取与 GB 11643 三层校验
              6) 替换对应 Picture 为 IdCardDetail / IdCardOffshoreDetail 并重算正文与偏移引用
```

- **边回边筛重叠**：在 `parse-split`（4 段并发）及逐页 `parse_pdf`（`concurrency > 1`）场景下，不再等待全部分段从 PaddleX 返回后再统一增强，而是每段/每批完成即刻触发 `asyncio.create_task` 提交 `systemone` + vLLM 增强，与其他仍在 PaddleX 执行的分段并行重叠。
- **共享连接池**：在同一文档解析生命周期内共享 `httpx.AsyncClient`（`trust_env=settings.trust_env`，默认 `False`）复用 Keep-Alive 连接。

### 2. 子图筛选、匹配与缩略图预处理

- **来源过滤**：仅解析 `markdown.images` 中匹配 `img_in_image_box_(-?\d+)_(-?\d+)_(-?\d+)_(-?\d+)\.(?:jpg|jpeg|png)` 的键，自动排除 `img_in_seal_box_*`、`img_in_header_image_box_*`、`img_in_footer_image_box_*`。
- **尺寸预过滤**：基于 `pillow` 在内存解码原图宽高，当 `max(width, height) < settings.id_card_min_long_side`（默认 `150`）或 `min(width, height) < settings.id_card_min_short_side`（默认 `80`）时跳过外部请求。
- **版面块匹配**：优先按整数裁剪框 `[x0, y0, x1, y1]` 精确匹配 `PageResult.document_details` 中 `type == "Picture"` 的块；若因坐标舍入未精确命中，则回退匹配同一页内最大 `IoU >= 0.8` 的 `Picture` 块；若仍无对应 `Picture` 块但子图命中证件，则在 `document_details` 中按 `(y0, x0)` 位置插入。
- **缩略图生成**：仅当 `max(width, height) > settings.systemone_max_image_side`（默认 `336`）时在内存等比缩小并编码为 JPEG（`quality=85`）用于 `systemone` 请求；否则直接复用轻量 JPEG 编码（或原 JPEG 字节）。二次 OCR 始终传递原分辨率子图字节。

### 3. 新增异步客户端边界

- `src/pdf_parser/clients/systemone.py`（`SystemOneClient`）：
  - 调用 `POST {settings.systemone_endpoint}`，发送 `model=settings.systemone_model`（默认 `vllm-sr/d3-flash`）、`state`、`request_id`、单张 `images=[data_url]` 及 `questions.doc_type` 中的 `choice` 问题，`criteria` 固定映射：
    - `id_card`: 中国大陆居民身份证（人像面与国徽面）
    - `id_card_offshore`: 护照、台湾居民来往大陆通行证、港澳通行证及境外/港澳台身份证件
    - `other`: 非身份证件图像
  - 对传输错误使用 `tenacity` 做有界重试。每张图的分类预算默认为 5 秒，包含等待响应和重试。重试次数为 `min(settings.retries, 1)`。HTTP 非 200 或 JSON 缺少预期 `answers.doc_type` 结构时立即抛出 `SystemOneError`。
  - 判定规则：`choice in {"id_card", "id_card_offshore"}` 且 `confidence >= settings.systemone_threshold`（默认 `0.5`）。
- `src/pdf_parser/clients/vlm.py`（`VlmOcrClient`）：
  - 调用 `POST {settings.vlm_endpoint.rstrip('/')}/v1/chat/completions`，发送原始子图 `data_url` 与固定文本提示词 `"OCR:"`，设置 `model=settings.vlm_model`、`temperature=0`、`max_completion_tokens=settings.id_card_max_tokens`（默认 `512`）。
  - 每张图的 OCR 预算默认为 15 秒，使用与分类相同的传输重试规则。响应状态非 200、
    文本缺失或输出达到长度上限时抛出脱敏 `VlmOcrError`。

### 4. 结构化提取与 GB 11643 三层校验（`src/pdf_parser/normalization/id_card.py`）

- **文本清洗**：统一 `\r\n`/`\r` 为 `\n`，清除如 `姓名：___ ` 中的下划线填充幻觉，保留原始文本在 `raw_text`（供排查或回退，不入日志）。
- **大陆居民身份证（`IdCard`）提取与按面校验**：
  - 判定 `card_side`：`"front"`（人像面特征：姓名/性别/民族/出生/住址/公民身份号码或 18 位号）、`"back"`（国徽面特征：签发机关/有效期限/居民身份证）、`"both"`（两面特征同时出现）或 `"unknown"`。
  - 容错正则提取 `IdCardFields`：`name`、`gender`、`ethnicity`、`birth_date`（归一化为 `YYYY-MM-DD`）、`address`、`id_number`（18 位，末位统一大写 `X`）、`issuing_authority`、`valid_period`，兼容常见字段标签 OCR 误识（例如 `性新`、`出车`/`쓰`、`任 址`）。
  - Python 确定性三层校验生成 `IdCardValidation`（绝不放入模型提示词）：
    1. **完整性校验**：`front`/`both` 要求存在 `name` 与 `id_number`；`back` 要求存在 `issuing_authority` 与 `valid_period`（避免纯国徽面因无身份证号被误报 `incomplete`）。
    2. **GB 11643-1999 校验码**：当存在 18 位 `id_number` 时，对前 17 位按权重 `[7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2]` 求和取 `sum % 11` 查表 `10X98765432` 核对第 18 位。
    3. **跨字段交叉校验**：比对 `id_number[6:14]` 与提取到的 `birth_date`（`YYYYMMDD`），以及 `int(id_number[16]) % 2`（奇男偶女）与提取到的 `gender`。
  - `status` 状态机：`"invalid_checksum"`（18 位校验码错误或格式不合法） -> `"incomplete"`（必填字段缺失） -> `"unapplicable"`（`card_side == "back"` 无号码且反面字段完整，或完全未识别出有效面别） -> `"valid"`（`front`/`both` 必填完整且 GB 11643 校验通过；若交叉校验不一致在 `warnings` 给出脱敏告警码）。
  - `warnings` 仅记录结构化告警码（例如 `"missing_name"`、`"missing_id_number"`、`"checksum_mismatch"`、`"birth_date_mismatch"`、`"gender_mismatch"`），禁止拼入任何明文证件值。
- **港澳台/境外身份证件（`IdCardOffshore`）提取**：
  - 提取可选 `OffshoreIdCardFields`（`name`、`document_number`、`birth_date`、`gender`、`valid_period`、`mrz_lines`），完整保留清洗后文本；
  - `validation.status` 固定为 `"unapplicable"`（不套用 GB 11643）。

### 5. 输出契约、正文展示与契约校验器

- 在 [models.py](../../../src/pdf_parser/models.py) 中新增模型（延续 `SealDetail` 继承 `DocumentDetail` 模式，外层 `position` / `layout_bbox` 保持整页像素坐标，不输出内部字段坐标）：
  - `IdCardFields`、`OffshoreIdCardFields`、`IdCardValidation`
  - `IdCardDetail(DocumentDetail)`：
    - `type: Literal["IdCard"] = "IdCard"`
    - `layout_label: Literal["image"] = "image"`
    - `layout_mapped_type: Literal["IdCard"] = "IdCard"`
    - `id_card_id: str`（格式 `page-<page_num>-id-card-<index>`）
    - `id_card_index: int`
    - `reference_token: str`（格式 `[身份证<index>]`）
    - `card_side: Literal["front", "back", "both", "unknown"]`
    - `classifier_confidence: float`
    - `raw_text: str`
    - `fields: IdCardFields`
    - `validation: IdCardValidation`
  - `IdCardOffshoreDetail(DocumentDetail)`：
    - `type: Literal["IdCardOffshore"] = "IdCardOffshore"`
    - `layout_label: Literal["image"] = "image"`
    - `layout_mapped_type: Literal["IdCardOffshore"] = "IdCardOffshore"`
    - `id_card_id: str`（格式 `page-<page_num>-id-card-offshore-<index>`）
    - `id_card_index: int`
    - `reference_token: str`（格式 `[境外证件<index>]`）
    - `classifier_confidence: float`
    - `raw_text: str`
    - `fields: OffshoreIdCardFields`
    - `validation: IdCardValidation`
- `PageResult.document_details` 扩展为 `list[SealDetail | IdCardDetail | IdCardOffshoreDetail | DocumentDetail]`，补充 `model_validator` 校验 `type="IdCard"` / `type="IdCardOffshore"` 必须使用对应强类型模型。
- `ContentReference.target_type` 扩展为 `Literal["Seal", "IdCard", "IdCardOffshore"]`。
- 在 [seal.py](../../../src/pdf_parser/normalization/seal.py) 中将 `build_content` 扩展为统一处理所有携带 `reference_token` 的引用详情（`SealDetail`、`IdCardDetail`、`IdCardOffshoreDetail`），并在证件替换完成后按页重算 `document_content` 与 `content_references`，确保 `document_content[start_offset:end_offset] == token` 严格成立。
- 正文渲染规则：
  - `IdCard`：渲染 `[身份证N]\n姓名：...\n性别：...\n民族：...\n出生：...\n住址：...\n公民身份号码：...\n签发机关：...\n有效期限：...`（跳过 `None` 字段；若所有结构化字段皆为空则回退 `[身份证N]\n<清洗后 raw_text>`）。
  - `IdCardOffshore`：渲染 `[境外证件N]\n<清洗后 raw_text>`。
- 同步更新 [validate_result.py](../../scripts/validate_result.py)，校验 `IdCard`、`IdCardOffshore` 与 `Seal` 一样满足 ID 唯一性及每页引用一一对应不变量。

### 6. 请求开关、配置项、CLI 与容器编排

- **配置项（[config.py](../../../src/pdf_parser/config.py)）**：
  - `id_card_enabled: bool = False`（`PDF_PARSER_ID_CARD_ENABLED`）
  - `systemone_endpoint: str = ""`（`PDF_PARSER_SYSTEMONE_ENDPOINT`，例如 `http://192.168.0.213:18892/v1/systemone`）
  - `systemone_model: str = "vllm-sr/d3-flash"`（`PDF_PARSER_SYSTEMONE_MODEL`）
  - `systemone_threshold: float = Field(default=0.5, ge=0, le=1)`（`PDF_PARSER_SYSTEMONE_THRESHOLD`）
  - `systemone_concurrency: int = Field(default=8, ge=1, le=32)`（`PDF_PARSER_SYSTEMONE_CONCURRENCY`）
  - `systemone_max_image_side: int = Field(default=336, ge=128, le=2000)`（`PDF_PARSER_SYSTEMONE_MAX_IMAGE_SIDE`）
  - `systemone_timeout_seconds: float = Field(default=5.0, gt=0)`（`PDF_PARSER_SYSTEMONE_TIMEOUT_SECONDS`）
  - `id_card_min_long_side: int = Field(default=150, ge=0)`（`PDF_PARSER_ID_CARD_MIN_LONG_SIDE`）
  - `id_card_min_short_side: int = Field(default=80, ge=0)`（`PDF_PARSER_ID_CARD_MIN_SHORT_SIDE`）
  - `vlm_endpoint: str = ""`（`PDF_PARSER_VLM_ENDPOINT`，Compose 内网默认 `http://paddleocr-vlm-server:8118`）
  - `vlm_model: str = "PaddleOCR-VL-1.6-0.9B"`（`PDF_PARSER_VLM_MODEL`）
  - `id_card_ocr_concurrency: int = Field(default=4, ge=1, le=16)`（`PDF_PARSER_ID_CARD_OCR_CONCURRENCY`）
  - `id_card_ocr_timeout_seconds: float = Field(default=15.0, gt=0)`（`PDF_PARSER_ID_CARD_OCR_TIMEOUT_SECONDS`）
  - `id_card_max_tokens: int = Field(default=512, ge=64, le=4096)`（`PDF_PARSER_ID_CARD_MAX_TOKENS`）
- **配置强校验与失败映射（[errors.py](../../../src/pdf_parser/errors.py)、[api.py](../../../src/pdf_parser/api.py)）**：
  - 新增 `SystemOneError(PdfParserError)` 与 `VlmOcrError(PdfParserError)`；在 [api.py](../../../src/pdf_parser/api.py) 中与 `PaddleXError` 一并捕获并返回 HTTP 502。整份文档总预算先耗尽时仍返回 HTTP 504。
  - 当最终 `enable_id_card_ocr` 为 `True` 时，在服务启动本次解析任务前（或发起调用前）校验 `systemone_endpoint` 与 `vlm_endpoint` 非空，缺失直接抛出对应领域异常（HTTP 502），不静默跳过。
- **API 与 CLI（[api.py](../../../src/pdf_parser/api.py)、[cli.py](../../../src/pdf_parser/cli.py)）**：
  - `/api/v1/documents/parse`、`/api/v1/documents/parse-whole`、`/api/v1/documents/parse-split` 增加 Query 参数 `enable_id_card_ocr: Annotated[bool | None, Query(description="是否开启身份证与境外证件子图筛查及二次识别")] = None`。显式传值覆盖配置，省略时沿用 `Settings.id_card_enabled`。
  - CLI `pdf-parser parse` 增加 `--enable-id-card-ocr / --no-enable-id-card-ocr`，显式指定的命令行开关覆盖配置，省略时沿用 `Settings.id_card_enabled`。
- **Compose 与环境模板（[compose.yaml](../../../compose.yaml)、[compose.ascend.yaml](../../../compose.ascend.yaml)、[.env.template](../../../.env.template)、[.env.ascend.template](../../../.env.ascend.template)）**：
  - 在 CUDA 与 Ascend 两个根 Compose 的 `api` 服务中注入 `PDF_PARSER_VLM_ENDPOINT: http://paddleocr-vlm-server:8118`、`PDF_PARSER_VLM_MODEL: ${VLM_MODEL:-PaddleOCR-VL-1.6-0.9B}` 及可覆盖的 `PDF_PARSER_ID_CARD_*`、`PDF_PARSER_SYSTEMONE_*` 环境变量；
  - `api` 的 `depends_on` 保持依赖 `paddleocr-vl-api: condition: service_healthy`（`paddleocr-vl-api` 本身已强依赖 `paddleocr-vlm-server` healthy）。

## 实施阶段

1. **阶段 1：依赖、配置、异常与容器编排模板**
   - 执行 `uv add pillow` 更新 `pyproject.toml` 与 `uv.lock`；扩展 `src/pdf_parser/config.py`、`src/pdf_parser/errors.py`；同步更新 `compose.yaml`、`compose.ascend.yaml`、`.env.template`、`.env.ascend.template` 与 `tests/test_container_config.py`。
   - 注：因新增 `pillow` 依赖导致 `uv.lock` 变更，后续部署 T4 时需对 `api` 服务执行镜像构建。
2. **阶段 2：数据模型、GB 11643 校验器与契约验证器**
   - 更新 `src/pdf_parser/models.py`、新增 `src/pdf_parser/normalization/id_card.py`、扩展 `src/pdf_parser/normalization/seal.py::build_content`；同步更新 `.harness/scripts/validate_result.py` 与 `tests/test_harness.py`。
3. **阶段 3：多模态决策客户端与直连 vLLM 客户端**
   - 新增 `src/pdf_parser/clients/systemone.py`、`src/pdf_parser/clients/vlm.py` 以及图像尺寸预过滤、内存缩略图缩放逻辑。
   - 同步修订 `AGENTS.md` 和架构不变量中的证件增强边界。
4. **阶段 4：服务编排、FastAPI 开关与 CLI 集成**
   - 更新 `src/pdf_parser/service.py`（分段返回即刻异步并发增强）、`src/pdf_parser/api.py`（Query 开关与 502 错误映射）、`src/pdf_parser/cli.py`（CLI 开关与配置传递）。
5. **阶段 5：离线单元测试与全量检查**
   - 用 `tests/test_id_card_ocr.py`、`tests/test_id_card_normalization.py` 及现有回归测试覆盖协议、并发、输出和启用路径。在 T4 CUDA 隔离环境运行离线门槛。
6. **阶段 6：权威文档同步、T4 真实部署烟测与计划归档**
   - 同步更新 `AGENTS.md`、`.harness/architecture/README.md`、`.harness/architecture/invariants.md`、`README.md`、`docs/api.md`；
   - 按远端部署流程将改动推至 T4、更新 `api` 镜像并验证 `enable_id_card_ocr=false`、`enable_id_card_ocr=true`（含大陆身份证与境外证件）及 `systemone` 超时返回 502 三组真实场景；
   - 记录脱敏观测到 `.harness/operations/remote-state.md`，将本计划状态更新为 `completed` 并归档至 `.harness/plans/archive/`。

## 验证与验收

- **开关优先级**：离线覆盖显式 `false` 覆盖环境变量 `true`、显式 `true` 覆盖环境变量 `false`、省略参数时沿用环境变量，以及两者均省略时默认关闭。
- **离线门槛（在 T4 CUDA 隔离环境执行）**：
  - `uv run python .harness/scripts/harness_lint.py`
  - `uv run ruff format --check .`
  - `uv run ruff check .`
  - `uv run pytest --basetemp .pytest-tmp`
- **真实远端验收门槛（阶段 6，T4 + `systemone` 可用前提下）**：
  - **开关关闭（默认）**：服务端未启用 `PDF_PARSER_ID_CARD_ENABLED` 且 `POST /api/v1/documents/parse-split` 不带参数时，不触发任何 `systemone` 或直连 vLLM 请求，返回结构与既有行为 100% 一致；
  - **开关开启**：`POST /api/v1/documents/parse-split?enable_id_card_ocr=true` 解析含大陆身份证（正/反面）与台胞证的真实文档，产出正确 `IdCard`（`[身份证N]`、按面分别校验、人像面 GB 11643 通过）与 `IdCardOffshore`（`[境外证件N]`），并通过 `.harness/scripts/validate_result.py` 全量契约校验；
  - **故障注入**：将 `PDF_PARSER_SYSTEMONE_ENDPOINT` 指向不可达或极短超时端点并开启 `enable_id_card_ocr=true`，确认返回 HTTP 502 且错误信息脱敏明确、无明文 PII 或 Base64 泄露。

## 进度记录

- `2026-11-30`：完成方案可行性评估、`systemone`（`vllm-sr/d3-flash`）并发拐点压测、T4 PaddleX/vLLM 源码与参数核验、以及真实 3 页 PDF（8 张子图）三分类与二次 OCR 脱敏实测；已与用户对齐输出类型（`IdCard` / `IdCardOffshore`）、引用标记（`[身份证N]` / `[境外证件N]`）、Query 开关、直连 Compose 内网 vLLM 及失败返回 HTTP 502 策略，在 `.harness/plans/active/` 建立本执行计划。
- `2026-11-30`：完成网关实现，按用户确认的开关优先级及分类请求体内存处理要求编排。T4
  CUDA 三个容器与端点均健康；配置的 systemone OpenAPI 及空白图分类探针确认
  `questions.doc_type` 和 `answers.doc_type` 的实际协议。目标工作区存在未跟踪的
  `tmp/pdfs/`，用户明确授权保留该目录并继续部署。
- `2026-11-30`：在 T4 CUDA 隔离容器中验证 Compose 配置、Harness、Ruff 格式及 lint。
  Pytest 结果为 97 通过、4 跳过，覆盖分段重叠、分类超时 502、取消未结束的分段，
  以及增强后 Markdown 原文和引用偏移。
- `2026-11-30`：T4 CUDA 工作区快进至 `0bc5751`，网关镜像重建并更新，三个服务均健康。
  三页合成扫描附件在真实网关通过默认关闭、显式关闭和显式开启三次契约验证。
  开启后生成 2 个大陆身份证详情、1 个境外证件详情，其中 1 个通过 GB 11643 校验。
  使用真实 PaddleX 和隔离分类超时端点确认 HTTP 502。

## 意外发现

- 单张身份证裁剪子图过默认开启版面检测的 PaddleX 接口时仍存在较高的卡边漏行风险（此前测试样本中 5 张大陆身份证有 2 张漏掉身份证号或姓名）。
- T4 `paddleocr-vl-api` 启用 `SERVING_SERIAL_PIPELINE_CALLS = True`（单线程 FIFO 队列），后处理回打 `/layout-parsing` 会在并发请求下产生严重队头阻塞。
- `d3-flash` 单请求塞入多张图会导致 $O(N^2)$ Token 膨胀与跨图误判（8 图误判 1 张），必须采用单图并发请求吃满 Continuous Batching。
- 大尺寸非证件插图若跳过筛查直接送 vLLM `"OCR:"` 会消耗十余秒产生大量噪声文本，需依赖前置筛图并设置 `max_completion_tokens` 上限。
- 真实合同中身份证正反面经常被拆分为两张独立 `image` 子图，Python 校验必须先区分人像面与国徽面，避免纯国徽面误报缺失身份证号。

## 决策记录

1. **增强位置**：放在业务网关层 `src/pdf_parser/` 异步编排，不改官方 `paddleocr-vl` 镜像，不做 PaddleX 内部 monkey patching。
2. **并行与分辨率**：保持 `parse-split` 的 `part_count=4` 不变；使用 `systemone` 异步并发池（默认 `8`）+ 边回边筛重叠 + `<=336px` 内存缩略图筛图，命中后再用原分辨率子图做二次 OCR。
3. **输出类型与展示**：严格遵循 PascalCase：`IdCard`（`[身份证N]`）与 `IdCardOffshore`（`[境外证件N]`），在 `content_references` 建立精确偏移关联；不输出证件内部字段坐标。
4. **请求级开关**：三个文档解析接口统一增加 Query 参数 `enable_id_card_ocr`，CLI 增加 `--enable-id-card-ocr / --no-enable-id-card-ocr`。显式参数优先，其次为服务端环境变量，缺省时关闭。
5. **二次 OCR 通道**：默认直连 Compose 内网 `http://paddleocr-vlm-server:8118/v1/chat/completions`（`"OCR:"`），并在交付时同步更新 `AGENTS.md` 与 `.harness/architecture/` 的边界特例说明。
6. **确定性校验**：完整性、GB 11643-1999 校验码及出生日期/性别奇偶交叉校验全部在 Python 代码中实现，不放进决策模型提示词。
7. **失败策略**：开启开关后 `systemone` 或二次 OCR 超时/异常严格 fail-fast 返回 HTTP 502，不静默降级。

## 恢复与回滚

- 将 `PDF_PARSER_ID_CARD_ENABLED` 设为 `false` 可让省略参数的请求回到纯 PaddleX 解析链路。显式传入 `true` 的调用方需改传 `false` 或省略参数。

## 结果总结

- `0bc5751` 交付了请求级开关、证件图片筛查和二次 OCR、结构化详情及偏移引用。
  实际服务烟测使用合成证件，完整响应在内存验证。各项 T4 检查结果见
  [远端运行记录](../../operations/remote-state.md#2026-11-30-t4-cuda-证件-ocr-部署验证)。
- 验收范围补记：合成附件覆盖了真实网关的开关行为、返回类型和状态。前期真实附件覆盖了逐子图
  的分类和二次 OCR。原验收门槛所列的真实附件网关端到端检查没有单独的结果记录。
