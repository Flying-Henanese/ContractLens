---
status: completed
owner: Codex
created: 2026-12-08
updated: 2026-12-08
scope:
  - src/pdf_parser/api.py
  - src/pdf_parser/config.py
  - src/pdf_parser/page_ocr.py
  - src/pdf_parser/credential_fallback.py
  - src/pdf_parser/service.py
  - src/pdf_parser/id_card_ocr.py
  - src/pdf_parser/clients
  - src/pdf_parser/ingestion
  - src/pdf_parser/normalization
  - src/pdf_parser/models.py
  - tests
  - compose.yaml
  - compose.ascend.yaml
  - .env.template
  - .env.ascend.template
  - README.md
  - docs/api.md
  - .harness/architecture
  - .harness/operations/remote-state.md
  - .harness/workflows/remote-validation.md
  - .harness/scripts/validate_result.py
supersedes:
  - 2026-12-07-page-level-document-ocr.md 第二阶段先从整页文本分段的实施顺序
  - .harness/architecture/invariants.md §仓库与部署边界第 3 条 页级 OCR 的调用路径（拟增加按需单页低阈值定位与候选子图复核）
  - .harness/architecture/invariants.md §输出与引用第 7 条 页级 OCR 的结果范围（拟增加平级可选字段 page_credentials）
blocked_by: []
---

# 身份证件漏读检测与按需子图补读

2026-12-08 归档。首批大陆居民身份证补读已部署，阶段 1–3 和 87 页性能复跑已完成。原阶段 4 的
证件扩展与质量验证，以及第 9 页截断和全局布局阈值对照，由后续活动计划跟踪。
[本期验收报告](../../reports/investigations/2026-12-08-credential-ocr-fallback-validation.md) · [后续活动计划](../active/2026-12-08-credential-ocr-follow-up.md)

## 目标与用户价值

保留 d3-flash 页级筛选和命中页整页 OCR。对实体身份证件页先检查应有字段是否读到，再用自动定位的
证件子图补读缺失或存疑的区域，并保持常规解析全局默认布局阈值 `0.5` 不变——仅在运行期判定内容漏读且
现有候选不足时，才对该页按需降阈值重发一次单页布局请求。最终在 `PageResult` 上形成三层清晰分工：
`document_details` 承接常规版面元素与旧子图增强，`page_ocr_contents` 保留整页 OCR 原文证据，
新增平级可选字段 `page_credentials` 按单面/区域平铺交付可核验的证件级结构化结果。首个端到端目标是
保留商务样本第 7 页原始页眉，经正常 HTTP 入口自动补读，身份证号码与独立原件基准逐位吻合。

首批交付覆盖大陆居民身份证。护照、台胞证按各自的字段和版式扩展。证书、执照和电子身份证明
继续使用现有页级路径，整张证书定位及结构化另行验收。原计划的多证件分段随证件区域和字段归属的
验证推进。 [一期与原二期计划](../active/2026-12-07-page-level-document-ocr.md)

## 实施前的事实与约束

| 范围 | 已在 T4 验证的事实 | 计划依据 |
| --- | --- | --- |
| 页级分类 | 87 页商务样本在 1.6 时的运行中，人工清单上的 14 页全部命中，无额外命中。切换 1.8 后，第 6、7 页各两次仍命中 `id_card`。 | 保留粗筛选。现有结果只支持样本内结论。 |
| 1.8 整页 OCR | 第 6 页两次核对的 8 个字段均吻合，包含 1.6 曾读错的有效期限。第 7 页两次均未读出卡面字段。保持整页尺寸和卡面不变，仅遮住页眉即可读对号码。 | 第 7 页是 OCR 漏读回归样本。验收使用未遮挡的原页。 |
| PP-DocLayoutV4 | 六页直接请求 `layout-parsing`。默认阈值 `0.5` 返回第 6 页正反面和第 7 页人像面。第 7 页国徽面分数 `0.4213`，请求用 `0.4` 返回两面，用 `0.3` 还返回分数 `0.3071` 的人像局部。 | 优先使用现有候选；消费默认候选后仍有漏读且缺证据面时，运行时仅对该页按需降阈值重发。`0.4` 双面效果目前仅在第 7 页验证。 |
| 自动子图回读 | 第 7 页 `0.4` 实际导出的两张子图经 1.8 OCR 后，人像面 6 个字段均吻合，国徽面的签发机关吻合、有效期限仍有差异。第 61、77、81、87 页在 `0.5` 和 `0.3` 下均无完整证书或执照子图。 | 将自动定位成功、字段覆盖和字段准确性分别验收。 |
| 大文档 | 1.6 上 87 页的分类和命中页 OCR 约 374.6 秒完成，常规版面解析尚未结束，整份请求达到 1200 秒上限后返回 504。1.8 整份尚待重测。 | 1.8 的 87 页现有页级基线前移至阶段 1，分阶段计时并评估总预算余量。 |

以上是 2026-12-08 在 T4 的观测。1.8 测试时网关为 `e9a9a7f`，推理端为
`PaddleOCR-VL-1.8-0.9B`，布局模型为 `PP-DocLayoutV4`。部署后的复跑结果见下方进度记录。
[远端运行与部署记录](../../operations/remote-state.md)

- 页级 `id_card` 是实体身份证件粗标签。原有子图分类另有通用 `id_card_offshore`，字段提取可复用，
  尚无页级流程中的护照、台胞证专用漏读判定。 [分类协议](../../../src/pdf_parser/clients/systemone.py) · [字段提取与校验](../../../src/pdf_parser/normalization/id_card.py)
- `extract_mainland_fields` 面向单张证件裁图实现：其 `side == "both"` 仅要求正面字段、`birth_date_mismatch`/
  `gender_mismatch` 仍返回 `valid`、`_split_fields` 只取首次标签且末标签贪婪捕获、`valid_period` 无格式校验，
  且缺标签时会全文检索任意 18 位数字。整页混合与多证文本不得直接套用该函数，须仅复用其底层原语，并保持旧 `IdCardDetail` 校验语义不变。
- 页级 OCR 和常规版面解析并行，按原页码汇合。当前 `parse_with_page_ocr` 在常规归一化后即丢弃原始响应；
  `ingestion/pdf.py` 尚无按页号随机抽取单页 PDF 的函数，`clients/paddlex.py` 尚不支持单次请求覆写 `layoutThreshold`。
  [服务编排](../../../src/pdf_parser/service.py) · [现有子图处理](../../../src/pdf_parser/id_card_ocr.py)
- 推理配置 `PaddleOCR-VL-1.8.yaml` 除 `seal=0.9` 外其余类别默认阈值为 `0.3`，当前网关请求以标量 `0.5` 全局覆写。
  T4 启用 `use_doc_unwarping=true`（UVDoc 非线性展平）且存在页面方向旋转（如第 87 页 `angle=270`），一期只使用
  PaddleX 返回的导出裁图，不做原页反投影裁剪。
- 保持 HTTP 三入口、CLI、旧 `enable_id_card_ocr` 的独立语义和默认值，以及现有文档失败策略。
  `tests/test_container_config.py` 要求所有 `page_ocr_*` 配置同步出现在 `compose.yaml`、`compose.ascend.yaml`、
  `.env.template` 与 `.env.ascend.template`。推理端版本、设备和 Pipeline 参数由现有部署管理。
  [API 契约](../../../docs/api.md) · [架构不变量](../../architecture/invariants.md)

## 实施阶段

### 1. 建立自动回归与比较基线

1. 用当前 T4 栈从原 PDF 内存提取第 6、7 页为 2 页 PDF，保留原始内容与方向。请求
   `/api/v1/documents/parse-split`，设置 `enable_page_ocr=true`、`enable_id_card_ocr=false`。
   接口返回 `page_num=1, 2`，由验收脚本维护与原第 6、7 页的映射。记录实际模型版本、标签、常规 `document_content`
   与整页 OCR 字段匹配，并在内存中执行契约校验。第 7 页无卡面值应能稳定观测。
2. 复现第 7 页阈值 `0.5`、`0.4` 和 `0.3` 的实际子图，并用第 6 页、普通含章页、证书对照页，以及
   47 页样本的第 5、9、13、16、18 页在 PP-DocLayoutV4（1.8）下做子图复测，避免 `0.4` 仅基于第 7 页 N=1 过拟合。
   同时：① 用 `systemone` 实测第 7 页 `0.3` 人像局部框、第 61 页二维码和第 77 页小图的分类输出；
   ② 验证单页低阈值回查请求能否通过请求参数关闭无关子模块或传按类阈值（不改 `paddleocr-server/`），记录耗时与裁图可用率。
3. **前移 87 页 1.8 基线**：在当前 T4 1.8 栈上用 87 页商务样本重跑现有关闭补读的页级基线（`enable_page_ocr=true`、
   `enable_id_card_ocr=false`），分阶段记录常规版面解析、d3 分类和整页 OCR 耗时及 1200 秒预算余量，早于阶段 3 识别总预算风险。
4. 建立离线合成样本，用预先给定的字段值和可见面作为真值。补充覆盖：混合身份证与证书交错同页（复现 47 页第 9 页场景）、
   合法空白整页 OCR、`d3` 误报 `id_card` 的普通正文页、90°/270° 旋转或双面拼接图，以及双源可靠读数冲突用例。
   真实商务文档和身份证图像保留在授权位置，实际请求和完整响应在内存中处理；脱敏报告只保留框、计数、字段是否匹配和阶段耗时。

### 2. 实现字段完整性检查与补读决策

1. **抽象独立的漏读判定器接口**，为第一阶段确定性规则与后续接入 `d3-flash` 灵活判缺（整页图对照整页 OCR 文本）预留扩展边界。
   一期规则仅复用 `normalization/id_card.py` 的底层原语（NFKC 归一化、字段标签、GB 11643 校验码与日期解析），不改变旧 `IdCardDetail` 校验语义，
   并显式补齐以下检查：
   - 补齐 `both` 场景的双面必需字段检查，将 `birth_date_mismatch`/`gender_mismatch` 纳入存疑/告警判定；
   - 为 `valid_period` 增加有效日期区间（合法日历日期且起止顺序合理）与“长期”格式校验；
   - 对行内、紧邻换行分隔、VLM 偶发 HTML 表格及多证/证书混合正文做区块切分与防末标签贪婪吞并回归，缺标签时禁止全文检索误抓非身份证 18 位数字；
   - 合法空白整页 OCR（命中 `id_card` 但 `page_ocr_contents == []`）直接判为全字段缺失并触发补读。
2. 明确**不引入常规正文 `document_content` 参与 `page_credentials` 漏读判定或交叉核对**，避免常规版面块噪声制造假冲突。
   按面别记录已读、缺失、存疑或无法确认：命中 `id_card` 的页面，只要仅读出标题、缺少必要字段、校验失败或存在有证据的未覆盖面即进入补读；
   单独国徽面按其自身字段验收；OCR 已读出一面但另一面是否存在无法确定时记录未知，再结合图像证据决定是否需要补读或低阈值重发。
3. **阶段 1/2 对照两种 `d3-flash` 可见面判断方式后再拍板**：
   - 方案 1：在全页初筛的同一次请求中增加「可见人像面」「可见国徽面」问题（评估整份文档开销及对现有 3 问题阈值/召回的扰动）；
   - 方案 2：保持全页 3 问题初筛不变，仅对命中 `id_card` 的页面追加一次轻量 `d3-flash` 细查（同步判断可见面、大陆/境外子类型及是否多证）。
   用单正面、单背面、双面、同页多证及仅标题样本对照召回、误报与延迟后再接入。页级答案仅辅助触发定位，多证件同页归属以区域证据为准。

### 3. 接入自动定位、按需回读和结果交付

1. 按原页码从常规解析内部结果提取最小候选数据，不把原始响应暴露给 API：在归一化边界只保留通过最小尺寸门槛的
   `img_in_image_box_*` 裁图字节与 `parsing_res_list` / `layout_det_res` 框元数据，非命中页及时释放以控制大文档内存。
   一期只使用 PaddleX 返回的导出裁图，不做原页反投影裁剪。`ingestion/pdf.py` 新增按页号随机抽单页 PDF 函数（经 `_finish_in_thread`
   执行保证取消时临时目录安全）；`clients/paddlex.py` 支持单次调用覆写 `layout_threshold`（同时覆盖 PDF `fileType=0` 和单图 `fileType=1`，
   错误统一使用脱敏 `safe_message`）。
2. **两步候选消费与运行期低阈值重发调度**：
   - 常规解析继续使用全局默认 `0.5`。常规版面解析与页级 OCR 汇合后，先消费 `0.5` 已有候选：优先结合 `parsing_res_list`
     过滤已被合并的局部框、抑制被大框嵌套包含的小框（如 `intersection / min_area >= 0.85`），几何筛查兼容 90°/270° 旋转与双面拼接图；
     若同时开启 `enable_id_card_ocr`，直接复用同框已有 `IdCardDetail` / 分类结果，避免对同一裁图重复调用 `systemone` 和 vLLM。
   - 消费完 `0.5` 候选并合入结果后，**若该页仍有缺失字段或有证据表明存在未覆盖的可见面**，且 `settings.layout_threshold > fallback_layout_threshold`
     （默认 `0.4`）且 `use_layout_detection=true`，才在**汇合后串行（并发 1）**对该页追加最多 1 次低阈值单页布局请求，避免插队挤占常规 PaddleX 队列。
   - 对低阈值新返回候选按精确坐标与 IoU（如 `>= 0.8`）去重，仅对新增有效候选执行证件分类与子图 OCR。
   - 每个命中页最多追加 1 次低阈值布局请求，每个选中区域最多 1 次逻辑 OCR 补读，传输重试单独计数。为单页低阈值布局设独立超时与单文档最大回查页数上限；
     子图补读 OCR 使用独立小 `max_tokens`（如 `512`–`1024`）与短超时（如 `15`–`30` 秒）并统一 `finish_reason` 校验；子图返回合法空白文本仅记脱敏告警并视为未补到字段（不返回 502），
     全部请求共享 1200 秒文档总预算。
3. **三级冲突判定与兜底占位**：
   - 规范化对齐：先对跨来源（整页 OCR 与子图 OCR）字段做 NFKC、空白/换行及日期分隔符规范化，规范化后一致视为交叉核对通过（`cross_checked`）；
   - 校验优先裁决：当一方格式/校验失败（如身份证号校验码错）而另一方校验通过时，采信通过方并保留原始告警证据，不记为冲突；
   - 可靠读数冲突：仅当双方均格式合法但规范化后值不同（如两个合法有效期限年份不同）时，标为 `verification_status="conflict"`、`needs_review=true`，对应字段置 `null` 并在 `conflicts` 保留双方候选值、来源与坐标（若有）。
   - 单次格式合法读数记为 `single_read_unverified`；命中 `id_card` 但最终无可用候选且字段全缺时，输出 1 条 `credential_type="unknown"`、`card_side="unknown"`、`source="none"`、`verification_status="incomplete"`、`needs_review=true` 占位记录，不返回空数组误导下游。
4. **冻结 `page_credentials` 契约、独立开关与配置同步**：
   - 在 `PageResult` 新增与 `document_details`、`page_ocr_contents` 平级的可选字段 `page_credentials`（**按单面/区域平铺、一期不生成 `group_id`**，按页内阅读顺序排列）。第 6 页（整页读齐）与第 7 页（子图补读）统一按面别拆分为平铺条目，仅在有明确单卡框时输出 `bbox`；非 `id_card` 命中页返回 `[]`。单条字段包括 `credential_type`、`card_side`、`source`、`bbox`（可选）、`fields`、`field_sources`、`validation`、`verification_status`、`needs_review`、`conflicts`（可选）。
   - `document_content`、`document_details`、`content_references`、`page_labels`、`page_ocr_contents` 及 `parse_time`（仅计常规解析及旧子图增强）语义完全保持不变；低阈值 `0.4` 新找回的裁图不反向修改 `document_details` 与 `content_references`；同时明确 `page_credentials` 与 `PageOcrContent.document_type` 占位字段的职责分离。
   - 三个文档 HTTP 入口新增三态查询参数 `enable_credential_fallback` 及环境变量 `PDF_PARSER_PAGE_OCR_CREDENTIAL_FALLBACK_ENABLED`（**默认 `true`**，随 `enable_page_ocr=true` 自动生效，**不改 CLI**）。`enable_page_ocr=false` 且未显式传补读参数时自然不生效；显式传 `enable_page_ocr=false&enable_credential_fallback=true` 返回 `HTTP 400`。关闭 `enable_page_ocr` 或关闭 `enable_credential_fallback` 时省略 `page_credentials` 字段（保持顶层 `"tips": null`）。上游协议错误、请求失败和文档总超时继续按 `HTTP 502` / `HTTP 504` fail-fast。
   - 新增 `page_ocr_*` 配置同步写入 `src/pdf_parser/config.py`、`compose.yaml`、`compose.ascend.yaml`、`.env.template`、`.env.ascend.template` 并通过 `tests/test_container_config.py`；同步更新 `.harness/scripts/validate_result.py`、`docs/api.md`、`README.md` 与 `.harness/architecture/invariants.md`；扩展 `service.py` 与 `page_ocr.py` 脱敏结构化日志指标（`layout_elapsed_ms`、`fallback_elapsed_ms`、`fallback_pages`、`low_threshold_layout_calls`、`fallback_crop_classified`、`fallback_crop_ocr_calls`、`fallback_retries`、`review_flagged_pages`）。

### 4. 按证件类型扩展、判缺演进与长文档复测

本节保留原阶段设计。87 页复测已完成，证件扩展与判缺演进转入[后续活动计划](../active/2026-12-08-credential-ocr-follow-up.md)。

- 按证件类型分派字段规则，先落地大陆居民身份证。护照验证资料页的姓名、证件号码、出生日期及到期日，可见机器可读区时按对应格式核对。台胞证按已验证的证件版本定义号码、有效期及预期字段。未能确定子类型的证件保留结构化可用字段/OCR 状态与 `needs_review=true`。取得实际样本后分别测 `d3` 召回、自动裁图和字段一致性，加入护照与身份证同页、旋转、同页多份以及仅正文提及证件的对照样本。
- 若确定性规则漏读判定在多证同页或复杂版式上召回不足，沿阶段 2 预留的判定器接口评估接入 `d3-flash`（仅限命中页、将整页图与整页 OCR 文本对照判断缺失内容），并独立验收延迟与脱敏边界。
- 在 T4 用 1.8 对照阶段 1 的 87 页基线启用按需补读复跑，分别计时常规版面解析、d3 分类、全页 OCR、低阈值候选定位和子图 OCR，记录超时、命中、补读、回查次数及重试。若整份交付仍受阻，另行评估分批保留页码或独立证件任务。长文档性能结果与两页 OCR 准确性分别验收。

## 验证与验收

| 用例 | 通过条件 |
| --- | --- |
| 第 7 页原样提交（两步补读） | `d3` 命中，整页文本判为字段漏读；先消费 `0.5` 人像面候选，因仍缺国徽面再串行追加 1 次 `0.4` 请求；人像面不重复 OCR，两面均平铺输出到 `page_credentials` 且身份证号码逐位吻合；`page_ocr_contents` 保留原始 29 字全文。以系统自动返回的裁图验收，背面有效期限与独立基准的匹配情况单独记录。 |
| 第 6 页及单面样本 | 第 6 页按正反面平铺输出到 `page_credentials`，字段原样吻合且**零次**额外布局或子图 OCR 请求。只有国徽面的样本按国徽面验收；已读人像面但漏读明确可见的国徽面时触发补读。 |
| 局部框抑制与混合页面 | 嵌套包含的人像局部框（`0.3`）、印章和二维码不作为完整证件；`0.5`/`0.4` 重叠框正确去重。正文仅提及时（及 `d3` 误报 `id_card` 的普通正文页）不失控触发补读或伪造证件。多证件、混合类型或多面并排时平铺顺序和来源可核验。 |
| 格式、空白与冲突 | 覆盖整页 OCR 合法空白文本触发补读、无可用候选返回占位 `needs_review=true`、号码校验失败、合法日期误读、长期、规范化假冲突消除、双源合法冲突（`conflicts` 保留双方候选）和类型未知。 |
| 入口、开关与兼容性 | 覆盖逐页、整份、分段和单图（含原页码、顺序、平铺输出及 `0.4` 补读不污染 `document_details`/`content_references`）。验证双开关关闭、只开旧增强、只开页级、`enable_credential_fallback=false`（省略 `page_credentials`）、`enable_page_ocr=false&enable_credential_fallback=true` 返回 `400`，以及双开关同启复用 `0.5` 同框结果。覆盖协议错误、子图空白告警、超时和任务取消。 |
| 证书、配置与契约 | 第 61、77、81、87 页维持现有整页 OCR 路径（`page_credentials == []`），候选图中的二维码和证书局部不替代原文。通过 `tests/test_container_config.py` 双平台 Compose/环境变量同步检查及 `validate_result.py` 契约校验。 |
| 性能与资源 | 阶段 1 先取得 87 页 1.8 现网基线；阶段 3/4 记录新增低阈值 PaddleX 请求次数、子图分类/OCR 次数、补读触发率、整份耗时及各阶段耗时。超过文档总预算时按现有语义返回 504。 |

开发时先跑距离改动最近的测试，再执行 Harness、Ruff 格式和静态检查、全量 Pytest。真实请求验证以
`validate_result.py` 和人工字段基准为准。涉及部署时核对远端工作区和实际版本，走项目的 Compose
工作流。 [本地门槛](../../workflows/change.md#验证和交付) · [远端验收](../../workflows/remote-validation.md) · [T4 部署](../../workflows/remote-deploy-and-smoke.md)

## 进度记录

- 2026-12-08 整理 T4 1.8 与 PP-DocLayoutV4 实测证据，登记后续计划。生产补读流程仍待实现。
- 2026-12-08 完成计划评审与核心设计对齐：确定保持全局布局阈值 `0.5` 与运行期两步按需降阈值重发；确定 `PageResult` 平级新增 `page_credentials`（按单面/区域平铺、一期不做 `group_id`、保留 `page_ocr_contents` 原文）；确定新增默认开启的三态开关 `enable_credential_fallback`；前移 87 页 1.8 基线至阶段 1 并补齐代码边界与配置同步范围。
- 2026-12-08 开工交接登记阶段 1 的输入。真实样本为用户提供的 `商务文件(1).pdf`，使用原文件或用户重新提供的
  附件。原件不进入仓库。若该会话无法读取原件，用合成样本推进离线工作并标明真实复测待完成。

- 2026-12-08 复查 T4 时 SSH 和三个 HTTP 端口一度无法建立连接，恢复后确认部署 `e9a9a7f`、
  `PaddleOCR-VL-1.8-0.9B` 和 `PP-DocLayoutV4`。在 `8888` 跑原样第 6、7 页和整份
  87 页 `parse-split` 基线，均通过输出契约。两页用时 2.95 秒，第 6 页八项吻合，第 7 页
  29 字整页 OCR 无卡面字段。87 页用时 80.93 秒，14 页命中，无重试。常规页面最大
  `parse_time` 为 74.606 秒，页级支路墙钟 70.072 秒。87 次分类和 14 次整页 OCR 的
  并发调用耗时之和分别为 202.272 秒和 46.087 秒。按端到端耗时计，1200 秒预算剩余 1119.07 秒。
- 完成 22 次直连布局对照。商务页第 7 页在 `0.5/0.4/0.3` 分别导出 1/2/3 张子图。
  人像局部被 d3 判为 `id_card`，置信度 0.446 低于接受阈值，仍通过包含关系过滤。
  第 61 页二维码和第 77 页小图均为 `other`；含章第 8 页两个阈值下均无证件候选。
  47 页技术样本在 `0.5→0.4` 下，第 5/9/13/16/18 页的导出数量分别为
  4→4、1→5、2→2、4→6、1→2。关闭印章等可选识别子模块仍取得第 7 页双面，此次未更快。
  JSON 按类阈值请求返回 200，但诊断未复现标量 `0.4` 的双面定位，生产回查采用标量阈值。
- 六个实体证件样本和一个仅标题样本完成 d3 可见面 A/B。两种方式在样本内的首次命中一致，
  前后面均判断正确，细查的单请求为 0.167–0.787 秒。混合证书样本出现低于 0.9 的多证误报。
  采用命中后按需细查，原三问保持不变，已读齐双面且常规候选已覆盖的页面跳过细查。
  多证高置信度仅限制无区域锚点的合并。
- 已完成网关实现和双平台配置。用本地新版网关连同一 T4 推理栈，确认第 7 页自动双面补读，
  身份号码逐位吻合，背面有效期限仍与独立基准有差异。第 6 页一度把页尾数字续接到完整日期
  区间，已修复数字字段的续行边界并加入回归。

- T4 已按 CUDA Compose 工作流部署网关提交 `f0818d5`。三个容器均健康，三个入口的 OpenAPI
  均暴露补读开关。单页合成 CLI 烟测通过。原样第 6、7 页关闭和开启补读分别用时 2.91 和
  5.79 秒，均通过契约。第 6 页八项字段吻合且零次额外布局或子图 OCR。第 7 页只触发一次
  `0.4` 单页回查，共两次子图 OCR，号码逐位吻合，其他六项字段吻合，背面有效期限仍有差异。
  原始 29 字页级 OCR、正文、详情、引用和页标签在两个开关状态下一致。
- 87 页启用补读用时 86.52 秒，较阶段 1 基线增加 5.59 秒，预算剩余 1113.48 秒。
  87 页齐全有序，14 个页级命中与基线一致，仅第 6、7 页生成实体身份证条目。日志显示
  常规版面支路 77.425 秒，页级支路 65.798 秒，分类和整页 OCR 的并发调用耗时之和为
  203.057 秒和 39.042 秒。补读 3.360 秒，含 1 次可见面细查、1 次低阈值布局（1.293 秒）、
  2 次子图分类（合计 0.172 秒）和 2 次子图 OCR（合计 0.796 秒），无重试。
- 技术样本第 5、13、16、18 页通过新版 HTTP 契约，前 3 页各返回两面身份证结果，第 18 页
  保留电子证照和证书整页结果。原第 9 页单独复跑，关闭与开启补读均在 19 秒左右触发现有
  整页 OCR 文本长度上限，按约定返回 502。该混合页的真实端到端验收仍待解决整页 OCR
  截断，离线混合文本用例通过。

脱敏证据与历史基线位于工作区的 `output/smoke/`。本次重跑使用
`t4-credential-fallback-baseline-short-2026-12-08.json`、
`t4-credential-fallback-baseline-long-2026-12-08.json`、
`t4-credential-fallback-layout-matrix-2026-12-08.json` 和
`t4-credential-fallback-d3-visibility-2026-12-08.json`。部署验收见
`t4-credential-fallback-final-short-2026-12-08.json`、
`t4-credential-fallback-final-long-2026-12-08.json`，技术样本见
`t4-credential-fallback-technical-*-2026-12-08.json`。

- `t4-page-ocr-business-2026-12-08.json` 记录 87 页分类结果和 1.6 整份超时。
- `t4-paddleocr-vl18-business-id-pages-2026-12-08.json` 记录 1.8 第 6、7 页的两次结果。
- `t4-paddleocr-vl18-business-p7-diagnosis-2026-12-08.json` 记录原页、遮页眉和手工裁图对照。
- `t4-pp-doclayout-v4-business-2026-12-08.json` 记录六页的布局框、不同阈值的真实裁图及第 7 页自动裁图回读。

## 意外发现

- 同一模型在相同尺寸的第 7 页整图上只遮住页眉，号码即可恢复，说明字段缺失可能是整块跳读。
  仅检查响应非空会把这种情况判为成功。
- 降低布局阈值能找回国徽面，也会引入被大框包含的局部人像框；`parsing_res_list` 会过滤该局部框但 `markdown.images` 仍会导出。实际裁图完整性和框包含关系需一起检查。
- 第 7 页自动补读读对了整串号码，但背面有效期限仍有差异。完整性、规则校验和原件一致性分别统计。

## 决策记录

- **低阈值策略**：常规解析保持全局默认 `layoutThreshold=0.5` 不变；仅在运行期判定命中页存在漏读且消费完 `0.5` 候选后仍有缺失字段或证据面时，于常规解析完成后串行对该页重发最多 1 次低阈值（默认 `0.4`）布局请求。任何全局默认值调整需跨样本证据。
- **输出契约**：在 `PageResult` 平级新增可选字段 `page_credentials`，按单面/区域平铺交付且一期不做 `group_id`（避免无共享主键且版面排布多变导致正反面错配）。`document_details`、`document_content`、`content_references` 与 `page_ocr_contents` 原文各自保持职责独立且不被 `0.4` 补读覆写。
- **独立开关**：提供环境变量 `PDF_PARSER_PAGE_OCR_CREDENTIAL_FALLBACK_ENABLED`（默认 `true`）与 HTTP 三态查询参数 `enable_credential_fallback`（随 `enable_page_ocr=true` 生效，不改 CLI）；显式 `enable_page_ocr=false&enable_credential_fallback=true` 返回 `HTTP 400`；关闭任一开关时省略 `page_credentials`。
- **漏读判定与可见面演进**：独立抽象漏读判定器接口，一期以确定性规则实现并预留后续接入 `d3-flash` 对照整页图与整页 OCR 文本灵活判缺的扩展口；阶段 2.3 的可见面判断先对照“全页初筛合问”与“仅 `id_card` 命中页追加细查”后再定案；不引入常规正文 `document_content` 参与 `page_credentials` 核对。
- **裁图坐标与冲突处理**：一期只使用 PaddleX 导出的裁图，不做 UVDoc 展平页面的原页反投影裁剪；跨来源比对先做格式规范化、再按校验通过优先、双方均合法不同才标 `conflict` + `needs_review=true`；质量状态与传输失败（502/504）按各自契约处理。

## 恢复与回滚

开始开发时先看 `git status --short`，保留其他会话已有的部署与远端记录。用原文件及上述基线启动验证，
并将新增命令、样本页码、结果和阻塞写回本计划。回滚按需补读时优先通过环境变量
`PDF_PARSER_PAGE_OCR_CREDENTIAL_FALLBACK_ENABLED=false` 或请求参数 `enable_credential_fallback=false`
立即停用补读并省略 `page_credentials`，退回一期页级 OCR 响应形状。若需恢复旧解析路径，可用现有请求参数
`enable_page_ocr=false`。每次回滚均复测开关、页码、输出和错误语义，推理模型和硬件拓扑沿用已部署配置。

## 结果总结

大陆身份证补读已在 T4 的 PaddleOCR-VL 1.8 和 PP-DocLayoutV4 上部署。166 项本地测试、
CUDA 和 Ascend Compose 配置检查、CLI 烟测及商务原件两页和 87 页输出契约均通过。
第 7 页在原有整页 OCR 保持 29 字的情况下，通过自动子图回读恢复正确身份号码。签发机关
吻合，有效期限为单次有效读数且与独立基准不同。第 6 页保持零次额外布局或子图 OCR。

第 9 页整页 OCR 截断是混排真实验收的剩余项。有效期限核验、截断诊断、全局布局阈值对照、
护照与台胞证专用规则及样本验收均转入[后续活动计划](../active/2026-12-08-credential-ocr-follow-up.md)。
