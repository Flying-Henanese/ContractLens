---
status: completed
owner: Codex
created: 2026-12-09
updated: 2026-12-09
scope:
  - src/pdf_parser/normalization/credential_segments.py
  - src/pdf_parser/normalization/credentials.py
  - src/pdf_parser/credential_fallback.py
  - src/pdf_parser/normalization/credential_crops.py
  - src/pdf_parser/clients/systemone.py
  - src/pdf_parser/page_ocr.py
  - src/pdf_parser/models.py
  - src/pdf_parser/config.py
  - src/pdf_parser/api.py
  - compose.yaml
  - compose.ascend.yaml
  - .env.template
  - .env.ascend.template
  - tests/test_credential_valid_period.py
  - tests/test_credential_segments.py
  - tests/test_page_ocr.py
  - tests/test_container_config.py
  - tests/test_harness.py
  - README.md
  - docs/api.md
  - .harness/scripts/validate_result.py
  - .harness/operations/remote-state.md
  - .harness/architecture/invariants.md
supersedes:
  - .harness/architecture/invariants.md §仓库与部署边界第 3 条与 §输出与引用第 7 条（仅在阶段 3 启用字段视觉复核并接入 HTTP 时：新增 systemone 字段级视觉复核调用与字段级核验证据，允许视觉 mismatch/unclear 触发 needs_review=true）
  - docs/api.md §实体证件按需补读 与 .harness/scripts/validate_result.py 中 needs_review 严格等于 status in {"incomplete", "conflict"} 的约束（仅在阶段 3 复核开关开启时扩展；关闭态维持原契约）
blocked_by: []
---

# 12 月 9 日证件 OCR 实施计划

## 目标与用户价值

按风险由低到高分三阶段推进证件 OCR 收口与演进：

1. **阶段 1（基线收口与 T4 交付，当日必达）**：将已通过隔离验证的第 9 页缩图恢复（`3afb823`）和身份证有效期确定性规则整理为干净提交，推送并按完整工作流更新 T4 现网、完成全量回归并回写远端状态。
2. **阶段 2（混排文本分段，先门控再试切）**：以下游对技术样本第 9 页与第 5 页现有输出的消费确认为 Go/No-Go 门控；仅当下游明确需要独立证件文本片段时，按定死的无损拼接与回退契约开展最小范围离线试切。
3. **阶段 3（字段视觉复核，先方案 1，验收通过后再推进方案 2）**：以大陆居民身份证 `valid_period` 为试点，分两步推进默认关闭的 `d3-flash` 字段级视觉复核：
   - **阶段 3A（方案 1，先行实施）**：仅对已进入补读且拿到明确单面 `bbox` 的卡面做后置只读视觉复核，不改动既有短路路径、不触发二次补读，以最低复杂度先打通复核客户端、高分辨率裁图转码、字段级证据模型、契约校验与脱敏指标，验证错读拦停（转 `needs_review`）能力；
   - **阶段 3B（方案 2，3A 验收通过后再推进）**：先通过离线脚本验证 `0.5` 常规布局裁图的「单请求合问面别 + 有效期」定位准确率，过关后再扩展到 `page_ocr` 读齐页的复核及视觉不一致按需单图补读，补齐防同错反升级状态机。暂缓主动触发 `0.4` 布局回查的方案 3。

本计划是分阶段实施执行单；阶段完成后归档本文件，并将稳定决策与验证结论回写至[证件 OCR 后续治理](../active/2026-12-08-credential-ocr-follow-up.md)（P0/P1 长期权威）和[页级 OCR 二期](../active/2026-12-07-page-level-document-ocr.md#第二阶段证件文本分段与元素分类)（文本分段长期权威）。

## 当前事实与约束

- **Git 与工作区基线**：制订计划时，本地 `HEAD` 为 `0d3b97f`（包含第 9 页截断修复 `3afb823`），远端分支 `origin/codex/ascend-npu-colocated` 停留在 `1218613`，T4 现网统一 Compose 网关运行 `f0818d5`（本地提交均未推送与部署，部署前以实查为准）。当前工作区同时包含两类未提交改动：① `valid_period` 确定性规则、测试与 `README.md`（[docs/api.md](../../../docs/api.md#实体证件按需补读) 尚待同步）；② 7 个 12-08 遗留 `.harness/` 文档与索引文件（彼此存在本地链接依赖）。详情见[开发日志](../../reports/investigations/2026-12-08-credential-ocr-development-log.md)。
- **混排页面与分段约束**：技术样本第 9 页（1800px 恢复后 `front_certificate_back_in_order=false`）和第 5 页均属于身份证 + 证书混排页，两页的 `page_ocr_contents` 与常规 `document_content` 均已保留证书正文，`page_credentials` 按单面交付结构化身份证字段。当前 [credential_fallback.py](../../../src/pdf_parser/credential_fallback.py) 使用 `"\n".join(...)` 拼接 `page_ocr_contents`，[models.py](../../../src/pdf_parser/models.py) 的 `PageOcrContent.document_type` 仅支持 `"id_card" | "certificate"`。
- **真实样本真值与裁图覆盖基线**：
  - 现有 6 个真实身份证页（商务第 6/7 页，技术第 5/9/13/16 页）在 `PaddleOCR-VL-1.8` 下的 `valid_period` 均与跨引擎独立参照一致（**真实模型错读数为 0**，商务第 7 页旧差异系一次性参照脚本漏解析一端日期）；且 `human_reference_available: false`（人工真值尚未补齐）。
  - 在常规 `0.5` 布局下：商务第 6 页导出 2 张完整单面卡图（但 [systemone.py](../../../src/pdf_parser/clients/systemone.py) 现有 `classify()` 不区分正反面），商务第 7 页因整页漏读已走 `0.4` 补读并拿到双面 `bbox`；技术第 9/16 页在 `0.5` 下无身份证单面裁图（仅 `0.4` 检出），技术第 5 页仅检出 1 个卡面框，第 13 页正反面粘连为宽框（多卡框按 [credentials.py](../../../src/pdf_parser/normalization/credentials.py) 剥离 `region_bbox`）。
  - `d3-flash` 字段级判断已有 44 次只读盲测（`0.75` 阈值下假通过 0/27、假告警 0/15、无法确认 4/44；无目标双卡图曾以约 `0.858` 置信度误判一致）。**严禁对无定位双卡图直接核验，也不得复用子图分类的 `336px` 缩略图尺寸。**
- **系统边界与契约约束**：沿用首轮 `0.5` 加按需 `0.4` 布局策略、1200 秒文档预算与 fail-fast 502/504 语义（[系统不变量](../../architecture/invariants.md)）。现行 [validate_result.py](../../scripts/validate_result.py) 强校验 `needs_review == (status in {"incomplete", "conflict"})`；任何新增 `page_ocr_` 前缀 `Settings` 字段均受 [test_container_config.py](../../../tests/test_container_config.py) 强校验，须同步更新 CUDA/Ascend Compose 与 `.env*.template`。真实图像、原文与字段值仅在内存中处理。

## 会话执行指引

本计划按 **4 个独立新会话** 串行执行（`阶段 1` → `阶段 2` → `阶段 3A` → `阶段 3B`）。每个新会话只需在首条消息中指定要执行的阶段编号（例如：`请按 .harness/plans/active/2026-12-09-credential-ocr-implementation.md 执行阶段 1`），无需重复粘贴长提示词。

### 通用执行约束

- **先读后做、严格定界**：每个会话开始时必须先阅读根 [AGENTS.md](../../../AGENTS.md) 与本计划全文，**仅执行用户指定的单个阶段，严禁越界提前实现下一阶段**。
- **遇门控必须暂停**：遇到下表规定的「中途确认点」时，必须停下并汇报脱敏结果，待用户明确回复确认后再在同一会话内继续，不得自行替用户拍板门控或越权推送/部署。
- **数据安全**：真实样本图像、OCR 原文和字段值仅在内存中处理，不落盘、不输出到日志或回复文本中。
- **收尾门槛与衔接**：每个阶段结束前必须通过本地 4 项交付门槛（`harness_lint`、`ruff format --check`、`ruff check`、全量 `pytest`；若 macOS 沙箱下 `tests/test_ascend_replicas.py` 无法访问 Docker Compose v2 CLI，须在具备 Docker CLI 权限的环境中跑通全量测试），并将本阶段提交 SHA、验收数据与结论回写本计划「进度记录」及对应文档，保证下一个新会话开箱即接。

### 分阶段边界与确认点

| 阶段 | 本会话必做范围 | 严禁越界 | 中途确认点（遇此暂停） | 收尾回写 |
| --- | --- | --- | --- | --- |
| **阶段 1** | 同步补齐 `docs/api.md` 有效期规则与弱告警说明；拆分为提交 A（运行时基线）与提交 B（7 个 `.harness/` 文档）并各自过本地 4 项门槛；推送后按统一 Compose 更新 T4（不重建镜像）；完成常规 CLI、商务第 6/7 页、第 9 页两态与 47/87 页全量回归 | 不进入阶段 2/3；不执行 `docker.sh build`；不将临时参照脚本提交到生产代码 | 提交 A/B 完成且本地门槛全绿后，**推送前先汇报两笔 SHA 与 diff 摘要**，待用户确认后再推送并更新 T4 | 回写 [远端状态](../../operations/remote-state.md) 与本计划进度记录 |
| **阶段 2** | 先用 T4 基线在内存核对技术第 9/5 页输出并整理脱敏结构对照；门控通过后再按 `"".join` 无损拼接契约与回退规则完成最小范围离线试切及 6 类合成用例验证 | 未经确认不写试切代码；不直接修改 HTTP 生产接口；不进入阶段 3 | **① 下游 Go/No-Go 门控前暂停**（汇报第 9/5 页现有覆盖，若确认无需分段则直接结束本阶段）；**② 离线试切完成后暂停**，待用户决定是否另开任务接入 HTTP | 更新本计划进度与决策记录 |
| **阶段 3A** | 实现方案 1：在 `_supplement_page()` 维护 `crops_by_bbox`，仅对 `mainland_id_card` + `back` + 已有单面 `bbox` + `single_read_unverified` + 非空 `valid_period` 发起至多 1 次 `d3-flash` 复核；建设共用底座（支持多 `questions` 的 `verify_credential_fields()`、高分辨率裁图编码、默认关闭开关 `enable_credential_verification`、`field_verifications`、`validate_result.py`/文档与双平台配置同步）；完成离线单测与 T4 隔离验证 | 不改动 `credential_fallback.py` 现有两条短路、`merge_reads()` 与 `_recheck()`；不复用 `336px` 缩略图；不提前实现 3B | 完成 3A 本地门槛与 T4 隔离回归（含商务第 7 页正例/合法篡改负例及无 `bbox` 页零调用验证）后**暂停**，汇报脱敏指标与新响应契约样例，待用户确认契约后再启动 3B | 更新本计划进度与结果记录 |
| **阶段 3B** | 仅在 3A 验收通过且契约确认后启动。先做 `0.5` 单请求双问（面别 + 有效期）离线定位验证；过关后再实现短路前有界定位、双开关复用 `legacy_cards`、不一致按需单图补读及防同错反升级（严禁升级为 `cross_checked`）的 4 条合并分支，完成全分支离线单测与 T4 隔离全量对照 | 严禁实现方案 3（不主动触发 `0.4` 低阈值布局回查）；严禁将 `both` 双卡框判为单面 `match` | **离线定位实验完成后先暂停**，汇报定位精度、双卡误判率与耗时，待用户确认过关后再改动生产编排代码 | 更新本计划与 [12-08 计划](../active/2026-12-08-credential-ocr-follow-up.md) 结论，完成后按约定归档 |

## 实施阶段

### 1. 收口现有修复并交付 T4 基线

- [x] **同步契约文档并拆分为两笔独立提交**：
  - 在 [docs/api.md](../../../docs/api.md#实体证件按需补读) 的 `page_credentials.validation` 字段说明中同步补充二代证 5/10/20 年或长期、2004–当年签发年份、闰日到期特例及弱告警 `valid_period_issue_age_mismatch`（不触发 `needs_review`）。
  - **提交 A（运行时基线）**：仅提交 `src/pdf_parser/normalization/credentials.py`、`tests/test_credential_valid_period.py`、`tests/test_page_ocr.py`、`README.md` 与 `docs/api.md`。商务第 7 页双端日期参照解析复核在内存或离线单测中完成，不将临时比较脚本混入生产代码。
  - **提交 B（Harness 文档与日志）**：统一提交剩余 7 个 `.harness/` 文档及索引文件（`remote-state.md`、12-08 归档与开发日志、12-08/12-09 计划及对应 `README.md`），避免部分提交导致本地链接断链。
  - 每笔提交各自运行完整本地交付门槛（Harness、Ruff 格式与静态检查、全量 Pytest）。
- [x] **推送并按完整工作流更新 T4 现网**：
  - 将本地 `3afb823`、`0d3b97f` 及提交 A/B 推送至远端分支并记录目标 SHA。
  - 按[远端部署流程](../../workflows/remote-deploy-and-smoke.md)只读预检 T4 分支与干净工作区，执行 `git pull --ff-only` 与 `bash scripts/docker.sh config` / `up` / `ps`。本次无 `pyproject.toml`、`uv.lock` 或 `Dockerfile` 变化，**不重建网关镜像**；核对三容器健康、实际加载提交与模型版本（`PaddleOCR-VL-1.8-0.9B`、`PP-DocLayoutV4`）。
- [x] **完成 T4 部署验收并回写远端观测**：
  - 执行常规 CLI 直连 PaddleX 烟测（`--no-enable-id-card-ocr`）并通过 `validate_result.py`；
  - 执行[证件专项烟测](../../workflows/remote-validation.md#实体证件按需补读专项烟测)：商务第 6/7 页两页补读开关对照（核对第 6 页零额外调用、第 7 页 `0.4` 回查补齐双面且双端有效期无异常告警）、技术第 9 页补读开关两态（1800px 恢复至多一次且保留双面与毕业证证据）、完整 47 页技术样本与 87 页商务样本；
  - 将新部署 SHA、服务健康与脱敏复测摘要回写[远端状态](../../operations/remote-state.md)。

### 2. 小范围试验文本分段（先过下游门控，再决定是否试切）

- [x] **前置 Go/No-Go 门控（下游消费对照）**：在内存核对 T4 技术样本第 5／9 页的三个输出字段。用户查看合成响应预览和拼接契约后，确认推进独立证件片段的离线试切。
- [x] **定死分段契约后开展最小范围离线试切（仅门控通过时执行）**：
  - **无损拼接与补读解耦**：按原文精确字符偏移切片，显式约定 **`"".join(item.text for item in page_ocr_contents) == raw_text`**（换行符归属对应切片，禁止生成空字符串 `""` 切片）；若后续接入运行时，须确保 [credential_fallback.py](../../../src/pdf_parser/credential_fallback.py) 直接消费分段前原文或改用 `"".join(...)`，避免现行 `"\n".join(...)` 在切片边界插入额外空行。
  - **边界与回退规则**：仅在 `page_labels` 命中对应类型时允许切出该类型片段；仅处理标题和相邻字段能唯一确定且在原文中连续的整行片段；允许身份证正反面被证书隔开时分别输出为独立 `document_type="id_card"` 切片，普通页眉/正文切片省略 `document_type`；`electronic_credential` 页暂不切分；行内左右交错、归属不清或无法按 `"".join` 逐字拼回原文时，整体回退为单条整页原文。
  - **离线对照集**：覆盖真实技术第 9 页、第 5 页，以及合成的边界清楚、正反面被证书隔开、左右交错、同类多份、页级误报纯正文提及和同页混排夹杂正文提及用例。
- [ ] **接入准入判定**：只有下游确认需要独立片段，且第 5/9 页与合成用例人工核对归属准确、歧义样本按预期回退、拼接逐字一致，才另开实施提交接入 HTTP；否则记录不接入原因，继续以整页 OCR 原文交付。

### 3. 分阶段推进字段级视觉复核（先方案 1，验证通过后再方案 2）

贯穿 3A / 3B 的**统一实验前提与运行超参约束**：

- **真值与指标解耦**：当前 `human_reference_available: false`。评测前先补齐 6 个真实身份证页 `valid_period` 的人工核对确认（若暂缺，须在报告中明确标注采用「跨引擎一致真值 + 合成篡改负例」而非「人工核对样本」）。**严格拆开两类指标**：
  - **拦停能力（3A / 3B 均测）**：使用清晰正例 + **可绕过确定性规则的合法篡改负例**（如 `2020-01-01–2030-01-01` 篡改为 `2021-01-01–2031-01-01`），统计正确检出、误报、无法确认、额外调用与耗时；
  - **补读辅助纠错能力（仅 3B 测）**：不得把「事后篡改 `page_ocr` 字符串 → 读清晰原裁图」的命中数当成真实自动纠正收益；在「冲突必入 `needs_review`、视觉一致不作自动放行依据」契约下，补读的价值是暴露冲突并将裁图候选写入 `conflicts` 辅助人工复核，真实纠错率须通过真实错读或图像级降质对照样本观测。
- **公共运行超参**：
  - 复核裁图不复用 `systemone_max_image_side=336`，采用原始导出裁图或专用复核长边上限（默认 `1024px` RGB JPEG）；
  - 默认判定置信度阈值设为 `0.75`（参考 12-08 盲测），低于阈值归一为 `unclear`；
  - 通过默认关闭开关 `enable_credential_verification`（环境变量 `PDF_PARSER_PAGE_OCR_CREDENTIAL_VERIFICATION_ENABLED=false`）控制，独立配置复核超时（建议 `10s`）、重试上限（`<=1`）与单文档复核页数上限（不与 `page_ocr_fallback_max_pages` 混用）；凡新增 `page_ocr_` 前缀 `Settings` 字段，须同步更新 CUDA/Ascend Compose、`.env*.template` 与 [test_container_config.py](../../../tests/test_container_config.py)；
  - 上游传输与协议错误沿用 fail-fast（HTTP 502 / 504），开关关闭时省略新增字段且响应与原契约完全兼容。

#### 3A. 方案 1：仅复核已有明确单面 `bbox` 的卡面（先行实施）

- [x] **最小闭环编排（零短路改动、零二次补读）**：
  - 保持 [credential_fallback.py](../../../src/pdf_parser/credential_fallback.py) 现有两条短路路径、`merge_reads()` 与 `_recheck()` 原封不动。
  - 在 `_supplement_page()` 中维护本次已读裁图的内存映射 `crops_by_bbox: dict[BBox, Crop]`，于结果收尾阶段仅对同时满足以下条件的条目发起至多 1 次 `d3-flash` 字段复核：
    1. `credential_type == "mainland_id_card"` 且 `card_side == "back"`；
    2. 已有明确单面 `bbox` 且 `bbox in crops_by_bbox`（如商务第 7 页等经过子图补读的卡面）；
    3. `verification_status == "single_read_unverified"` 且 `fields.valid_period` 非空（缺失或格式异常仍走既有按需补读；已 `cross_checked` / `conflict` / `incomplete` 跳过）。
  - 无明确单面 `bbox` 的 `page_ocr` 读齐页在方案 1 中直接跳过复核，不增加调用，也不因此置 `needs_review=true`。
- [x] **建设方案 1 与方案 2 共用的底座与契约**：
  - 在 [systemone.py](../../../src/pdf_parser/clients/systemone.py) 新增 `verify_credential_fields(...)`（采用支持单请求多 `questions` 的扩展形态，首期仅发 `valid_period` 单问，返回 `match | mismatch | unclear` 与置信度）；
  - 在 [credential_crops.py](../../../src/pdf_parser/normalization/credential_crops.py) 的 `Crop` 提供复核用高分辨率 JPEG 编码辅助（不走 `336px`）；
  - 在 [models.py](../../../src/pdf_parser/models.py) 为 `PageCredential` 新增可选字段级核验证据（如 `field_verifications`，关闭复核时 `exclude_if` 省略），记录字段视觉判定与置信度；保持卡面级 `verification_status` 继续反映 OCR 读数来源；当视觉判定为 `mismatch` 或 `unclear` 时置 `needs_review=true`，视觉 `match` 保留为辅助证据且不改变自动放行条件；
  - 同步更新 [validate_result.py](../../scripts/validate_result.py)（关闭复核保持原 `needs_review` 强等式；输出 `field_verifications` 时校验 `needs_review == (status in {"incomplete", "conflict"} or any 视觉 mismatch/unclear)`）、[docs/api.md](../../../docs/api.md#实体证件按需补读)、[invariants.md](../../architecture/invariants.md) 与双平台配置；
  - 在脱敏日志补充复核指标：`verification_calls`、`verification_match`、`verification_mismatch`、`verification_unclear`、`verification_ms`、`verification_retries`。
- [x] **3A 验证**：
  - 补齐离线单测（开关关闭/开启、`match`/`mismatch`/`unclear`、低置信转 `unclear`、无 `bbox` 跳过、`cross_checked` 跳过、配置同步及 502/504 失败传播）；
  - 在 T4 隔离网关复测：关闭开关响应与基线一致；开启开关在商务第 7 页（正确正例 + 合法篡改负例）上正例放行、篡改负例进入 `needs_review=true`；商务第 6 页与技术第 5/9/13/16 页调用数为零且零误报；47/87 页回归通过严格契约并记录耗时与预算余量；
- [x] **进入 3B 的门控**：3A 本地及 T4 隔离验收完成后，用户在新会话指定执行 3B，据此启动离线实验。

#### 3B. 方案 2：扩展至 `0.5` 裁图合问定位与不一致按需单图补读（3A 通过后实施）

- [x] **前置离线验证（先不改生产短路，先脚本测定位准确率）**：在商务第 6 页（`0.5` 导出正反面 2 框）、技术第 5/9/13/16 页（`0.5` 缺框/杂框/双卡合框）及合成多裁图上，离线验证 `d3-flash` 单请求双问协议（`card_face: front | back | both | other` + `valid_period_match: match | mismatch | unclear`）的定位精度、假阳性率与耗时。用户确认低置信 `both` 阻断唯一归属后继续实施。
- [x] **实现 `0.5` 裁图唯一定位与短路衔接**：
  - 仅在 `enable_credential_verification=true` 时，对 `page_ocr` 读齐（无 `bbox`、`single_read_unverified`、有合法 `valid_period`）且 `initial_crops` 非空的页面，在短路返回前执行有界 `0.5` 裁图合问定位（配置单页最多检查裁图数上限，避免杂图页请求膨胀）；
  - 集合级归属仲裁：
    - 恰好 1 张裁图高置信命中 `card_face == "back"` 且无 `both` 裁图 → 唯一定位，消费其 `valid_period_match`；
    - 0 张命中 `back`（如技术第 9/16 页 `0.5` 未导出背面）→ 记录字段核验状态 `unlocated`，**默认不因此将正常页强制标为 `needs_review`**（避免混排页大面积误报，是否升级复核以业务确认为准）；
    - ≥2 张命中 `back` 或存在任意置信度的 `both` 裁图（如技术第 13 页宽框）或已知 `multiple_visible=True` → 记录归属歧义 `ambiguous` 并转入 `needs_review`；
  - 兼容双开关叠加（`enable_id_card_ocr=true`）：若唯一命中裁图已在 `candidates.legacy_cards` 中完成 OCR，直接复用该读数进入合并，不重复调用 vLLM。
- [x] **实现视觉不一致按需单图补读与防反升级合并状态机**：
  - 当唯一定位裁图的 `valid_period_match == "mismatch"`、当前 `valid_period` 仅来自 `page_ocr` 且尚无同框 `legacy_cards` 读数时，仅对该单张目标裁图调用一次 `self.ocr.recognize_credential_crop(...)`（不重跑人像面及其他杂图），受既有子图超时与总预算约束；
  - 按 4 条完备分支合并，避免现有 [credentials.py](../../../src/pdf_parser/normalization/credentials.py) 规则吞掉告警：
    1. 补读出**不同的合法 `valid_period`** → 进入 `conflicts`、`fields.valid_period=None`、`verification_status="conflict"`、`needs_review=true`；
    2. 补读出**与 `page_ocr` 相同的合法 `valid_period`** → **禁止被原有双源一致规则升级为 `cross_checked` 放行**，保留视觉 `mismatch` 证据并强制 `needs_review=true`；
    3. 补读返回**空白、格式非法或未解析出唯一 `back` 读数** → 隔离异常读数（不凭空新增幽灵 `ambiguous` 区域），保留原 `page_ocr` 候选与视觉 `mismatch` 证据并强制 `needs_review=true`；
    4. 视觉判定为 `unclear` → 不触发补读，保留原候选与 `unclear` 证据并置 `needs_review=true`；视觉 `match` → 不触发补读，保留原值与辅助证据。
- [x] **3B 完整对照与上线评估**：全分支离线测试与 T4 关键页和 47／87 页全量对照通过。可保留默认关闭的按请求试用能力，正式发布另行确认。
- **明确暂缓项**：方案 3（`0.5` 找不到裁图时主动触发 `0.4` 串行布局回查）不在本计划范围内，继续维持「仅漏读才触发 `0.4`」的既有策略。

## 验证与验收

| 验收项 | 通过条件 |
| --- | --- |
| 阶段 1：基线交付 | 两笔提交各自通过 Harness、Ruff 与全量 Pytest；`docs/api.md` 与 `README.md` 同步；T4 常规 CLI 烟测、商务第 6/7 页开关对照、第 9 页两态（至多恢复一次且保留身份证与毕业证证据）、47/87 页全量回归均 HTTP 200 且通过 `validate_result.py`，`remote-state.md` 已回写。 |
| 阶段 2：文本分段 | 先完成下游对第 9 页与第 5 页的消费确认门控；若进入试切，明确边界的片段类型与标注一致，交错/归属不清/电子证照页返回单条原文，所有切片按 `"".join` 拼回与 OCR 原文逐字一致且不破坏补读输入。 |
| 阶段 3A：方案 1 | 仅对已有明确单面 `bbox` 的单读 `valid_period` 发起至多 1 次复核；商务第 7 页正例通过、合法篡改负例进 `needs_review=true`；无 `bbox` 的 `page_ocr` 读齐页（商务第 6、技术第 5/9/13/16）零额外调用、零误报；关闭开关与原响应完全兼容，双平台容器配置测试通过。 |
| 阶段 3B：方案 2 | 离线合问定位无双卡误判；`0.5` 裁图唯一定位在商务第 6 页生效、技术第 9/16 页稳定落入 `unlocated` 不误报、第 13 页双卡框正确判歧义；`mismatch` 仅对单张目标裁图至多补读 1 次，补读同错/空白/非法均强制保留告警并 `needs_review=true`（绝不反升级为 `cross_checked`）。 |
| 兼容、预算与失败 | 复核关闭时响应与调用数零变化；无关页及已 `cross_checked` 页零额外调用；单文档复核页数与单页裁图定位数有界可观测；47/87 页严格校验页序、正文、引用、预算余量及既有 502/504 语义。 |

本地执行 `uv run python .harness/scripts/harness_lint.py`、`uv run ruff format --check .`、`uv run ruff check .` 与 `uv run pytest --basetemp .pytest-tmp`。运行时代码变更通过后按[远端部署流程](../../workflows/remote-deploy-and-smoke.md)及[证件专项烟测](../../workflows/remote-validation.md#实体证件按需补读专项烟测)验证。真实图像、文本和字段值仅在内存处理，`output/smoke/` 只保留脱敏计数、匹配结论、版本和耗时。

## 进度记录

- 2026-12-09 核对工作区、现有两份 OCR 计划和开发日志，登记实施顺序、回退条件与验收要求。
- 2026-12-09 计划登记后通过 Harness、Ruff 格式与静态检查。全量 Pytest 为 208 项通过。
- 2026-12-09 复审并完善实施计划：拆分阶段 1 两笔提交并补齐 `docs/api.md` 与 T4 部署回归项；为阶段 2 增加下游 Go/No-Go 门控、第 5/9 双真实页对照与 `"".join` 拼接契约；将阶段 3 明确拆分为「先方案 1（已有单面 `bbox` 后置复核），验证通过后再推进方案 2（`0.5` 合问定位 + 不一致单图补读）」，补全同错防反升级状态机、超参与契约清单，并同步 12-08 计划提案。
- 2026-12-09 在计划中补充「会话执行指引」，将分阶段单会话边界、严禁越界项、中途确认暂停点与收尾回写要求固化入文档。
- 2026-12-09 阶段 1 运行时基线提交 `6284b48`，同步 README 和 API 契约。运行时基线文件集单独通过 Harness、Ruff 格式与静态检查、全量 Pytest（208 项）。Harness 文档提交 `1c58e67` 同样通过四项门槛。
- 2026-12-09 在内存中复现商务第 7 页旧参照只提取到一端日期，完整解析得到两端且通过有效期规则，无告警。本次本地复核未取得第二个引擎的独立一致读数，现网裁图读数将在发布验收时另行比对。
- 2026-12-09 用户确认后推送 `origin/codex/ascend-npu-colocated` 至 `1c58e67`。T4 工作区通过预检，从 `f0818d5` 快进至 `1c58e67`，统一 CUDA Compose 的三个容器均健康，沿用现有镜像。模型为 `PaddleOCR-VL-1.8-0.9B`，布局为 `PP-DocLayoutV4`。
- 2026-12-09 T4 常规 CLI 契约通过。商务第 6 页零额外调用，第 7 页一次 `0.4` 回查和两次子图 OCR 补齐双面，有效期两端与独立 OCR 参照一致，零告警。技术第 9 页开关两态各恢复一次，均保留双面及毕业证证据。技术 47 页耗时 33.111 秒，商务 87 页关闭和开启补读分别耗时 81.970 和 81.611 秒。全部网关请求均 HTTP 200，结果契约和页序检查通过。 [T4 验收记录](../../operations/remote-state.md#2026-12-09-t4-cuda-证件-ocr-阶段-1)
- 2026-12-09 阶段 2 在 T4 基线 `1c58e67` 上复跑完整 47 页技术样本。`parse-split` 开启页级 OCR 和按需补读，关闭旧证件子图增强。HTTP 200，耗时 33.229 秒，页序和严格结果契约通过。本地 Harness、Ruff 格式、Ruff 静态检查和全量 Pytest（208 项）通过。

  | 原件页 | `page_labels` | `page_credentials` | `page_ocr_contents` | `document_content` |
  | --- | --- | --- | --- | --- |
  | 5 | `id_card`、`certificate` | 人像面 6 字段、国徽面 2 字段 | 1 条整页文本（349 字符），有身份证双面及毕业证内容 | 有毕业证内容 |
  | 9 | `id_card`、`certificate` | 人像面 6 字段、国徽面 2 字段 | 1 条整页文本（332 字符），有身份证双面及毕业证内容 | 有毕业证内容 |

  两页的结构化双面均来自 `page_ocr`，状态为 `single_read_unverified`，`needs_review=false`，无单面 `bbox`。整页文本均未设置 `document_type`。两个文本通道均检出毕业证标题、毕业表述、学业信息和证书编号标签。此次用文本标志核对内容覆盖，未做逐字真值核验。脱敏统计见本地 `output/smoke/t4-credential-ocr-stage2-baseline-2026-12-09.json`。
- 2026-12-09 用户确认推进离线试切。实现提交 `ee185a3` 和边界修复 `51d054a` 提供纯文本分段入口
  `segment_credential_text(raw_text, page_labels)`，用原文偏移构造现有 `PageOcrContent`。
  评审后补齐了空字段、正文提及、证书尾部普通通知和行内交错的回归用例。六类合成场景及电子证照、
  标签门控、空输入等边界均通过（23 项专项测试）。Harness、Ruff 格式与静态检查通过，
  全量 Pytest 为 231 项通过。
- 2026-12-09 以 T4 `1c58e67` 的完整 47 页技术响应复核最终分段。网关返回 HTTP 200，34.956 秒，
  结果契约和页序通过。第 5 页依次切出国徽面、人像面、毕业证，第 9 页依次切出人像面、
  国徽面、毕业证。两页各有三条标记片段和三条普通文本，均可逐字拼回原文且无空切片。
  将卡面单独提取后的字段与基线 `page_credentials` 比较，两页双面均逐字段一致。两个毕业证
  片段均保留标题、毕业表述、学业信息和证书编号标签。真实页以脱敏结构核验，未完成逐字人工真值
  核对。脱敏统计见本地 `output/smoke/t4-credential-ocr-stage2-segments-2026-12-09.json`。
- 2026-12-09 阶段 3A 运行时代码提交 `2aee311` 和 `c1f5331`。通过规范与契约评审后，
  为视觉复核增加单面裁图形状过滤，并令严格校验器拒绝空证据和无单面坐标的证据。Harness、
  Ruff 格式、Ruff 静态检查和全量 Pytest（270 项，含真实 Compose CLI 配置检查）通过。
- 2026-12-09 T4 隔离网关从 `c1f5331` 启动，复用 `1c58e67` 现网推理服务。商务第 6／7 页
  复核关闭态与现网响应一致（排除 `parse_time`），复核调用为零。第 7 页正确候选判为
  `match`（0.969），合法篡改候选判为 `mismatch`（0.964）并进入人工复核。两次各调用
  一次，复核耗时分别为 117.6 毫秒和 71.4 毫秒，零重试，均沿用原有一次布局回查、两次子图 OCR。
  正例与独立 OCR 参照吻合。评测采用跨引擎一致参照和内存合成篡改负例，未取得人工真值。
- 2026-12-09 商务第 6 页及技术第 5／9／13／16 页无单面 `bbox`，零复核调用、零新增复核告警。
  技术 47 页和商务 87 页全量回归均 HTTP 200，页序、正文与引用等严格契约通过。耗时
  34.142／82.264 秒，1200 秒预算分别余 1165.858／1117.736 秒。常规 CLI 烟测通过，
  隔离网关已清理。 [T4 隔离验收及脱敏证据](../../operations/remote-state.md#2026-12-09-t4-cuda-证件-ocr-阶段-3a)
- 2026-12-09 阶段 3B 离线实验复用 T4 `1c58e67` 上健康的 `PP-DocLayoutV4` 和
  `vllm-sr/d3-flash`。从常规 `0.5` 布局读取网关原有筛选后的裁图，以 1024px 长边上限的
  RGB JPEG 在单次请求中询问面别和有效期。六张真实页的候选有效期使用跨引擎一致参照，真实
  裁图面别以两个独立 OCR 的卡面标志核对。合成对照在内存拼接卡面、加入杂图或遮挡字段。
  未取得人工真值，未调用单图补读，无法衡量真实纠错率。

  | 真实样本 | 每轮裁图请求 | 三轮定位结果 | 每页串行复核耗时中位数 |
  | --- | ---: | --- | ---: |
  | 商务第 6 页 | 2 | 唯一背面 | 243.4 ms |
  | 商务第 7 页（额外对照） | 1 | `unlocated` | 113.9 ms |
  | 技术第 5 页 | 2 | 唯一背面 | 227.5 ms |
  | 技术第 9 页 | 1 | `unlocated` | 106.0 ms |
  | 技术第 13 页 | 2 | `ambiguous` | 314.4 ms |
  | 技术第 16 页 | 2 | `unlocated` | 307.5 ms |

  首轮 93 次请求发现合成双背面合框的 `both` 置信度低于 `0.75`。扩展复测 111 次请求（真实
  39 次、合成 72 次，各条件运行三轮），零错误、零重试。单背面命中 39/39，非单背面误定位
  0/72；四分类严格命中 90/111（真实 30/39），低置信度弃权计入未命中。可读正确候选
  12/12 判为 `match`，合法篡改候选拦停 15/15，错用另一背面候选另有 3/3 检出。完全遮挡有效期的 6/6
  次返回 `unclear`。单次请求中位耗时 193.6 ms，P95 344.4 ms，最大 416.7 ms。

  `both` 统一应用 `0.75` 只检出 24/36 次，漏掉横排和竖排两种双背面合框。让原始 `both`
  只用于阻止唯一归属时，检出 36/36 次，其余 75 次未触发该规则；页面仲裁从 36/42 提高到
  42/42。双卡的字段原始 `match` 为 6/36，最高置信度 0.611，阈值后及仲裁后的双卡
  单面 `match` 均为 0/36。提请确认低置信 `both` 也记为 `ambiguous` 并转人工复核，单背面
  定位和字段判定仍使用 `0.75`。脱敏明细见本地 `output/smoke/t4-credential-ocr-stage3b-location-2026-12-09.json`。
  本地 Harness、Ruff 格式与静态检查、全量 Pytest（270 项）通过。生产编排、补读状态机和
  T4 隔离全量对照在此门控后开展。
- 2026-12-09 用户确认低置信 `both` 阻断唯一归属。运行时提交 `ce383fa`、`6594ffe` 和
  `d6935fc` 完成 3B。规范与契约评审确认原补读仍可交付额外卡面，已知多份身份证时相同的
  签发机关和有效期不足以关联无坐标读数。每页默认上限 4 张，候选过限时整组跳过并记
  `unlocated`。设上限为 0 可保留 3A。Harness、Ruff 格式与静态检查、全量 Pytest（302 项）通过。
- 2026-12-09 在 T4 隔离网关完成 `d6935fc` 对照。阶段 3B 的五个关键页中，商务第 6 页和技术
  第 5 页均唯一定位并判为 `match`，技术第 9／16 页 `unlocated` 且无告警，第 13 页双卡合框
  按预期转人工复核，其余关键页无新增告警。商务第 7 页继续走 3A，复核为 `match`。
  商务第 6 页的不同值、同错、旧 OCR 复用三次合法篡改对照均成功拦停。全量技术／商务开启态
  分别耗时 33.959／84.535 秒，复核调用 6／3 次，两份均无目标补读和复核重试。
  同一请求内正文、版面元素与引用核对一致，四份全量响应均通过严格契约和页序校验。常规 CLI
  烟测通过，隔离网关已清理。 [T4 验收记录](../../operations/remote-state.md#2026-12-09-t4-cuda-证件-ocr-阶段-3b)

## 意外发现

- 现有 6 个真实身份证页的 `0.5` 布局裁图差异明显：纯身份证扫描页（商务第 6/7 页）在 `0.5` 或既有漏读补读下均能拿到单面框，而混排/并排页（技术第 5/9/13/16 页）在 `0.5` 下存在缺背面框或双卡合框；因此不能对无裁图页面默认打 `needs_review`，也不宜直接跳过方案 1 一步到位改造短路逻辑。
- 现有 [credentials.py](../../../src/pdf_parser/normalization/credentials.py) 在双来源读数一致时自动升级为 `cross_checked`，且 [validate_result.py](../../scripts/validate_result.py) 强校验 `needs_review == (status in {"incomplete", "conflict"})`；阶段 3 必须显式处理「视觉 `mismatch` 但补读同错/空白」分支并同步更新契约校验器。
- 现有 6 个真实页在 1.8 下 `valid_period` 真实错读数为 0，且 `human_reference_available: false`；现场实施优先区分 OCR 漏读、分段错归属和验收参照错误。

## 决策记录

- **阶段 1 分离提交与部署基线**：运行时代码/测试/`README.md`/`docs/api.md` 与 12-08 遗留 `.harness/` 文档分两笔独立提交，推送后按统一 Compose 更新 T4（不重建镜像）并补全常规 CLI 与第 6/7 页烟测。
- **阶段 2 门控优先与无损拼接**：先以下游对第 9 页和第 5 页现有输出的消费确认为 Go/No-Go 门控；若推进试切，定死 `"".join` 无损拼接并与补读链路解耦，歧义或收益不足时交付整页原文。
- **阶段 2 离线实现边界**：只识别行边界与局部字段均有证据的片段。识别时允许归一化匹配，
  切片始终取自原文。真实页证件前后无明确归属的文字保留为普通片段。等待用户决定是否另开
  HTTP 接入任务，接入前仍需人工确认真实页边界。
- **阶段 3 按「方案 1 → 方案 2」渐进推进，暂缓方案 3**：
  - 阶段 3A（方案 1）先仅复核已有明确单面 `bbox` 的单读 `valid_period`，零短路改动、零二次补读，优先打通共用接口、高分辨率裁图转码、字段级证据模型与 `validate_result.py` 新契约；
  - 阶段 3B（方案 2）在 3A 验收且契约获下游确认后启动，先离线验证 `0.5` 单请求合问面别+有效期准确率，再接入生产短路前定位与不一致单图补读，严防同错反升级为 `cross_checked`；
  - 保持「视觉一致仅作辅助证据、不作自动放行依据；冲突与视觉告警均进 `needs_review`」的产品底线。
- **阶段 3A 叠加条件**：复核独立限额为每份文档默认 8 个合资格页，子图采用 1024px RGB JPEG、
  10 秒调用预算和最多一次传输重试。沿用既有 OCR 单面定位，对长短边比在 1.35 至 2.25 之外的
  框跳过复核，降低 OCR 只读出合框一面时的误调用风险。该几何过滤不能独立确认卡面数。
- **阶段 3B 归属条件**：仅扩展原有已读齐页的返回路径，保留多证或待补读页的原候选恢复。
  任意置信度的 `both` 阻断唯一归属。单背面定位和有效期判断使用 `0.75`，同页多证时若整页读数
  未独立定位，则保留 `ambiguous` 并进入人工复核。
- **计划治理分工**：本文件仅作阶段实施执行单，完成后归档并回写稳定结论至 `2026-12-08-credential-ocr-follow-up.md` 和 `2026-12-07-page-level-document-ocr.md`。

## 恢复与回滚

既有修复与各阶段实验分开验证和提交。T4 预检或验证失败时按远端部署工作流停止更新，记录具体状态与待复测项。分段试验可随时停用或恢复单条整页原文。字段复核通过默认关闭开关隔离：关闭开关即完全回到现有规则和按需补读；阶段 3B 如遇定位误报或延迟退化，可独立回退至阶段 3A（仅复核已有单面 `bbox`）而不影响共用复核底座。

## 结果总结

阶段 1 已验收。T4 运行 `1c58e67`，常规 CLI、关键页开关对照和 47／87 页全量回归均通过。
阶段 2 已完成基线对照和离线试切。用户确认后的 [HTTP 试接入](2026-12-09-credential-segments-http.md)
已通过 T4 隔离验证，正式发布仍待人工确认真实页的片段边界。
阶段 3A 已通过本地和 T4 隔离验收。复核默认关闭，开启后在合资格卡面返回
`field_verifications.valid_period`，视觉不一致或无法确认时将 `needs_review` 置为 `true`。
阶段 3B 已通过本地与 T4 隔离验收，默认关闭。五个关键页中两页唯一定位，两页未定位，一页因
双卡归属歧义进入人工复核。针对合法篡改候选，单图补读可补充冲突证据，同错继续保留告警。
真实纠错收益待人工真值或真实错读样本评估，现网继续运行阶段 1 的 `1c58e67`。
