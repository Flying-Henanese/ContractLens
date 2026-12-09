# Remote Validation Workflow

远端能力会随服务重启、YAML 和模型变化。涉及服务参数、协议或真实归一化时：

1. 将 `PDF_PARSER_ENDPOINT` 设置为本次验证的 PaddleX 地址，运行 `uv run pdf-parser health`。
2. 必要时读取 `/openapi.json`，从去除 Base64 的响应摘要核对 `model_settings` 和印章参数。
3. 通过 `uv run pdf-parser parse` 逐页解析 PDF，输出只能写入 `output/smoke/`，常规烟测显式传
   `--no-enable-id-card-ocr`，默认每次请求超时 180 秒、并发 1，随后运行
   `.harness/scripts/validate_result.py`。涉及 FastAPI 路由、上传或总超时时，
   按被测入口选择 `POST /api/v1/documents/parse`、`/api/v1/documents/parse-whole` 或
   `/api/v1/documents/parse-split`。常规网关烟测传 `enable_id_card_ocr=false`，将成功响应存入
   同一目录并运行相同验证器。证件增强使用下文的专项流程。
4. 区分冷启动和预热结果，不把单次性能数据硬编码为客户端事实。
5. 使用 `validate_result.py` 检查严格烟测质量门槛：JSON 可解析、至少一页、正文非空、页面
   尺寸为正、坐标在页面内、印章和证件引用一一对应且偏移准确，证件标记与类型和编号匹配。
   另行核对页数与输入一致、表格 HTML 完整。该验证器有意比生产 Pydantic 模型更严格，失败表示
   烟测验收未通过，模型仍可能接受该结构。
6. 观测发生变化时更新 `operations/remote-state.md` 或 `operations/baselines.md`，注明日期、端点和证据。

需要先部署本仓库代码到 T4 服务器时，遵循
[`remote-deploy-and-smoke.md`](remote-deploy-and-smoke.md)，目标目录和端口见
[`../operations/remote-targets.md`](../operations/remote-targets.md)。

远端不可用时报告未验证项，不用 mock 结果替代真实集成结论。

## 证件 OCR 专项烟测

1. 在配置了 systemone 且默认关闭证件增强的实际网关上，用同一份含合成大陆身份证正反面和
   境外证件的多页 PDF，分别向 `/api/v1/documents/parse-split` 提交三次 multipart `file` 请求。
   查询参数依次省略、显式传 `enable_id_card_ocr=false`、显式传 `enable_id_card_ocr=true`。
2. 在内存中将三份成功响应的 JSON 传给 `.harness/scripts/validate_result.py` 的 `validate(payload)`。
   前两次核对候选区域仍为 `Picture`，页数和详情一致。开启后核对页数、两类证件的数量、
   大陆证件的面别与预期校验状态，以及合成样本中应识别出的字段。当前 vLLM 客户端接受空白
   字符串，归一化后可能只剩引用标记，因此结构和偏移验收之外还要检查实际提取内容。
3. 在隔离网关中复用真实 PaddleX，将 systemone 指向可触发分类超时的测试端点，再显式开启增强。
   验证返回 HTTP 502，且错误信息不包含证件正文、子图或 Base64。
4. 证件烟测在内存处理输入及完整响应。运行记录注明提交、路由、开关、样本性质和通过的检查，
   仅保留计数、状态及脱敏错误摘要。

## 页级 OCR 专项烟测

1. 使用同一份已授权 PDF 和同一 HTTP 路由，分别显式关闭两个 OCR 开关、仅开启
   `enable_page_ocr`、同时开启两个开关。对所有成功响应在内存中执行结果契约校验。
2. 核对关闭态仍有 `tips: null`，页级字段省略。开启态按原页码返回两个页级字段，
   命中页标签和内容符合样本预期，未命中页的两个列表为空。普通版面元素、正文和所有引用
   按各自的子图开关语义返回。记录关键字段是否匹配独立基准。
3. 从网关脱敏日志按 `request_id` 核对分类页数、命中页数、补跑次数、合法空白次数和
   传输重试数。日志中的 `ocr_calls` 是逻辑补跑次数。记录 HTTP 整份文档的耗时并对照活动计划的验收上限。

## 实体证件按需补读专项烟测

在 T4 的 CUDA Compose 网关验证。先核对 FastAPI、PaddleX 和 vLLM 健康状态、目标提交、
`PaddleOCR-VL-1.8-0.9B` 和 `PP-DocLayoutV4` 的实际加载记录。使用已授权商务原件，
在内存提取第 6、7 页且保留方向和页眉，提交 `/api/v1/documents/parse-split`。设置
`enable_page_ocr=true`、`enable_id_card_ocr=false`，分别关闭和开启
`enable_credential_fallback`。在内存执行 `validate_result.py` 的 `validate(payload)`，
并将返回页码 1、2 映射回原件第 6、7 页。

- 第 6 页应从整页 OCR 交付双面字段，额外布局和子图 OCR 次数均为零。
- 第 7 页应先用 `0.5` 人像面，再通过一次 `0.4` 单页布局取得国徽面。核对原文 OCR 保留、
  身份号码逐位吻合、背面有效期限是否吻合，以及重复人像框只做一次子图 OCR。
- 分别记录 87 页关闭与开启补读时的网关耗时、布局耗时、d3 分类和 OCR 耗时、补读调用数
  以及 1200 秒预算余量。分类和 OCR 的日志合计为并发任务耗时之和，网关总耗时使用实际墙钟。
  记录 502/504 判定与阶段进度。证书对照页的 `page_credentials` 应为空。
- 完整输入和响应在内存处理。输出到 `output/smoke/` 的报告仅保留页码、框、状态、
  次数、耗时和字段匹配结论。

## 证件视觉复核、文本分段与第 9 页恢复专项烟测

1. **第 9 页重复截断缩图恢复**：使用含第 9 页的技术授权样本或完整 47 页文档提交 `/api/v1/documents/parse-split`（`enable_page_ocr=true`），核对 HTTP 200、`ocr_recoveries=1`（以长边 1800px 重渲染并最多恢复一次）、恢复页保留身份证双面字段及毕业证文本证据。
2. **有效期限视觉复核（`enable_credential_verification`）**：在 `enable_page_ocr=true`、`enable_credential_fallback=true`、`enable_id_card_ocr=false` 下对照关闭态与开启态（覆盖商务第 6／7 页、技术第 5／9／13／16 页及 47／87 页全量样本）：
   - 对所有响应在内存中过 `validate_result.py` 与页序校验，核对 `verification_pages`、`verification_calls`、`verification_retries`、`verification_target_ocr_calls` 与 1200 秒预算余量；
   - 核对开启态下的定位与归属表现（如商务第 6／7 页及技术第 5 页定位判定、`0.5` 未导出背面落入 `unlocated` 不误报、同页多证或 `both` 框标为 `ambiguous` 并置 `needs_review=true`）；
   - 验证关闭补读时显式传 `enable_credential_verification=true` 返回 HTTP 400。
3. **请求级证件文本分段（`enable_credential_segmentation`）**：对技术第 5／9／13／16 页等混排样本对照开启与关闭分段两态，核对 `"".join(item["text"] for item in page["page_ocr_contents"])` 与关闭态整页 OCR 逐字一致、标记的 `document_type` 均命中对应 `page_labels`、`page_credentials` 与常规正文／引用不受干扰；验证关闭 `enable_page_ocr` 时显式开启分段返回 HTTP 400。
4. 完整输入与响应仅在内存中处理，写入 `output/smoke/` 的验证记录仅保留脱敏计数、状态、页码与耗时。
