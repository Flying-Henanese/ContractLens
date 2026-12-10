# HTTP API

启动可接受外部请求的 FastAPI 服务：

```powershell
uv run pdf-parser-api
```

默认监听 `0.0.0.0:8888`，也可通过 Python 模块或 Uvicorn 启动：

```powershell
uv run python -m pdf_parser.main
uv run uvicorn pdf_parser.main:app --host 0.0.0.0 --port 8888
```

## 文档解析

三个同步 `POST` 入口均通过 `multipart/form-data` 的 `file` 字段接收 PDF 或
BMP、JPEG/JPG、PNG、TIFF、WEBP 图像，并返回同一 `ParseResponse`。
PDF 接受 `application/pdf` 或 `application/octet-stream`。图像要求扩展名与标准
Content-Type 匹配，通过签名校验后以单张图像请求 PaddleX。

| 路径 | PDF 提交方式 |
| --- | --- |
| `/api/v1/documents/parse` | 逐页提交。`PDF_PARSER_CONCURRENCY` 决定每批在途页数，默认 `1`。 |
| `/api/v1/documents/parse-whole` | 原始 PDF 字节整体提交，网关只校验 PDF 并统计页数。 |
| `/api/v1/documents/parse-split` | 按连续页均分成最多四段，并发提交。段间页数最多相差一页，少于四页时每页一段。 |

三个入口均按原文页号返回 `data.doc_recognize_result`。提交的整份 PDF 或某段缺页、请求失败时，
整份文档返回失败。文档解析等待和 PaddleX 客户端超时配置均为 1200 秒。

页内存在未编号的版面块时，普通详情沿用 PaddleX 原始列表顺序，`layout_order` 为最终详情的
零基下标。全部块都有 `block_order` 时，普通详情按该值排序。最终序号重复或倒序时按零基下标
重新编号。表格详情的 `<img>` 属性 `alt="Image""` 会被修复为 `alt="Image"`。

不接收 DOC、DOCX 或其他 Office 文档；请先在业务侧转换为 PDF 或受支持图像。

PDF 调用示例：

```powershell
curl.exe -X POST "http://127.0.0.1:8888/api/v1/documents/parse" `
  -F "file=@input.pdf;type=application/pdf"
```

比较解析策略时，在同一个环境中保持 `file`、服务配置和压测并发一致，只替换 URL 的末段。
对照整份耗时、成功页数、失败率，以及正文、表格和印章结果。副本模式下，整份请求由一个
Pipeline worker 处理，四段请求分别由 Nginx 分流。实际落点以 Nginx 的 `upstream` 日志为准。
新入口每页的 `parse_time` 包含该页所属整份或分段的请求耗时。对比吞吐时使用调用端测得的
整份耗时。

Ascend 副本代理的请求体上限为 `256m`。Base64 和 JSON 编码后，原始 PDF 或单段 PDF 的
可用大小略低于 192 MiB。代理的 `proxy_read_timeout` 为 1200 秒，按两次上游读取之间的等待时间计算。
更新挂载的代理模板后，重启副本拓扑以重新生成 Nginx 配置。

PNG 调用示例：

```powershell
curl.exe -X POST "http://127.0.0.1:8888/api/v1/documents/parse" `
  -F "file=@page.png;type=image/png"
```

### 证件子图增强

三个解析入口均接受可选的布尔查询参数 `enable_id_card_ocr`。显式的 `true` 或 `false`
覆盖 `PDF_PARSER_ID_CARD_ENABLED`，省略时沿用环境变量，默认关闭。PDF 和图像输入共用
这条增强路径。能被增强的区域来自首轮 PaddleX 识别出的图片子图。

```powershell
curl.exe -X POST "http://127.0.0.1:8888/api/v1/documents/parse-split?enable_id_card_ocr=true" `
  -F "file=@input.pdf;type=application/pdf"
```

- `IdCard` 包含 `card_side`、`fields` 和 `validation`。人像面的证件号执行 GB 11643
  校验码校验，日期或性别不一致时以告警码返回。
- `IdCardOffshore` 包含境外证件字段，`validation.status` 为 `unapplicable`。
- 两种详情均包含 `id_card_id`、分类置信度和 `raw_text`。正文使用 `[身份证N]` 或
  `[境外证件N]`，`content_references` 提供对应的目标 ID 和字符偏移。
- 增强配置缺失、上游失败或单图超时返回 HTTP 502。分类默认 5 秒，OCR 默认 15 秒，
  各包含重试时间，由 `PDF_PARSER_SYSTEMONE_TIMEOUT_SECONDS` 和
  `PDF_PARSER_ID_CARD_OCR_TIMEOUT_SECONDS` 配置。整份文档达到 1200 秒时返回 HTTP 504。

### 页级证件标记与整页 OCR

在 `parse`、`parse-whole` 或 `parse-split` 上通过查询参数 `enable_page_ocr` 启用。
缺省使用 `PDF_PARSER_PAGE_OCR_ENABLED`（默认 `false`），显式布尔值优先。独立运行时
须同时配置 `PDF_PARSER_SYSTEMONE_ENDPOINT` 和 `PDF_PARSER_VLM_ENDPOINT`。图像按第 1 页
处理，多帧 TIFF 使用首帧。两个证件增强开关可以同时开启。

开启后，每页在 `PageResult` 中返回两个与 `document_details` 平级的字段。

| 字段 | 值 |
| --- | --- |
| `page_labels` | `id_card`（实体身份证件）、`electronic_credential`（电子身份证明）、`certificate`（证书或执照）组成的字符串列表 |
| `page_ocr_contents` | 命中页默认有一项 `{"type":"text","source":"ocr","text":"…"}`。OCR 文本保留换行及模型可能输出的表格标记 |

同页多个标签共用一次逻辑 OCR 调用。未命中页的两个列表均为空。命中页首次 OCR 返回合法空白
文本时，保留标签并返回空 OCR 列表，同时记录脱敏告警。关闭时省略两个新字段。
`parse_time` 沿用常规解析计时，含启用的子图增强耗时。

默认以 180 DPI 渲染 PDF，分类图长边上限为 1536 像素，OCR 图长边上限为 2048 像素。
整页 OCR 撞到长度上限且输出尾部明显重复时，网关从源页以长边 1800 像素重新渲染，在本页剩余
OCR 时间内最多补跑一次。初次图像长边须大于 1800，且重新渲染须缩小图像。恢复 OCR 须正常
结束并提供可用文本，识别失败返回 HTTP 502。
阈值、输入尺寸、各阶段并发、超时和整页 OCR 重试上限通过 `PDF_PARSER_PAGE_OCR_*`
配置。页级配置缺失、上游协议错误和调用失败返回 HTTP 502。输入或渲染失败返回 HTTP 400。
文档耗尽 1200 秒处理预算时返回 HTTP 504。

### 页级证件文本分段

三个文档入口均可用查询参数 `enable_credential_segmentation=true` 试用。该参数默认
`false`。页级 OCR 关闭时显式请求分段会返回 HTTP 400。

```powershell
curl.exe -X POST "http://127.0.0.1:8888/api/v1/documents/parse-split?enable_page_ocr=true&enable_credential_segmentation=true" `
  -F "file=@input.pdf;type=application/pdf"
```

- 分段成功时，`page_ocr_contents` 按原文顺序返回整行片段。身份证卡面和证书分别标记
  `document_type: "id_card"` 和 `document_type: "certificate"`，对应类型必须出现在
  `page_labels`。普通文字省略 `document_type`。
- `普通高等学校`、`成人高等教育`、`高等教育自学考试` 单独成行，且下一非空行是
  `毕业证书` 时，前缀随标题进入同一 `certificate` 片段。
- 使用 `"".join(item["text"] for item in page["page_ocr_contents"])` 可逐字恢复分段前
  的 OCR 原文及换行。开启分段的调用方应读取整个数组。
- 边界不清、行内交错和电子证照页保留单条整页文本；未命中页和合法空白 OCR 返回空数组。
- 分段在实体证件按需补读完成后执行，复用该次整页 OCR 结果。

### 实体证件按需补读

启用页级 OCR 后，三个文档 HTTP 入口默认启用 `enable_credential_fallback`。显式查询值优先于
`PDF_PARSER_PAGE_OCR_CREDENTIAL_FALLBACK_ENABLED`（默认 `true`）。页级 OCR 关闭时，
显式传 `enable_credential_fallback=true` 返回 HTTP 400。关闭任一开关时省略
`page_credentials`。CLI 沿用现有解析和子图增强入口。

`page_credentials` 与 `document_details` 和 `page_ocr_contents` 平级。实体身份证件命中页按
单面或区域返回条目，证书、电子身份证明等在 `page_ocr_contents` 交付。没有 `id_card` 标签的页面
返回 `[]`。有 `id_card` 标签但没有可确定的证件或字段时，返回一个需要复核的未知证件条目。

| 字段 | 含义 |
| --- | --- |
| `credential_type` | `mainland_id_card`、`offshore_id_card` 或 `unknown`。一期按大陆居民身份证规则检查字段，其他证件的可用字段提交复核 |
| `card_side` | `front`（人像面）、`back`（国徽面）或 `unknown` |
| `source` | `page_ocr`、`crop_ocr`、`mixed` 或 `none` |
| `bbox` | 可确认单面区域时提供 `[x0,y0,x1,y1]`，以 PaddleX 页面左上角为像素原点 |
| `fields` | 正面包括姓名、性别、民族、出生日期、住址和身份证号码，背面包括签发机关和有效期限。字段缺失、无效或冲突时对应值为 `null` |
| `field_sources` | 各字段的证据列表。每项包含 `source`，子图来源可带 `bbox` |
| `validation` | 字段验证状态及告警代码，包括身份证号码校验、生日或性别不符、`invalid_valid_period`（有效期限无效）和 `valid_period_issue_age_mismatch`（签发年龄与期限档位不符） |
| `verification_status` | `single_read_unverified`（单次有效读数或读数尚未通过独立核对）、`cross_checked`（有跨来源核对一致的字段）、`incomplete`（字段不足或类型待核）或 `conflict`（有效读数冲突） |
| `needs_review` | OCR 状态为 `incomplete` 或 `conflict`，或任一字段的视觉证据为 `mismatch`、`unclear` 或 `ambiguous` 时为 `true` |
| `conflicts` | 可选。按冲突字段记录各候选值、来源及可用坐标 |
| `field_verifications` | 可选，仅输出 `valid_period`。`match`、`mismatch`、`unclear` 附带模型 `confidence`（0 至 1）。`unlocated` 和 `ambiguous` 表示裁图归属结果，省略 `confidence` |

大陆二代居民身份证的有效期限须为 5 年、10 年、20 年或长期。签发年份须在 2004 年至当年之间。
固定期限的到期月日应与签发月日一致。2 月 29 日签发且到期年为平年时，到期日为 2 月 28 日。
仅识别到「长期」时，该值仍可保留。无效读数记录 `invalid_valid_period`，不参与字段合并。
有共同读数证据可将唯一的人像面和国徽面配对，且出生日期和签发日期可用时，网关检查签发年龄
与期限档位。`valid_period_issue_age_mismatch` 仅作弱告警，保留有效期限，且不会单独触发
`needs_review`。

对实体证件命中且卡面仍不确定的页面，网关追加一次可见面细查。整页已读齐双面且候选数量吻合时
可以直接交付。网关优先使用常规布局导出的子图。只有合并后仍有漏读或可见面待确认时，才在常规解析之后串行
发起单页低阈值布局。每页最多一次，每文档默认最多八页。常规布局默认阈值为 `0.5`，回查
默认阈值为 `0.4`。回查裁图独立交付到 `page_credentials`。正文、版面详情、引用及
`parse_time` 继续由常规解析和已启用的旧子图增强生成。

识别到同页有多份证件时，无坐标的整页 OCR 国徽面与归属待确认的裁图分别交付。即便签发机关和
有效期限相同，也保留独立条目，记录 `ambiguous_region_association` 并进入人工复核。

可通过 `PDF_PARSER_PAGE_OCR_FALLBACK_LAYOUT_THRESHOLD`、
`PDF_PARSER_PAGE_OCR_FALLBACK_MAX_PAGES` 与
`PDF_PARSER_PAGE_OCR_FALLBACK_LAYOUT_TIMEOUT_SECONDS`（默认 30 秒）控制回查。
子图使用 `PDF_PARSER_PAGE_OCR_FALLBACK_CROP_MAX_TOKENS`（默认 768）和
`PDF_PARSER_PAGE_OCR_FALLBACK_CROP_TIMEOUT_SECONDS`（默认 20 秒）。合法空白子图
记为未补得字段。上游失败返回 502，耗尽整份请求的 1200 秒预算返回 504。

#### 身份证有效期限视觉复核

三个文档 HTTP 入口可传 `enable_credential_verification=true`。显式查询值优先于
`PDF_PARSER_PAGE_OCR_CREDENTIAL_VERIFICATION_ENABLED`（默认 `false`）。显式开启时须同时
启用页级 OCR 和证件按需补读，否则返回 HTTP 400。仅通过环境变量开启时，功能随补读生效。

当整页 OCR 已读齐、国徽面有效期限只有一个有效读数、且首轮布局已导出候选裁图时，网关在返回前
用单次 systemone 请求同时判断每张裁图的面别和有效期限。恰有一张高置信国徽面且没有双卡合框时，
返回该面的 `bbox` 和字段判定。任何 `both` 判定、多个高置信国徽面或已知同页有多份身份证时，
国徽面标为 `ambiguous` 并进入人工复核。没有唯一国徽面且未发现归属歧义，或裁图数超过上限时，
返回 `unlocated`，保留原 OCR 候选。无首轮裁图时跳过该定位流程。

唯一定位且视觉 `mismatch` 时，只补读该张国徽面一次。同框已由证件子图增强完成 OCR 时直接复用。
补读取得不同的合法有效期限时，`fields.valid_period` 置空，两条读数写入 `conflicts.valid_period`。
读数相同、为空、非法或无法唯一解析为国徽面时，保留原候选和 `mismatch`，继续人工复核。
`unclear` 也进入人工复核。`match` 提供辅助证据。`match`、`unclear` 和归属状态均不触发单图补读。

按需补读得到可定位的单面 `bbox` 后，OCR 状态为 `single_read_unverified` 或 `cross_checked` 且
有效期限仍只有一个 OCR 来源时，网关对该字段做一次视觉比对。裁图长短边比须在 1.35 至 2.25 之间。
`needs_review` 由 OCR 的 `incomplete`、`conflict` 与视觉的 `mismatch`、`unclear`、`ambiguous`
决定。关闭复核或没有字段判定和归属结果时省略 `field_verifications`。

| 配置 | 默认值与行为 |
| --- | --- |
| `PDF_PARSER_PAGE_OCR_VERIFICATION_MAX_IMAGE_SIDE` | RGB JPEG 最长边 1024 像素，小图保留原尺寸 |
| `PDF_PARSER_PAGE_OCR_VERIFICATION_THRESHOLD` | 0.75，用于定位单背面及判定有效期限。低置信字段判定记为 `unclear`，保留原置信度。`both` 始终阻止唯一定位 |
| `PDF_PARSER_PAGE_OCR_VERIFICATION_TIMEOUT_SECONDS` | 10 秒，含传输重试 |
| `PDF_PARSER_PAGE_OCR_VERIFICATION_RETRIES` | 1 次传输重试，可设为 0 |
| `PDF_PARSER_PAGE_OCR_VERIFICATION_MAX_PAGES` | 每文档默认最多 8 个向 systemone 发起视觉复核的页，独立于补读回查上限。超出上限的页跳过复核 |
| `PDF_PARSER_PAGE_OCR_VERIFICATION_MAX_CROPS_PER_PAGE` | 首轮布局每页最多核对 4 张裁图。超限页跳过整组裁图并返回 `unlocated`。设为 0 时仅复核按需补读已定位的单面 |

复核请求失败或响应不符合协议时，整份请求返回 HTTP 502。文档处理超时返回 HTTP 504。

## 票据识别

`POST /api/v1/receipts/recognize` 接收相同的 `file` 字段。该接口为预留入口，验证上传类型后
返回 HTTP 501，预留的处理超时配置为 1200 秒。

交互式接口文档位于 `http://127.0.0.1:8888/docs`。
