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
| `page_ocr_contents` | 命中页有一项 `{"type":"text","source":"ocr","text":"…"}`。OCR 文本保留换行及模型可能输出的表格标记 |

同页多个标签只触发一次逻辑 OCR 调用。未命中页的两个列表均为空。命中页返回合法空白
文本时，保留标签并返回空 OCR 列表，同时记录脱敏告警。关闭时省略两个新字段。
`parse_time` 沿用常规解析计时，含启用的子图增强耗时。

默认以 180 DPI 渲染 PDF，分类图长边上限为 1536 像素，OCR 图长边上限为 2048 像素。
阈值、输入尺寸、各阶段并发、超时和整页 OCR 重试上限通过 `PDF_PARSER_PAGE_OCR_*`
配置。页级配置缺失、上游协议错误和调用失败返回 HTTP 502。输入或渲染失败返回 HTTP 400。
文档耗尽 1200 秒处理预算时返回 HTTP 504。

## 票据识别

`POST /api/v1/receipts/recognize` 接收相同的 `file` 字段。该接口为预留入口，验证上传类型后
返回 HTTP 501，预留的处理超时配置为 1200 秒。

交互式接口文档位于 `http://127.0.0.1:8888/docs`。
