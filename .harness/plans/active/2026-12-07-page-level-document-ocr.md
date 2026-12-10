---
status: active
owner: Codex
created: 2026-12-07
updated: 2026-12-09
scope:
  - AGENTS.md
  - .harness/architecture
  - .harness/workflows/remote-validation.md
  - .harness/operations/remote-state.md
  - .harness/scripts/validate_result.py
  - pyproject.toml
  - uv.lock
  - Dockerfile
  - Dockerfile.ascend
  - compose.cuda.yaml
  - compose.ascend.yaml
  - .env.template
  - .env.ascend.template
  - src/pdf_parser
  - tests
  - README.md
  - docs/api.md
supersedes:
  - AGENTS.md §1 的证件增强输入与二次 OCR 接口范围
  - .harness/architecture/invariants.md §仓库与部署边界第 3 条的证件增强路径
  - .harness/architecture/invariants.md §PaddleX 边界第 1 条的请求参数范围（若通道 A 落地，命中页补跑使用 useLayoutDetection=false 与 promptLabel="ocr"）
  - .harness/architecture/invariants.md §输出与引用（PageResult 新增与 document_details 平级的页级标签与整页 OCR 文本字段）
blocked_by: []
---

# 页级证件标记与整页 OCR 改造计划

## 目标与用户价值

让下游按原页码接收身份证、电子证照和证书/执照所在页的整页 OCR 文本。开启页级开关后，网关并行执行常规版面解析和决策模型（`systemone` `d3-flash`）整页标记；仅命中页触发一次整页 OCR 补跑（包括常规正文已经读齐的页），同页命中多个标签也只触发一次补跑，无命中页补跑零次。

命中页补跑执行的是**跳过版面切分的整页 OCR**，而**不是**开启 PaddleX 图片块识别（`useOcrForImageBlock=true`）。若后续需要开放 `useOcrForImageBlock`，归口到 `document_details` 中按 `Picture` 元素分别输出并剥离包装 HTML，与本计划的页级兜底职责分离。

第二阶段在命中页的整页 OCR 文本中识别单份证件对应的片段，为下游提供可独立读取的身份证和证书元素，并在证件边界不清或排版交错时交付完整的页级文本。

## 当前事实与约束

- **当前上线状态（2026-12-09）**：第一阶段（页级分类与直连 vLLM 整页 OCR，含 `3afb823` 第 9 页缩图恢复）、实体证件按需补读（`page_credentials`）、有效期限视觉复核（默认关闭）及第二阶段请求级 HTTP 证件文本分段试接入（`enable_credential_segmentation`，默认关闭）均已随 `6d14891` 上线 T4 CUDA Compose 网关。本计划当前仅余第二阶段正式转正前的人工真实页分段边界核对与下游确认；以下条目保留立项基线背景。
- **现有证件增强与输出契约（立项基线）**：现有 `enable_id_card_ocr` 使用 PaddleX 已裁出的 `image` 子图进行分类，命中后直连 vLLM 做子图 OCR，生成带坐标与引用的 `IdCard` / `IdCardOffshore` 写入 `document_details`。当前 `src/pdf_parser/models.py` 的 `PageResult` 仅包含 `page_num`、`document_content`、`image_width`、`image_height`、`document_details`、`content_references`、`parse_time`，尚无页级标签或整页 OCR 文本字段；`document_details` 是元素级版面块列表（供正文拼装与跨页表格位置分析使用）。
- **47 页真实样本核验现状**：第 5、9、13、16、18 页均未产出完整证件子图；第 5、9、13、16、18 页开启 `useOcrForImageBlock=true` 后，所有 `image` 块均未出现证件标签（且含 `<div><img .../></div>` HTML 包装，第 18 页耗时升至 15.66 秒）。第 9 页用 `useLayoutDetection=false`、`promptLabel="ocr"` 调用 T4 PaddleX 后，整页文本中的号码与独立读数一致；第 16 页普通正文已读对号码（首版接受其命中后仍补跑一次的成本）。目前仅第 9、16 页完成过整页 OCR 实测（单页版面解析约 2.4–2.6 秒，整页 OCR 约 18–20 秒），**第 5、13、18 页及典型证书页尚未实测整页 OCR 效果与耗时**。 [T4 逐阶段诊断](../archive/2026-12-07-t4-id-card-stage-diagnosis.md)
- **串行队列与补跑通道权衡**：T4 `paddleocr-vl-api` 启用 `SERVING_SERIAL_PIPELINE_CALLS = True`（单线程 FIFO 队列），命中页回打 `/layout-parsing` 会与常规解析竞争同一队列导致队头阻塞；直连同栈 `paddleocr-vlm-server:8118` 可利用 vLLM 多卡 DP 与 Continuous Batching，但会跳过 `DocPreprocessor`（方向纠正与 UVDoc 展平）。因此在第一阶段通过同一样本的 A/B 实测再决定最终补跑通道。 [证件子图增强实测](../archive/2026-11-30-id-card-ocr-enhancement.md)
- **页级分类能力待测**：页级 `d3-flash` 的召回、误报、输入分辨率和并发尚待实测，子图分类的 `336px` 缩略图尺寸与阈值不能直接复用。
- **PDF 渲染依赖与双平台镜像约束**：当前 `pyproject.toml` 仅包含 `pypdf` 和 `pillow`，没有 PDF 光栅化渲染库；`Dockerfile`（Linux `amd64`）与 `Dockerfile.ascend`（兼容 `amd64`/`arm64`）均未安装系统渲染依赖。新增渲染库需验证清华 PyPI 源在 `amd64`/`arm64` 的 wheel 可用性及只读容器 `read_only: true` 兼容性；因 `uv.lock` 将变更，部署 T4 时必须执行 `docker compose build --pull` 重建网关镜像。

`supersedes` 中列出的条款描述当前运行边界。未来实施时，需把完整原页送 `systemone` 分类、命中页经已定案的整页 OCR 通道补跑，以及 `PageResult` 新增平级字段写入规范。常规 PDF 和图像解析仍由 PaddleX Pipeline 承担。仓库模型、推理镜像、设备拓扑和 Pipeline 配置沿用当前部署。 [稳定不变量](../../architecture/invariants.md)

## 目标流程与接口

1. **按原页码并行启动两条支路与输入准备。** 网关按现有逐页、整份或分段策略调用 PaddleX 做常规版面解析。并行支路在输入层（`ingestion/pdf.py`）对原 PDF 逐页光栅化渲染（放入 `asyncio.to_thread` 执行，确保渲染库线程安全，正确处理页面 `/Rotate` 旋转与像素/DPI 上限以防 OOM）；图像输入按第 1 页处理，在内存中执行 `ImageOps.exif_transpose` 方向矫正并统一转为 RGB JPEG（兼容 RGBA、CMYK、16-bit 及多帧 TIFF 边界），逐页发给配置的 `systemone` `d3-flash`。若采用需提交单页 PDF 的通道 A，在 `parse-whole` 与 `parse-split` 路径中提供按页码按需提取单页 PDF 的能力并及时释放内存，避免大文档全量驻留。任务取消时等待已进入线程池的渲染任务收尾后再清理 `TemporaryDirectory`。
2. **页级多标签分类与独立配置。** 使用独立的证件与证照判断，至少覆盖身份证件（含电子身份证）和证书/执照（先验证毕业证书与资质证书），区分证件影像和正文仅提及证件的情况。第一阶段明确多标签请求协议（单请求多 `questions` 或多请求）、`page_labels` 标准枚举集合、元素形状（字符串列表或带置信度结构）及阈值策略。配置上与子图增强隔离：不复用 `PDF_PARSER_SYSTEMONE_MAX_IMAGE_SIDE=336`，新增独立的页级渲染 DPI / 分类最大边长、页级分类阈值/超时/并发、PDF 渲染并发、整页 OCR 并发/超时/重试上限配置，并同步更新 CUDA/Ascend Compose 与 `.env*.template`。
3. **命中页执行整页 OCR（第一阶段 A/B 实测定通道）。** 汇合和去重以原页码为准，每个命中页发起一次逻辑补跑，同页多标签仍只补跑一次，无命中页补跑零次。第一阶段对以下两条通道做同样本 A/B 实测后拍板其一：
   - **通道 A（PaddleX `/layout-parsing`）**：PDF 以按需提取的完整单页 PDF（`fileType=0`）提交，图像以完整原图（`fileType=1`）提交，显式传 `useLayoutDetection=false` 和 `promptLabel="ocr"`（核验省略 `layoutThreshold` 及关闭无关子模块，错误响应不透传上游 `errorMsg`），优先从 `prunedResult.parsing_res_list` 的 `ocr` 块 `block_content` 提取文本，同时评估共享串行队列的并发限流与调度策略。
   - **通道 B（直连同栈 vLLM `paddleocr-vlm-server:8118`）**：直接复用网关已渲染的整页图（视实测评估是否读取常规支路 `doc_preprocessor_res` 方向信息进行本地旋转补偿）发送 `"OCR:"`，自主控制输入分辨率与 `max_completion_tokens`，绕开 PaddleX 串行队列并利用 vLLM 多卡 DP 与 Continuous Batching。
   - **纯文本与可观测性口径**：网关不主动包装任何 HTML（不产生 `<div><img .../></div>`）；第一阶段探针核查含表格或特殊排版的命中页（如第 18 页及证书页）是否由模型偶发吐出 HTML 标签，再定原样保留或轻量清洗。传输重试单独计数，限制页面渲染、分类和补跑的在途数量，并在客户端与编排层补充脱敏的重试次数与分阶段耗时统计。
4. **合并页级结果（`PageResult` 与 `document_details` 平级新字段）。** 在 `PageResult` 上新增与 `document_details` 平级的 `page_labels` 与页级整页 OCR 文本列表字段（候选命名如 `page_ocr_contents` 或 `content`，命中页增加一项 `{"type":"text","source":"ocr","text":"…"}`；最终字段名与元素形状在接口阶段经下游消费测试确认）。`document_content`、`document_details`、表格、位置及 `content_references` 完全使用常规版面解析的对应输出，不向 `document_details` 插入整页 OCR 元素。启用时：命中页返回 `page_labels` 与整页 OCR 条目；无命中页返回空标签列表与空 OCR 列表；命中页上游返回合法空白文本时，记录脱敏告警并返回空结果，不中断请求。关闭时：通过定制序列化省略新增可选字段以沿用原响应形状（不得开启全局 `exclude_none=True`，避免移除 `validate_result.py` 强校验的顶层 `"tips": null`）。同时明确命中页 `parse_time` 口径与常规正文为空但有整页 OCR 时的 `validate_result.py` 校验规则。
5. **通过 HTTP 请求显式启用与双开关叠加（不改 CLI）。** 仅在三个文档 HTTP 入口（`/api/v1/documents/parse`、`/api/v1/documents/parse-whole`、`/api/v1/documents/parse-split`）提供独立的默认关闭查询参数（候选名称 `enable_page_ocr`），支持环境变量（候选 `PDF_PARSER_PAGE_OCR_ENABLED`，默认 `false`）及 Query 三态覆盖。**不修改 CLI（`pdf-parser parse`）**。当 `enable_id_card_ocr=true` 与 `enable_page_ocr=true` 同时开启时，两者独立并行叠加执行：子图增强继续写入 `document_details`/`document_content`/`content_references`，页级增强写入 `PageResult` 新增平级字段。

- **失败与安全策略**：开启页级开关后，在解析任务启动前即校验必要配置（`PDF_PARSER_SYSTEMONE_ENDPOINT`；采用通道 B 时含 `PDF_PARSER_VLM_ENDPOINT`），缺失立即返回 HTTP 502。分类协议错误、上游调用失败、超时、响应结构非法或命中页 OCR 响应页数异常，按 fail-fast 策略结束整份请求并取消并行支路：上游失败映射为 HTTP 502，文档总预算（1200 秒）耗尽映射为 HTTP 504，PDF 输入或渲染失败映射为 HTTP 400。**例外**：命中页整页 OCR 响应结构合法但文本为空白时，仅记录脱敏告警并返回空结果，不触发 HTTP 502。错误和诊断记录只保留阶段、页码、计数、重试次数和耗时等脱敏信息；整页图、分类请求体和完整响应均在内存中处理。

## 实施阶段

### 第一阶段：页级标记与整页 OCR

1. **确认页级分类能力与通道 A/B 实测定案。** 查验 `systemone` 多标签响应协议与整页分类渲染尺寸；用合成样本及 47 页真实样本的第 5、9、13、16、18 页、典型证书页与普通页执行**通道 A（PaddleX 整页 OCR）vs 通道 B（直连 vLLM `8118`）** A/B 对照，记录分辨率、标签命中、误报、方向/展平影响、偶发 HTML 标签、单页/整份耗时及队列等待，据此确定最终补跑通道、标签枚举、阈值和整份耗时验收红线（SLO）；完成 `amd64`/`arm64` PDF 渲染库选型验证。
2. **实现依赖、两路编排与页级平级输出。** 新增 PDF 渲染依赖（更新 `pyproject.toml`/`uv.lock` 及按需调整 `Dockerfile`/`Dockerfile.ascend`），同步 CUDA/Ascend Compose、`.env*.template` 与 `tests/test_container_config.py`。实现输入层渲染/按需抽页/图像转码与客户端层分类/补跑/重试耗时统计；先在逐页 HTTP 入口验证正常路径、合法空白文本告警返回、双向取消、失败传播与双开关并行叠加，再接入整份、分段和图像入口。落实 `PageResult` 平级新字段、关闭态原样序列化、`validate_result.py` 及 API/架构文档更新（不改 CLI）。
3. **完成 T4 端到端验收。** 依部署工作流完成本地门槛、远端预检，**执行 `docker compose build --pull` 重建网关镜像**并更新整套容器；用同一 HTTP 入口对照开关关闭、仅开页级开关与双开关并行叠加结果，核对识别收益、补跑次数、重试次数、空白文本处理与整份耗时（对照阶段 1 SLO），更新 `.harness/operations/remote-state.md` 与 `.harness/workflows/remote-validation.md`。 [T4 部署与烟测](../../workflows/remote-deploy-and-smoke.md)

### 第二阶段：证件文本分段与元素分类

2026-12-08 已在 T4 的 1.8 与 PP-DocLayoutV4 上交付自动卡面定位和漏读补读，第 9 页 1.8 重复截断亦已于 `3afb823` 修复。2026-12-09 第二阶段已完成离线试切与默认关闭的请求级 HTTP 试接入（随 `6d14891` 上线 T4），现行焦点为人工核对真实页分段边界与决定是否转正。
[一期补读归档](../archive/2026-12-08-credential-ocr-fallback.md) · [第 9 页诊断计划](2026-12-08-credential-ocr-follow-up.md#1-定位第-9-页整页-ocr-截断)

在第一阶段验收后，针对已命中的页面做证件级划分。T4 的早期 1.6 测试中，第 9 页曾在一个整页 `ocr` 块中返回身份证正反面和毕业证书文字，其 `block_bbox` 覆盖整页。页标签可帮助缩小候选类型，单份证件的起止边界还需根据文本和可用的版面证据确定。

1. **确定分段技术路线与边界规则。** 进入二期前先明确采用确定性 Python 规则、额外模型还是坐标证据（若引入额外模型须单独评估架构边界、延迟与 PII 脱敏）。以整页 OCR 原文、换行、证件标题和字段组合为输入，对边界清楚的片段标记 `id_card` 或 `certificate`；同页可有多份同类证件，身份证正反面仅在有归属依据时归到同一元素。**当左右并排导致整页 OCR 行内文字交错时，直接回退交付完整页级文本**，不强行重排破坏原文。
2. **按原顺序兼容返回片段。** 在第一阶段接口确认时预先对齐二期扩展位（建议固定 `type: "text"`、`source: "ocr"`，增加可选 `document_type: "id_card" | "certificate"`，普通文字用无 `document_type` 的文本元素承接，避免二期改动 `type` 导致破坏性变更）。拼接所有 `text` 字段须得到第一阶段确认口径后的整页 OCR 原文（包括换行）。边界、归属或类型不明确时，保留第一阶段的单条整页文本。
3. **验证图文混排和字段交错。** 如果阅读顺序不足以确定边界，再评估 PaddleX 文本定位（`spotting`）作为坐标证据；需先在 T4 实测版本支持、单页耗时/token 上限与坐标质量作为评估否决条件，且未经明确要求不修改 `paddleocr-server/` 配置。 [PaddleOCR-VL Pipeline 参数](https://github.com/PaddlePaddle/PaddleOCR/blob/main/docs/version3.x/pipeline_usage/PaddleOCR-VL.md)

2026-12-09 离线试切已通过技术第 5／9 页脱敏结构对照。两页分别输出身份证双面和毕业证三个
标记片段，原序使用 `"".join(item.text for item in page_ocr_contents)` 可逐字恢复整页 OCR 原文。
请求级 HTTP 试接入已完成，默认关闭。正式发布前仍需人工核对真实页的分段边界与片段归属。
[阶段 2 实施及验收](../archive/2026-12-09-credential-ocr-implementation.md#2-小范围试验文本分段先过下游门控再决定是否试切) ·
[HTTP 证件文本分段试接入](../archive/2026-12-09-credential-segments-http.md)

## 验证与验收

| 验证项 | 自动化用例与通过条件 |
| --- | --- |
| 分类契约 | 合成普通身份证、电子证照、毕业或资质证书、同页多类和小尺寸证件影像；普通页、印章、照片及仅提及证件的正文页用于验证误报；核验整页分类分辨率与多标签枚举协议。 |
| 页面编排与双开关 | 常规解析与页面分类并行；无标签页补跑零次，每个命中页补跑一次，同页多标签仍为一次；分段乱序、单图和并发文档中页码准确且有序；`enable_id_card_ocr` 与 `enable_page_ocr` 同时开启时并行叠加互不覆盖；双向失败取消与渲染线程池退出后再清理临时目录。 |
| 上游协议与边界 | 覆盖选定补跑通道协议、缺必要端点立即 502、PDF 损坏/超大页防 OOM、图像 EXIF 旋转与 RGBA/TIFF 转码；分类超时/协议错误、OCR 超时/页数异常映射 502，总超时映射 504；**命中页返回合法空白文本时记录脱敏告警并返回空结果，不返回 502**；错误脱敏且重试单独计数。 |
| 输出与下游 | `PageResult` 平级新字段（`page_labels` 与整页 OCR 列表）与原页码一致；表格、坐标、`document_details`、`content_references` 及 `cross_page_tables` 不受污染；开关关闭时保留顶层 `"tips": null` 且不出现新字段；`tests/test_container_config.py` 覆盖 CUDA/Ascend Compose 与依赖同步。 |
| T4 真实样本与 A/B | 在 47 页样本中重点覆盖第 5、9、13、16、18 页及证书页和普通页，完成通道 A（PaddleX）vs 通道 B（直连 vLLM）实测对照；第 9 页被命中且号码与独立基准匹配；第 16 页被命中且补跑一次；第 18 页验证电子证照标签、补跑路径及偶发 HTML 检查；整份耗时满足第一阶段 SLO。 |
| 第二阶段证件元素 | 合成样本覆盖单证件、多类型、同类多份、正反面分离、正文夹杂及左右并排交错。可明确归属的身份证和证书各有独立元素；交错排版与边界模糊时回退整页文本；按原文顺序拼接后与原文及换行完全一致。 |
| 第二阶段真实对照 | 用第 9 页验证身份证和毕业证书同页时能否独立划分和分类。以两段的字段归属、段落完整性和自动回退结果验收。用下游实际消费验证新增标签。 |

- 使用预先给定字段值的合成样本做精确比对。真实样本中已有独立读数的字段可自动比对，OCR 一致性与号码校验码单独报告。生产分流仅依赖页标签。
- 记录整份文档页数、已分类页数、命中页数、逻辑补跑次数、空白文本告警次数、重试次数、各阶段耗时及整份耗时。用同一输入和 HTTP 入口对照开关关闭、仅开页级开关及双开关叠加结果，核对唯一命中页数与补跑次数相等、通道 A/B 耗时差异及共享队列等待情况。
- 实施交付运行 Harness 校验、Ruff 格式和静态检查、全量 Pytest。真实验证结果只保留在 `output/smoke/`，在内存中执行响应契约校验。 [真实响应验证流程](../../workflows/remote-validation.md)

## 进度记录

- 2026-12-07：已在 T4 验证第 9、16 页的三种 OCR 请求。页级 d3-flash 分类和整份文档延迟尚待验证。
- 2026-12-07：确认首版流程并登记计划，等待实施。
- 2026-12-07：计划通过 Harness 校验，Ruff 格式与静态检查通过，Pytest 109 项通过。
- 2026-12-07：核对第 9 页整页 OCR 返回的单个文本块，将证件片段划分和业务类型标记登记为第二阶段。
- 2026-12-07：完成计划评审并对齐方案口径：确定 `page_labels` 与整页 OCR 文本挂在 `PageResult` 与 `document_details` 平级；第一阶段增加 PaddleX 整页 OCR 与直连 vLLM 的 A/B 实测对照；命中页合法空白文本仅记录告警并返回空结果（不 502）；双 OCR 开关同时开启时并行叠加；不修改 CLI；补全 PDF 渲染依赖、双平台镜像重建及容器测试范围。
- 2026-12-07：T4 上三个服务的健康端点均返回 HTTP 200。真实重点页、普通页和六个合成场景完成 A/B。A 和 B（2048 像素）均匹配第 5、9、13、16 页的四个独立号码基准。第 18 页两通道均读出一条通过校验码的候选，字符值仍缺独立基准。B 在 1536 像素、与 A 同时压测时有一次读取超时。表格对照页的 B 响应有 HTML 标记，重点页未出现。
- 2026-12-07：T4 运行 47 页全量分类和合成对照。三个独立选择题在 1536 像素下完整返回，阈值应用后 7 页命中。第 5、9、13、16 页包含身份证标签，第 18 页包含电子证照标签。合成正文提及及表格/印章页未触发。已验证项目镜像源提供 Linux amd64 与 arm64 的 PDFium wheel，CUDA 和 Ascend 共用网关锁文件。
- 2026-12-07 完成首期实现与 T4 隔离端到端验收。47 页样本在关闭、仅开页级、双开关三个状态分别耗时 247.68、290.43、284.76 秒，三份响应通过契约校验。两个开启态均命中 7 页、补跑 7 次，四个独立号码基准全部匹配。上游分支已包含 1.8 升级，本次验收复用 T4 仍运行的 1.6 推理服务。 [T4 实测](../../operations/remote-state.md#2026-12-07-t4-cuda-页级-ocr-隔离验证)
- 2026-12-07 第 9 页的直连 vLLM 输出中，毕业证书位于两组身份证正反面字段之间。二期需要按字段和文本边界分段，正反面归属另行核对。
- 2026-12-09 完成第 9 页缩图恢复、阶段 2 文本分段离线试切与请求级 HTTP 试接入（`168af48`、`2825078`），并随 `6d14891` 上线 T4 生产网关。实测技术第 5、9 页各输出两条身份证片段与一条证书片段，第 5、9、13、16 页 `"".join` 拼接与关闭态整页 OCR 逐字一致，等待人工核对真实页分段边界后决定是否转正。 [T4 上线观测](../../operations/remote-state.md#2026-12-09-t4-cuda-证件-ocr-复核修补上线)

## 意外发现

- 第 9 页原有版面解析里出现过能通过校验码的 18 位候选，但与已建立的独立号码基准不一致。
- 第 16 页即使缺少 `IdCard` 结构化详情，普通正文也已读对号码。这些结果支持首版直接对所有命中页补跑，并将字段一致性和成本作为实测指标。
- T4 `paddleocr-vl-api` 启用 `SERVING_SERIAL_PIPELINE_CALLS = True`（单线程 FIFO 队列），若整页 OCR 回打 `/layout-parsing` 会与常规解析产生队头阻塞竞争；而 `useOcrForImageBlock=true` 在第 5、9、13、16、18 页均未召回证件标签，且返回含 `<div><img>` 的 HTML 包装、使第 18 页耗时升至 15.66 秒。

## 决策记录

- **输出落点**：在网关服务编排层从完整原页开始分类，分类与常规版面解析并行；`page_labels` 与整页 OCR 文本作为 `PageResult` 新字段与 `document_details` 平级，关闭时通过定制序列化保持原响应形状（保留顶层 `"tips": null`）。
- **补跑通道**：首版使用直连同栈 vLLM（`8118`，`"OCR:"`），长边上限 2048 像素，单文档补跑并发 2，单次逻辑补跑预算 100 秒（含一次允许的传输重试）。A/B 保留相同独立号码匹配，直连避免补跑进入 PaddleX 串行队列。47 页样本的页级开关开启态验收上限为 330 秒。
- **空白文本与失败策略**：命中页整页 OCR 响应结构合法但文本为空白时，仅记录脱敏告警并返回空结果，不触发 502；缺少必要配置、协议错误、上游失败或超时仍严格 fail-fast（HTTP 502/504）。
- **开关与入口范围**：仅向三个 HTTP 文档入口提供默认关闭开关（不改 CLI）；`enable_id_card_ocr` 与 `enable_page_ocr` 同时开启时并行叠加执行。
- **纯文本与职责分离**：网关将模型文本（包括换行和少量表格标记）作为纯文本字符串交付，生成的整页 OCR 项使用 `page_ocr_contents`。未来若启用 `useOcrForImageBlock`，归口到 `document_details` 的 `Picture` 元素。
- **参数定值与回归基线**：分类用单请求三个独立选择题，1536 像素长边上限，并发 4；实体证件、电子证照、证书阈值分别为 0.75、0.60、0.80。实体证件已命中时，电子证照同时命中需至少 0.75，降低同一证件的重复标记。第 9 页号码匹配和第 16 页补跑一次作为自动回归项。
- **二期兼容与回退**：在一期接口评审时预先对齐二期扩展位；在可明确归属的 OCR 片段上设置证件类型，左右并排交错排版或边界不清时回退交付第一阶段的页级整页文本。

## 恢复与回滚

遇到召回、响应契约或性能问题时，关闭请求级页级开关恢复原解析路径。修复后用相同样本和入口重跑对照，复核页码、补跑次数及上游失败行为。
第二阶段的分段和分类可单独停用，返回第一阶段的页级文本。

## 结果总结

## 结果总结

一期（页级分类与直连 vLLM 整页 OCR）、实体证件按需补读、`3afb823` 第 9 页缩图恢复以及默认关闭的第二阶段 HTTP 证件文本分段试接入（`enable_credential_segmentation`）均已随 `6d14891` 在 T4 CUDA 网关上线并通过实测；第 5／9 页分切所得片段可逐字无损拼回原文且结构化字段保持一致。本计划仅余正式转正前的人工真实页分段边界核对与下游消费确认。
[远端记录](../../operations/remote-state.md) · [补读交付归档](../archive/2026-12-08-credential-ocr-fallback.md) · [HTTP 分段试接入归档](../archive/2026-12-09-credential-segments-http.md)
