# 证件 OCR 开发与验收记录

按倒序（最新在前）记录各会话的功能实现、提交、验证结果和发现的问题，每次追加注明日期、版本和环境。真实样本只记录页码、计数、耗时和比对结论。

记录覆盖自 `2026-12-07` 页级 OCR 一期、`PaddleOCR-VL 1.8` 升级部署到 `2026-12-08` 实体证件按需补读、第 9 页截断恢复与有效期／字段复核治理，以及 `2026-12-09` 分阶段实施、视觉复核修补与 T4 上线的连续演进（更早的 `2026-11-30` 子图级 `enable_id_card_ocr` 增强另见对应归档与远端记录）。当前远端分支 `origin/codex/ascend-npu-colocated` 与 T4 现网统一 Compose 网关均运行 `6d14891`（使用 `PaddleOCR-VL-1.8-0.9B` 与 `PP-DocLayoutV4`）。

## 2026-12-09 分阶段实施、视觉复核修补与 T4 上线

### 实现与提交

按分阶段实施与复核修补路线依次推进阶段 1 基线上线、阶段 2 文本分段与 HTTP 试接入、阶段 3A/3B 有效期限视觉复核及三阶段复核修补，并最终推送部署至 T4 生产网关（各特性入口保持默认关闭，按请求显式开启）。 [分阶段实施归档](../../plans/archive/2026-12-09-credential-ocr-implementation.md) · [HTTP 分段试接入归档](../../plans/archive/2026-12-09-credential-segments-http.md) · [复核修补归档](../../plans/archive/2026-12-09-credential-ocr-review-fixes.md) · [T4 上线观测](../../operations/remote-state.md#2026-12-09-t4-cuda-证件-ocr-复核修补上线)

| 里程碑与提交 | 内容 | 交付状态 |
| --- | --- | --- |
| 阶段 1 基线上线<br>`6284b48`、`1c58e67`、`1ef83d0` | 落地大陆二代证有效期法定规则与签发年龄弱告警、更新验收文档；T4 从 `f0818d5` 更新至 `1c58e67` 并通过 47／87 页及第 6／7／9 页基线验收 | 已推送并部署至 T4（阶段 1 现网基线） |
| 阶段 2 文本分段与 HTTP 试接入<br>`ee185a3`、`3f57123`、`51d054a`、`c34e709`、`168af48`、`2825078` | 实现纯文本分段 `credential_segments.py`（`"".join` 无损拼接）及默认关闭的请求级参数 `enable_credential_segmentation`，完成第 5／9 页离线与隔离网关对照 | 已推送，随 `6d14891` 上线 T4（默认关闭） |
| 阶段 3A 已有单面 `bbox` 视觉复核<br>`2aee311`、`c1f5331`、`5846944` | 新增 `enable_credential_verification`、`field_verifications` 与单面宽高比过滤（1.35–2.25），完成商务第 7 页正例 `match` 与合法篡改负例 `mismatch` 隔离验收 | 已推送，随 `6d14891` 上线 T4（默认关闭） |
| 阶段 3B `0.5` 合问定位与按需单图补读<br>`19c1180`、`ce383fa`、`6594ffe`、`d6935fc`、`c2169ec` | 完成 111 次离线定位实验并确立任意置信度 `both` 阻断唯一归属；接入已读齐页 `0.5` 裁图定位、`mismatch` 单图补读与防反升级状态机（同错保持 `single_read_unverified` + `needs_review=true`） | 已推送，随 `6d14891` 上线 T4（默认关闭） |
| 复核修补与 T4 正式上线<br>`6d14891` | 修复签发机关 `cross_checked` 掩盖单读 `valid_period`、解耦多证页无坐标国徽面防误合并、改为仅实际发起 `systemone` 复核（且 JPEG 编码成功后）才计 `verification_pages`、归类目标补读重试至 `verification_retries` 并补空文本告警 | 已推送并部署至 T4（当前现网版本） |

### 验证结果

`6d14891` 通过本地四项门槛（`harness_lint.py`、`ruff format --check .`、`ruff check .` 与全量 **315 项 Pytest**）。T4 CUDA Compose 从 `1c58e67` 快进至 `6d14891` 后重建网关容器，三个容器均健康（`8888/openapi.json`、`8880/health` 与 `8118/v1/models` 均 HTTP 200），CLI 直连 `8880` 解析一页合成 PDF 用时 1.023 秒并通过严格契约。三个文档入口均包含复核与分段开关；经 `/api/v1/documents/parse-split` 执行的 11 次 HTTP 验收均返回 200，并在内存中通过严格契约和页序校验：

| 用例 | T4 正式上线实测结果（`6d14891`） |
| --- | --- |
| 技术样本 47 页（复核关／开） | 墙钟 `35.122 / 34.731` 秒（1200 秒预算余量 `1165.269` 秒）；开启态实际复核 4 页 6 次、耗时 `864.7 ms`，零复核重试与零目标补读；第 5 页 `match`，第 9、16 页 `unlocated`，第 13 页 `ambiguous` 进入人工复核；第 9 页 `1800px` 缩图恢复 1 次，保留双面与毕业证证据。 |
| 商务样本 87 页（关／开／关补读） | 墙钟 `84.048 / 83.732` 秒（关闭补读 `80.250` 秒，省略 `page_credentials`；开启态预算余量 `1116.268` 秒）；开启态实际复核 2 页 3 次、耗时 `391.3 ms`，零复核重试与零目标补读；第 6、7 页均 `match`（号码与有效期两端均与独立参照一致），第 7 页 `0.4` 回查 1 次补齐双面，第 61 页证书对照 `page_credentials` 为空。 |
| 技术第 5、9、13、16 页分段对照 | 开启 `enable_credential_segmentation=true` 后，第 5、9 页各识别两条身份证片段和一条证书片段；`"".join` 拼接所得整页 OCR 与关闭态逐字一致。 |

### 发现的问题与结论边界

| 发现 | 证据与处理 |
| --- | --- |
| 真实纠错率尚待人工真值 | 6 个真实页在 1.8 下未观测到 `valid_period` 真实错读，阶段 3A／3B 纠错验证仍基于跨引擎一致参照与内存合法篡改负例，真实纠错收益待人工真值或真实错读样本评估。 |
| 分段边界仍待人工逐字核对 | 请求级分段试接入默认关闭且原文可逐字无损拼接，正式转正前仍需人工核对真实页的分段边界与片段归属。 |
| 独立请求间偶发版面差异 | 技术第 36 页在两次独立全量请求间存在版面输出差异（与阶段 3B 隔离观测一致），页级 OCR 原文及标签一致。 |

### 脱敏记录索引

- 阶段 1–3B 验收：阶段 1 `output/smoke/t4-credential-ocr-stage1-2026-12-09.json`；阶段 2 `output/smoke/t4-credential-ocr-stage2-segments-2026-12-09.json`、`output/smoke/t4-credential-segments-http-2026-12-09.json`；阶段 3A `output/smoke/t4-credential-ocr-stage3a-2026-12-09.json`；阶段 3B `output/smoke/t4-credential-ocr-stage3b-location-2026-12-09.json`、`output/smoke/t4-credential-ocr-stage3b-2026-12-09.json`。
- `6d14891` 上线验收与脱敏结构样例：`output/smoke/t4-credential-ocr-review-fixes-6d14891.json`、`output/smoke/t4-credential-page-examples-6d14891.json`。

## 2026-12-08 身份证有效期校验与字段复核盲测

### 实现与提交

大陆二代身份证补读在 `page_credentials` 归一化时检查有效期。固定期限只接受 5／10／20 年，起止月日必须对应，2 月 29 日签发且到期年无该日时接受 2 月 28 日。长期有效仍可识别，有起始日期时签发年份须在 2004 年至运行当年之间。异常期限按字段缺失处理，进入现有按需补读流程。正反面可可靠关联且出生日期证据一致时，年龄档位不符只记 `valid_period_issue_age_mismatch` 弱告警，**不改变 `needs_review`（仍为 `false`）**；同页多证或两个独立子图无法证明同卡时不触发。旧 `IdCardDetail` 保留原提取和校验语义。 [有效期校验实现](../../../src/pdf_parser/normalization/credentials.py)

| 提交 | 内容 | 交付状态 |
| --- | --- | --- |
| `0d3b97f` · `docs(harness): 记录证件 OCR 字段复核结论` | 新建后续活动计划（含 P0–P3 优先级、P0 第 9 页诊断与 47／87 页验收记录、P1 复核结论与契约提案），归档一期补读计划并新建一期验收报告，同步更新页级计划、`remote-state.md` 及索引 | 2026-12-08 提交，后续随 `1c58e67` 推送并上线 T4 |
| `6284b48` · `fix: 校验证件 OCR 的身份证有效期限` | 有效期确定性规则、31 项新单测与既有回归（`credentials.py`、`test_credential_valid_period.py`、`test_page_ocr.py`）及根目录 README（同日伴随 `1c58e67` 记录 T4 1.8 部署与归档） | 2026-12-09 提交并随 `1c58e67` 推送上线 T4 |

### 验证结果

基于本地 `HEAD` `0d3b97f`（代码基线 `3afb823`，T4 隔离烟测执行于 `0d3b97f` 提交前）的当前工作区源码，通过 Harness、Ruff 格式与静态检查及 208 项 Pytest 测试。T4 隔离网关复用 PaddleOCR-VL-1.8-0.9B、PP-DocLayoutV4 与现有 systemone。商务第 6／7 页普通解析、同两页开启补读、技术第 5／9／13／16 页开启补读三次请求均返回 HTTP 200 并通过严格输出契约，耗时分别为 2.025／6.326／22.310 秒；6 个证件页均无额外有效期告警（`warnings` 为空），技术第 9 页整页 OCR 与常规正文均保留毕业证文本证据。真实样本图像、OCR 原文与字段值均在内存中处理。 [活动计划与验证数据](../../plans/active/2026-12-08-credential-ocr-follow-up.md#进度记录)

### 发现的问题与结论边界

| 发现 | 证据与处理 |
| --- | --- |
| 商务第 7 页差异来自验收参照漏解析 | 旧比较函数仅从参照解析到一端日期，对当前相同读数可复现 `differs`。还原两端日期后，两个独立 OCR 参照与生产裁图、180 DPI／2048 px、120–500 DPI 局部渲染和原生嵌图等共 12 种输入的读数均吻合。 |
| 技术样本仍有字段待独立确认 | 第 5、13、9 页各有 4 项直接吻合，另有 1 项出生日期与通过校验码核实的号码内日期吻合。第 16 页有 7 项直接吻合。第 5、13、9 页的姓名、性别、住址及第 16 页的住址未获得独立一致读数。本轮参照来自原件上的独立 OCR 交叉核对，人工真值仍缺。 |
| d3-flash 能辅助判错，卡面归属会影响结论 | 44 次只读盲测覆盖商务第 6／7 页、技术第 5／13／16 页的正确读数和单数字或单年份篡改，以及模糊、长期、多证和混排场景。假通过 0/27，假告警 1/15，无法确认 1/44；0.75 阈值试算下假告警降至 0/15、无法确认 4/44、检出 25/27 个负例。无明确目标的双卡对照曾被判为一致，置信度约 0.858。单次核验 HTTP 耗时 P50 为 97.9 ms，P95 为 204.9 ms。 |

d3-flash 的字段级图文核验目前仅完成独立盲测。生产链路中的 d3-flash 用于证件分类和卡面可见性判断。后续可在默认关闭的试点中，只核验能唯一定位的单面子图，优先检查有效期等无校验码字段。发现不一致或无法确认时交由人工复核。自动放行继续依赖既定独立证据，生产中的新增检出率须用同一批有独立真值的样本对照验证。 [复核契约及后续验收](../../plans/active/2026-12-08-credential-ocr-follow-up.md#p1-复核契约与隔离验收)

### 脱敏记录索引

- 商务第 7 页渲染对照与旧参照复现分别记录在 `output/smoke/t4-credential-p1-p7-render-2026-12-08.json`、`output/smoke/t4-credential-p1-p7-legacy-replay-2026-12-08.json`。
- 字段对照、d3-flash 盲测和隔离网关烟测分别记录在 `output/smoke/t4-credential-p1-field-baseline-2026-12-08.json`、`output/smoke/t4-credential-p1-d3-blind-2026-12-08.json`、`output/smoke/t4-credential-p1-gateway-smoke-2026-12-08.json`。

## 2026-12-08 技术样本第 9 页整页 OCR 恢复

### 实现与提交

首次整页 OCR 沿用生产配置，同时适用于 PDF（180 DPI、长边上限 2048）与单图输入，生成上限为 4096 token。只有 vLLM 返回 `finish_reason=length`、输出尾部明显重复、**且初次图像长边大于 1800** 时，网关才从源页以长边 1800 重新渲染（且重渲染后须实际缩小图像），在该页剩余 OCR 时限和整份文档预算内重试一次（**恢复请求不做网络层重试，`retries=0`**）。恢复结果须以 `stop` 正常结束且返回非空、非重复文本。网络错误、协议错误、非重复型截断和恢复 OCR 失败继续按原失败契约处理。恢复次数单独记入脱敏日志（`ocr_recoveries`）。 [页级 OCR 编排](../../../src/pdf_parser/page_ocr.py) · [vLLM 响应处理](../../../src/pdf_parser/clients/vlm.py) · [HTTP 契约](../../../docs/api.md#页级证件标记与整页-ocr)

| 提交 | 内容 | 交付状态 |
| --- | --- | --- |
| `3afb823` · `fix: 整页 OCR 重复截断时缩图恢复` | 网关缩图恢复、离线回归、README、API 契约和架构不变量说明 | 2026-12-08 提交（验收记录随 `0d3b97f` 入库），后续随 `1c58e67` 推送并上线 T4 |

### 验证结果

诊断基线使用 T4 网关 `f0818d5`，恢复验收使用隔离网关加载 `3afb823` 源码。两组均复用 PaddleOCR‑VL‑1.8‑0.9B、PP‑DocLayoutV4、PaddleX 3.8.0 和 vLLM 0.19.0。真实验收通过 `POST /api/v1/documents/parse-split`，在内存处理授权输入和完整响应。Harness、Ruff 格式与静态检查、176 项 Pytest 测试均通过。 [活动计划与验证记录](../../plans/active/2026-12-08-credential-ocr-follow-up.md#进度记录)

| 用例 | 隔离网关结果 |
| --- | --- |
| 技术原件第 9 页，证件补读关闭／开启 | 变更前分别为 18.976／18.960 秒，均返回 502。变更后为 20.868／20.850 秒，均返回 200 并通过严格契约，各恢复一次。身份证号码与独立原件 OCR 参照逐位一致。开启补读时交付双面 6／2 项字段，额外子图 OCR 为零。整页 OCR 和常规正文均保留毕业证文本证据。 |
| 完整技术原件 47 页 | 33.483 秒，HTTP 200，页序和严格契约通过。7 个命中页共发起 8 次整页 OCR 调用（仅第 9 页初次截断并缩图恢复一次），证件子图 OCR 为零。1200 秒预算余量为 1166.517 秒。 |
| 完整商务原件 87 页 | 79.080 秒，HTTP 200，页序和严格契约通过。14 次整页 OCR 均无截断或恢复，子图 OCR 共 2 次。变更前的同栈隔离基线为 79.318 秒，单次对照用于核对调用数和预算。 |

### 发现的问题与结论边界

| 发现 | 证据与处理 |
| --- | --- |
| vLLM 重复生成触发整份文档 502 | 同图直连输入 1273 token，输出达到 4096 token。820 个非空行中有 817 行相同，HTML 标签为零。提高上限到 6144 仍截断，耗时增至约 27.25 秒。 |
| 页面局部采样会改变识别结果 | 保持原分辨率只遮盖第二个印章框，或保持整页内容并改用长边 1800，均能打断循环。2048 与 1800 的输入 token 数相同，像素采样不同。实验将视觉触发因素缩小到该框覆盖区域，具体笔画尚未定位。 |
| `stop` 不能单独作为质量验收 | `repetition_penalty=1.2` 能结束生成，但号码未通过校验。长边 1800 的候选结果同时保留毕业证证据且号码匹配。该参数在本次样本上验证有效，其他重复截断页的恢复率待观察。 |
| 混排文本仍按整页交付 | 第 9 页保留身份证和毕业证文本，关键词顺序对照未得到固定的「人像面、毕业证、国徽面」顺序。独立参照验证了号码，证书逐字段真值和混排分段仍需确认。 |

本次沿用首轮布局 `0.5` 和按需单页 `0.4` 回查。商务第 7 页有效期参照的后续复核及字段级复核提案见[身份证有效期校验与字段复核盲测](#2026-12-08-身份证有效期校验与字段复核盲测)、[一期证件补读验收](2026-12-08-credential-ocr-fallback-validation.md)与[后续活动计划](../../plans/active/2026-12-08-credential-ocr-follow-up.md)。

### 脱敏记录索引

- 诊断、官方参数对照和单变量实验记录在 `output/smoke/t4-credential-ocr-p9-diagnosis-2026-12-08.md`。
- 第 9 页两态、完整 47 页和 87 页的验收分别记录在 `output/smoke/t4-credential-ocr-p9-recovery-http-2026-12-08.jsonl`、`output/smoke/t4-credential-ocr-p9-recovery-technical47-2026-12-08.jsonl` 和 `output/smoke/t4-credential-ocr-p9-recovery-business87-2026-12-08.jsonl`。

## 2026-12-08 大陆居民身份证按需补读一期交付

### 实现与提交

- 三个文档 HTTP 入口新增 `enable_credential_fallback`。页级 OCR 开启时默认启用补读，可独立关闭；`enable_page_ocr=false` 时显式传 `enable_credential_fallback=true` 返回 HTTP 400。响应以 `page_credentials` 按单面或区域交付字段、来源、坐标、核验状态和冲突证据，整页 OCR 原文由 `page_ocr_contents` 交付。
- 对实体证件命中页检查字段缺失和格式异常，必要时追加 d3-flash 卡面可见性细查。先消费常规布局 `0.5` 的已有裁图，仍缺证据时串行按需回查一次标量 `0.4`（默认每页最多一次、每文档最多 8 页，由 `PDF_PARSER_PAGE_OCR_FALLBACK_MAX_PAGES` 控制；子图 OCR 默认上限 768 token、单图超时 20 秒）。过滤嵌套局部图与重复框，复用旧子图增强的同框结果，只对新增有效区域发起补读。
- 按字段规范化并合并整页与子图读数，优先采用通过校验的值。两个有效读数冲突时保留双方证据并要求复核。同步 CUDA 和 Ascend 配置、响应契约校验、API 文档与离线回归。 [一期实施归档](../../plans/archive/2026-12-08-credential-ocr-fallback.md) · [接口契约](../../../docs/api.md#实体证件按需补读)

| 提交 | 内容 | 交付状态 |
| --- | --- | --- |
| `f0818d5` · `feat: add on-demand credential OCR fallback` | 按需补读编排、字段核验与合并、HTTP 开关、双平台配置、契约校验、测试及一期计划（含 87 页基线、22 次布局对照与 d3 可见面 A/B） | 已推送并按 CUDA Compose 工作流部署到 T4（当前现网版本） |
| `1218613` · `docs: record T4 credential fallback validation` | 补录 `f0818d5` 部署 T4 后的两页开关对照、87 页分阶段耗时、技术样本 5 页验收及 `remote-state.md` 更新 | 已推送（`origin/codex/ascend-npu-colocated` 当前提交），验收对应网关提交 `f0818d5` |

### 验证结果

T4 使用 PaddleOCR-VL-1.8-0.9B 与 PP-DocLayoutV4，通过 `POST /api/v1/documents/parse-split` 验收。一期通过 166 项 Pytest、Harness、Ruff、CUDA 和 Ascend Compose 配置检查及 T4 常规 CLI 烟测。 [一期 T4 验收报告](2026-12-08-credential-ocr-fallback-validation.md)

| 用例 | 结果 |
| --- | --- |
| 商务原件第 6 页 | 双面八项字段与独立参照一致，额外布局和子图 OCR 均为零。 |
| 商务原件第 7 页 | 保留原页眉和 29 字整页 OCR，一次 `0.4` 低阈值回查补齐双面，共两次子图 OCR。身份证号码逐位吻合，其余六项吻合，有效期当时记为差异（后续于 P1 确认系旧参照漏解析）。 |
| 商务原件第 6／7 页开关对照 | 同一新版网关关闭补读 2.91 秒，开启补读 5.79 秒，均 HTTP 200；正文、详情、引用、页标签和整页 OCR 原文一致。 |
| 商务原件 87 页 | 旧网关基线（`e9a9a7f`）关闭补读 80.93 秒，部署后（`f0818d5`）开启补读 86.52 秒（1200 秒预算余量 1113.48 秒）。均返回完整有序的 87 页，14 页命中并通过契约。仅第 7 页触发回查，补读支路实测 3.360 秒（含 `0.4` 布局 1.293 秒、两次子图 OCR 0.796 秒）。 |
| 技术原件第 5、13、16、18 页及第 9 页 | 第 5、13、16 页返回双面身份证，第 18 页保留电子证照与证书整页路径，均通过新版 HTTP 契约；第 9 页两态均在约 19 秒触发整页 OCR 长度上限返回 502（后于 `3afb823` 恢复）。 |

### 发现的问题与处理

| 发现 | 证据与处理 |
| --- | --- |
| 页尾数字误入身份证字段 | 第 6 页最初把页码拼进有效期限，误触发子图 OCR。修正数字字段的续行边界后，八项字段均吻合，额外调用归零。 |
| 第 7 页有效期限验收出现差异 | 一期报告曾判为差异。后续复现确认旧比较函数从独立参照漏解析了一端日期，补齐两端后读数吻合。格式检查、单次读数和独立核验继续分别记录。详见[有效期校验与盲测](#2026-12-08-身份证有效期校验与字段复核盲测)。 |
| 技术样本第 9 页触及整页 OCR 上限 | 一期补读开关两态均在约 19 秒返回 502。后续确认原图触发重复生成，并在 `3afb823` 的 T4 隔离验收中通过缩图恢复。详见[第 9 页恢复记录](#2026-12-08-技术样本第-9-页整页-ocr-恢复)。 |
| 降阈值增加非证件候选 | 第 7 页按类阈值请求返回 200，仍只导出一面。标量 `0.4` 找回国徽面，`0.3` 又引入局部人像。技术第 9 页从 `0.5` 到 `0.4` 的裁图数从 1 增到 5。现行策略为全局 `0.5` 加按需单页 `0.4`。 |
| d3 对混合页出现多证误报 | 身份证与证书同页时出现约 0.835 的多证投票，低于 0.9 门槛。同页多标签共享一次整页 OCR，多证提示用于约束缺少区域证据的字段合并。 |

后续字段级 d3 核验、护照和台胞证样本验收，以及布局阈值重开条件见[后续活动计划](../../plans/active/2026-12-08-credential-ocr-follow-up.md)。

### 脱敏记录索引

- 商务两页与 87 页上线前／后基线、布局矩阵、d3 可见面 A/B 及技术样本四页验收分别记录在 `output/smoke/t4-credential-fallback-baseline-short-2026-12-08.json`、`output/smoke/t4-credential-fallback-baseline-long-2026-12-08.json`、`output/smoke/t4-credential-fallback-final-short-2026-12-08.json`、`output/smoke/t4-credential-fallback-final-long-2026-12-08.json`、`output/smoke/t4-credential-fallback-layout-matrix-2026-12-08.json`、`output/smoke/t4-credential-fallback-d3-visibility-2026-12-08.json` 和 `output/smoke/t4-credential-fallback-technical-five-2026-12-08.json`。

## 2026-12-08 T4 CUDA PaddleOCR-VL 1.8 部署与摸底

### 实现与提交

推理配置切换至 `PaddleOCR-VL-1.8.yaml`，版面检测升级为 `PP-DocLayoutV4`，VLM 识别升级为 `PaddleOCR-VL-1.8-0.9B`，同步更新双平台 Compose、启动脚本、网关默认 `vlm_model` 及依赖镜像标签（CUDA 固定 `paddleocr3.8-nvidia-gpu` 与 `paddleocr3.8-nvidia-gpu-vllm0.19.0`，Ascend 固定 `paddleocr3.8-huawei-npu`，`paddleocr[doc-parser]` 约束为 `>=3.8.0,<3.9.0`）。`2026-12-08` 将 T4 仓库从 `fdfc0c1` 快进到 `e9a9a7f`（宿主机重启后 NVIDIA 驱动恢复为 `580.196.07`），从 `/nas_data/models/PaddleOCR-VL-1.8` 复制权重至共享 PaddleX 缓存（`model.safetensors` 逐字节一致，1,917,255,968 字节）并预置 `PP-DocLayoutV4`，构建网关镜像 `pdf-parser:vl18-e9a9a7f` 后经统一 CUDA Compose 切换上线（PaddleX 使用 GPU 0，vLLM 4 个 DP 副本使用 GPU 1–4）；保留 1.6 旧镜像、旧 `.env` 与模型缓存以便回退。 [T4 1.8 部署归档](../../plans/archive/2026-12-08-t4-paddleocr-vl18.md) · [远端部署观测](../../operations/remote-state.md#2026-12-08-t4-cuda-paddleocr-vl-18-部署)

| 提交 | 内容 | 交付状态 |
| --- | --- | --- |
| `1e1e5b8` · `feat(pipeline): upgrade to PaddleOCR-VL-1.8 with PP-DocLayoutV4` | 切换 Pipeline 配置、双平台 Compose、启动脚本、网关默认模型与文档至 1.8 与 PP-DocLayoutV4 | 已推送（2026-12-03），2026-12-08 部署到 T4 |
| `2ecee38` · `build(deploy): pin PaddleOCR 3.8 image tags and paddleocr dependency` | 固定 CUDA／Ascend 3.8 镜像标签与 `paddleocr[doc-parser]` 依赖版本，保留旧镜像回退 | 已推送（2026-12-03），2026-12-08 部署到 T4 |
| `1c58e67` · `docs(harness): 收口证件 OCR 验收记录与分阶段计划` | T4 1.8 部署归档计划与远端观测记录（`2026-12-08-t4-paddleocr-vl18.md`、`remote-state.md`） | 2026-12-09 随阶段 1 收口提交并推送上线 T4 |

### 验证结果

`e9a9a7f` 本地 Harness、Ruff 与 134 项 Pytest 通过；T4 三个容器均健康（`8888/openapi.json`、`8880/health` 返回 HTTP 200，`8118/v1/models` 声明 `PaddleOCR-VL-1.8-0.9B`，PaddleX 日志确认使用缓存中的 `PP-DocLayoutV4`），PaddleOCR／PaddleX 为 3.8.0、vLLM 为 0.19.0。

| 用例 | 结果 |
| --- | --- |
| 常规单页扫描 PDF 烟测 | CLI 直连 PaddleX 与网关 `/api/v1/documents/parse-split`（关闭证件与页级开关）均返回一页并通过 `validate_result.py`。 |
| 商务原件第 6／7 页（仅开页级 OCR） | `8888` 网关两次复测耗时 2.84／2.62 秒，均 HTTP 200 且通过契约，两页均命中 `id_card`。第 6 页八项字段全部与独立参照一致（修复了 1.6 读错有效期限的问题）；第 7 页整页 OCR 仍漏读八项字段。 |
| 商务第 7 页归因对照 | 同 1.8 模型仅遮挡页眉后身份证号码逐位吻合；按原像素裁出正反面后号码与住址吻合。 |
| PP-DocLayoutV4 商务 6 页阈值探针 | 直连 `8880/layout-parsing` 对照第 6、7、61、77、81、87 页：阈值 `0.5` 保留第 6 页双面和第 7 页人像面；第 7 页国徽面分数 `0.4213`，单页 `0.4` 保留双面，`0.3` 多出分数 `0.3071` 的局部人像框；回读 `0.4` 裁图恢复第 7 页号码与签发机关。其余四页证书／执照在 `0.5` 和 `0.3` 下均无完整子图。 |

### 发现的问题与处理

| 发现 | 证据与处理 |
| --- | --- |
| 第 7 页整页跳读需子图兜底 | 1.8 修复了第 6 页整页识别精度，但第 7 页整页 OCR 仍因页眉干扰整块跳读，说明不能仅凭非空文本判定成功。 |
| 确定 `0.5` 首轮 + `0.4` 单页回查路径 | `PP-DocLayoutV4` 全局 `0.5` 配合按需单页 `0.4` 可在避免引入局部人像误框的前提下召回第 7 页国徽面，直接确定了[按需补读一期](#2026-12-08-大陆居民身份证按需补读一期交付)的技术路径。 |

### 脱敏记录索引

- T4 1.8 部署烟测、商务第 6／7 页复测与 PP-DocLayoutV4 阈值探针分别记录在 `output/smoke/t4-vl18-gateway.json`、`output/smoke/t4-vl18-paddlex.json`、`output/smoke/t4-paddleocr-vl18-business-id-pages-2026-12-08.json`、`output/smoke/t4-paddleocr-vl18-business-p7-diagnosis-2026-12-08.json`、`output/smoke/t4-pp-doclayout-v4-business-2026-12-08.json` 和 `output/smoke/t4-pp-doclayout-v4-business-crops-redacted-2026-12-08.png`。

## 2026-12-07 页级证件标记与整页 OCR 一期交付

### 实现与提交

- 三个文档 HTTP 入口新增默认关闭的 `enable_page_ocr`（环境变量 `PDF_PARSER_PAGE_OCR_ENABLED`，不改 CLI），可与旧 `enable_id_card_ocr` 并行叠加；引入 `pypdfium2>=5.15.2,<6` 实现 PDF 逐页光栅化渲染（默认 180 DPI），图像输入执行 EXIF 方向矫正且多帧 TIFF 取首帧。
- 与常规版面解析并行执行：以长边 1536（并发 4）将完整原页提交 `systemone` `d3-flash` 做单请求三问多标签分类（实体身份证件 `id_card` 阈值 0.75、电子证照 `electronic_credential` 0.60 且与实体证件同时命中时提高至 0.75、证书／执照 `certificate` 0.80）；每个命中页只触发一次逻辑整页 OCR，直连同栈 vLLM `8118`（`"OCR:"`、长边 2048、上限 4096 token、并发 2、超时 100 秒、传输重试 1 次），绕开 PaddleX 单线程串行队列。
- 响应在 `PageResult` 上与 `document_details` 平级输出 `page_labels` 和 `page_ocr_contents`（关闭时省略并保留顶层 `"tips": null`）；命中页返回合法空白文本时记录脱敏告警并返回空列表而非 502；上游失败／缺配置返回 502、渲染／输入失败返回 400、1200 秒预算耗尽返回 504。同步 CUDA／Ascend Compose、`.env*.template`、`validate_result.py`、API 与架构文档及离线测试。 [页级 OCR 计划](../../plans/active/2026-12-07-page-level-document-ocr.md) · [T4 1.6 隔离验证](../../operations/remote-state.md#2026-12-07-t4-cuda-页级-ocr-隔离验证) · [HTTP 契约](../../../docs/api.md#页级证件标记与整页-ocr)

| 提交 | 内容 | 交付状态 |
| --- | --- | --- |
| `2bd2657` · `feat: add opt-in page-level document OCR` | 页级多标签分类、直连 vLLM 整页 OCR 编排、`pypdfium2` 渲染、平级响应契约、双平台配置与离线测试 | 已推送，2026-12-07 在 T4 隔离网关（复用 1.6 栈）验收通过，次日随 1.8 升级部署到 T4 |
| `e9a9a7f` · `test: record T4 page OCR acceptance` | 记录 T4 1.6 隔离端到端验收、远端观测、API 措辞修正及 `test_page_ocr.py`／`test_harness.py` 回归 | 已推送，作为次日 T4 1.8 升级的网关上线基线提交 |

### 验证结果

用 `2bd2657` 构建隔离只读网关（因当时宿主机重启前默认 NVIDIA runtime 存在 NVML 版本不匹配，以 CPU `runc` 启动并确认装载 `pypdfium2==5.15.2`），在 `contractlens_default` 网络复用 T4 运行中的 `systemone`、PaddleX 与 **PaddleOCR-VL 1.6**（远端仓库当时保持在 `fdfc0c1`）。同一份 47 页技术原件通过 `POST /api/v1/documents/parse-split` 验收，均满足 330 秒上限并通过内存契约校验。

| 用例 | 结果 |
| --- | --- |
| 技术原件 47 页（双开关关闭） | HTTP 200，247.68 秒，省略页级字段，输出契约通过。 |
| 技术原件 47 页（仅开页级 OCR） | HTTP 200，290.43 秒，47 页全量分类，命中 7 页／补跑 7 次，传输重试与空白结果均为零，输出契约通过。 |
| 技术原件 47 页（页级 + 子图双开） | HTTP 200，284.76 秒，命中 7 页／补跑 7 次，版面详情仍保留 2 条子图 `IdCard` 元素，输出契约通过。 |
| 重点页核验与常规回归 | 第 5、9、13、16 页号码与独立基准一致，第 18 页命中电子证照并读出通过校验码的号码；单页 `parse` 第 9 页返回 200（1.6 下依次识别出人像面、毕业证与国徽面）；T4 PaddleX 健康检查与单页合成 PDF CLI 回归通过契约。 |

### 发现的问题与处理

| 发现 | 证据与处理 |
| --- | --- |
| PaddleX 串行队列与图片块 OCR 限制 | T4 `paddleocr-vl-api` 启用 `SERVING_SERIAL_PIPELINE_CALLS=True`（单线程 FIFO）；`useOcrForImageBlock=true` 在第 5／9／13／16／18 页均未召回证件标签，且带 HTML 包装、使第 18 页耗时升至 15.66 秒。A/B 对照后定案由网关直连 vLLM `8118` 执行整页 OCR。 |
| 第 9 页混排原文待分段 | 1.6 下第 9 页在单条 `page_ocr_contents` 中返回正反面夹杂毕业证的整页文本，将证件片段划分归入[页级 OCR 计划](../../plans/active/2026-12-07-page-level-document-ocr.md#第二阶段证件文本分段与元素分类)二期跟踪。 |
| 1.6 推理栈在商务样本上的局限 | 后续在 1.6 上复测商务样本时出现 87 页整份超时与第 6 页有效期限误读，促成次日将 T4 升级至 [PaddleOCR-VL 1.8](#2026-12-08-t4-cuda-paddleocr-vl-18-部署与摸底)。 |

### 脱敏记录索引

- T4 1.6 隔离网关验收、多标签分类、A/B 对照与 CLI 回归分别记录在 `output/smoke/t4-page-ocr-gateway-2026-12-07.jsonl`、`output/smoke/t4-page-ocr-labels-2026-12-07.jsonl`、`output/smoke/t4-page-ocr-targeted-2026-12-07.jsonl`、`output/smoke/t4-page-ocr-modes-2026-12-07.json`、`output/smoke/t4-page-ocr-segment-shape-2026-12-07.jsonl` 和 `output/smoke/t4-page-ocr-legacy-cli-2026-12-07.json`。
