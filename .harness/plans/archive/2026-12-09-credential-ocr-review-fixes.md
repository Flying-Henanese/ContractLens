---
status: completed
owner: Codex
created: 2026-12-09
updated: 2026-12-09
scope:
  - src/pdf_parser/credential_fallback.py
  - src/pdf_parser/normalization/credentials.py
  - .harness/scripts/validate_result.py
  - README.md
  - docs/api.md
  - .harness/architecture/invariants.md
  - tests/test_page_ocr.py
  - tests/test_harness.py
  - tests/test_credential_valid_period.py
  - .harness/plans/archive/2026-12-09-credential-ocr-implementation.md
  - .harness/plans/active/2026-12-07-page-level-document-ocr.md
  - .harness/plans/active/README.md
supersedes:
  - .harness/scripts/validate_result.py 中 `field_verifications` 仅允许 `verification_status == "single_read_unverified"` 的判定（扩展为允许 `verification_status == "cross_checked"` 且 `valid_period` 自身仅单一来源的场景）
  - src/pdf_parser/normalization/credentials.py 中 `multiple_visible=True` 下仍允许国徽面仅凭相同签发机关与有效期限无坐标合并的行为（统一改为 `multiple_visible=True` 禁止无坐标国徽面配对）
blocked_by: []
---

# 证件 OCR 三阶段复核修补计划

## 目标与用户价值

在将本地分支上的阶段 2、3A、3B 变更（`ee185a3..c2169ec`）推送并发布至 T4 前，以 **1 笔紧凑提交** 集中修复代码复核阶段发现的 **3 项高价值代码缺陷**，补齐对应回归测试，并在收尾时顺手更新 2 处计划文档引用防止后续会话重复建设：

1. **修复字段级单读漏检**：避免 `issuing_authority` 跨源一致把卡面升级为 `cross_checked` 后，导致同面仍为单来源读数的 `valid_period` 被悄悄跳过视觉复核；
2. **修复多证页无坐标国徽面误合并**：将 `multiple_visible=True` 禁止无坐标国徽面仅凭两字段配对的保护与 `verification_backs` 解耦，堵住半漏读、`0.4` 回查和 3A-only 路径下的误合并漏洞；
3. **修复复核预算饥饿与目标补读可观测性**：仅真实发起 `systemone` 复核请求时消耗 `verification_pages` 文档预算，并修正目标单图补读的重试归类与空文本告警日志；
4. **顺手文档收口**：更新 2 处滞后计划状态，避免后续会话误以为 HTTP 分段试接入尚未完成。

*(已确认范围裁剪：有效期告警卫生由下游自处理，本计划不做；阶段 2 `credential_segments.py` 当前默认关闭且安全回退，暂缓扩展容错正则。)*

## 当前事实与约束

- **基线状态**：当前本地分支 `codex/ascend-npu-colocated` 位于 `c2169ec`（领先 `origin/codex/ascend-npu-colocated` 14 笔提交），T4 现网仍运行阶段 1 基线 `1c58e67`。本地四项交付门槛（Harness、Ruff 格式与静态检查、全量 302 项 Pytest）均通过。
- **兼容性底线**：复核关闭态（`enable_credential_verification=false`）不得改变既有非多证正常页的输出契约；3A-only 模式（`PDF_PARSER_PAGE_OCR_VERIFICATION_MAX_CROPS_PER_PAGE=0`）不得对无 `bbox` 的 `page_ocr` 背面输出 `field_verifications`；所有 HTTP 响应均须通过 [validate_result.py](../../scripts/validate_result.py) 严格契约校验。
- **模块与安全边界**：不修改 `resources/`、`paddleocr-server/` 与 `credential_segments.py`；真实样本图像、OCR 原文与字段值仅在内存中处理，不落盘、不输出到日志或回复文本。

## 会话执行指引

本计划可在 **1 个独立会话** 中一次性完成并形成 1 笔干净提交（无需拆分阶段）。

- **执行入口**：新会话首条消息直接发送 `请按 .harness/plans/active/2026-12-09-credential-ocr-review-fixes.md 执行修补`。
- **先读后改、严格定界**：先阅读根 [AGENTS.md](../../../AGENTS.md) 和本计划全文，只实现下文 3 项代码修补、对应回归测试和 2 处文档收口；不要改动 `credential_segments.py` 或 `merge_valid_period_recheck()` 的告警逻辑。
- **确认点**：完成本地提交并通过 4 项门槛后**暂停汇报提交 SHA、新增测试项与验证结果**；未经用户确认，不执行 `git push` 或修改 T4 现网。
- **测试环境提示**：在 macOS 沙箱下运行全量 `pytest` 时，`tests/test_ascend_replicas.py` 依赖 Docker Compose v2 CLI，须在具备 Docker CLI 权限的环境中跑通全量测试。

## 实施阶段

### 1. 按「字段级单读」触发 3A 已定位国徽面视觉复核

- **改动文件**：
  - [src/pdf_parser/credential_fallback.py](../../../src/pdf_parser/credential_fallback.py)（`_verify_located_fields`）
  - [.harness/scripts/validate_result.py](../../scripts/validate_result.py)（`_validate_credentials`）
  - [docs/api.md](../../../docs/api.md#身份证有效期限视觉复核) 与 [.harness/architecture/invariants.md](../../architecture/invariants.md)
- **精确改动**：
  1. 在 `CredentialFallback._verify_located_fields()` 中，将原卡面级条件 `result.verification_status != "single_read_unverified"` 替换为字段级单读判定：
     - 仅允许 `result.verification_status in {"single_read_unverified", "cross_checked"}`（`incomplete` / `conflict` 已需人工复核，继续跳过）；
     - 计算 `period_sources = {item.source for item in result.field_sources.get("valid_period", [])}`，**仅当 `len(period_sources) == 1` 时发起视觉复核**；若 `valid_period` 本身已有 `page_ocr` 与 `crop_ocr` 两个来源（`len == 2`），继续跳过，零额外调用。
  2. 在 `validate_result.py::_validate_credentials()` 的 `else` 分支中，将 `status == "single_read_unverified"` 扩展为：
     ```python
     period_source_kinds = {
         entry["source"] for entry in sources.get("valid_period", [])
     }
     _expect(
         "bbox" in credential
         and bool(fields.get("valid_period"))
         and (
             status == "single_read_unverified"
             or (status == "cross_checked" and len(period_source_kinds) == 1)
         ),
         f"{item_path}.field_verifications requires a located single-read period",
     )
     ```
     注意：当 `status == "cross_checked"` 且 `valid_period` 已具备 2 个来源时，校验器仍必须拒绝出现 `field_verifications`。
  3. 在 `docs/api.md` 与 `invariants.md` 中补充说明：按需补读已定位单面 `bbox` 后，只要 `valid_period` 仍为单来源读数（即便同面签发机关已跨源核对），仍对其执行一次视觉复核。

### 2. 解耦多证页国徽面防误合并逻辑，覆盖半漏读与 `0.4` 回查路径

- **改动文件**：
  - [src/pdf_parser/normalization/credentials.py](../../../src/pdf_parser/normalization/credentials.py)（`merge_reads`）
  - [src/pdf_parser/credential_fallback.py](../../../src/pdf_parser/credential_fallback.py)（`_supplement_page`）
- **精确改动**：
  1. 在 `merge_reads()` 中移除 `keep_unlocated_backs` 参数，直接将 `allow_unlocated_pair` 改为：
     ```python
     allow_unlocated_pair = not (multiple_visible and read.side == "back")
     ```
     从而在所有 `multiple_visible=True` 场景下（无论人像面是否漏读、裁图来自 `0.5` 还是 `0.4`、复核开关开或关），均禁止无坐标 `page_ocr` 国徽面仅凭相同签发机关 + 相同有效期限与裁图合并为 `cross_checked`，统一保留双方独立条目并标记 `ambiguous=True`（`ambiguous_region_association`、`needs_review=True`）。
  2. 在 `CredentialFallback._supplement_page()` 中移除 `keep_unlocated_backs` 变量；在 `_verify_located_fields(...)` 之后，改为当 `can_verify and self.settings.page_ocr_verification_max_crops_per_page > 0 and visibility.multiple` 时，对剩余 `_unlocated_page_backs(results)` 调用 `self._record_ambiguous(unresolved)`：
     - 半漏读多证页与 `0.4` 回查多证页中未定位的 `page_ocr` 背面均可获得 `field_verifications.valid_period = {"decision": "ambiguous"}`；
     - `page_ocr_verification_max_crops_per_page == 0`（3A-only 模式）与复核关闭态继续不输出 `field_verifications`，保持 3A 契约兼容。

### 3. 修正 `verification_pages` 预算计数与目标单图补读可观测性

- **改动文件**：[src/pdf_parser/credential_fallback.py](../../../src/pdf_parser/credential_fallback.py)（`_supplement_page`、`_verify_page_backs`、`_recheck_valid_period`、`_ocr_crop_text`）
- **精确改动**：
  1. **仅真实发起 `systemone` 复核请求时消耗 `verification_pages` 预算**：
     - 在 `_verify_page_backs()` 中，将 `self.metrics.verification_pages += 1` 从函数入口移至 `len(results) != 1` 与 `len(crops) > max_crops_per_page` 两个零调用早退分支之后（即 `for crop in crops:` 循环前）；
     - 在 `_supplement_page()` 的多证未定位收尾分支中，移除无模型调用时的 `self.metrics.verification_pages += 1`（与 `_verify_located_fields()` 仅在真实发起调用前计页的语义保持一致）。
  2. **修正目标单图补读重试归类与空文本告警**：
     - 为 `_ocr_crop_text()` 增加可选回调参数 `on_retry: Callable[[], None] | None = None`（默认仍为 `self.metrics.retry`），`_recheck_valid_period()` 调用时传入 `on_retry=self.metrics.retry_verification`，使目标补读的传输重试正确计入 `verification_retries` 而非 `fallback_retries`；
     - 在 `_recheck_valid_period()` 拿到 `text` 后，若 `not text.strip()`，记录与 `_read_crops()` 一致的脱敏告警 `_LOGGER.warning("credential_fallback request_id=%s empty_crop_text page=%d", self.request_id, page_num)`。

### 4. 收尾顺手同步 2 处文档引用

- [.harness/plans/archive/2026-12-09-credential-ocr-implementation.md](../archive/2026-12-09-credential-ocr-implementation.md)：勾选阶段 2 第 104 行 `- [x] **接入准入判定**`，注明已完成请求级 HTTP 试接入并归档，正式发布仍待人工确认真实页边界。
- [.harness/plans/active/2026-12-07-page-level-document-ocr.md](../active/2026-12-07-page-level-document-ocr.md)：更新 `updated: 2026-12-09`，在第 85–88 行补链 [HTTP 证件文本分段试接入](../archive/2026-12-09-credential-segments-http.md)，同步更新 [.harness/plans/active/README.md](../active/README.md) 中该计划的最后更新日期。

---

## 回归测试详细规格

以下全部新增测试均使用离线 `respx` mock 或纯函数输入，不访问真实远端服务；所有 HTTP 回归测试均同步调用 `.harness/scripts/validate_result.py` 的 `validate(response.json())` 验证输出与严格契约一致。

### 1. 修补项 1 回归测试（字段级单读复核）

| 测试文件与函数名 | 构造场景与输入 | 关键断言 |
| --- | --- | --- |
| [tests/test_page_ocr.py](../../../tests/test_page_ocr.py)<br>`test_visual_verification_still_runs_when_other_back_field_is_cross_checked` | 参数化 4 组用例，均开启 `enable_credential_verification=True`、提供单面裁图 `(10, 100, 180, 200)`：<br>① `page_ocr` 含有效 `签发机关 测试公安局` + 非法 `有效期限 2020.02.30-2030.01.01`；`crop_ocr` 含同机关 + 合法 `2021.01.01-2031.01.01`；`d3` 判 `mismatch(0.95)`。<br>② 同 ①，但 `d3` 判 `match(0.96)`。<br>③ 反向单读：`page_ocr` 读齐机关 + 合法期限（且多出 1 张杂图触发进入补读），`crop_ocr` 读出同机关但漏读/读坏期限；`d3` 判 `mismatch(0.94)`。<br>④ 对照组：`page_ocr` 与 `crop_ocr` 对机关和期限均读出相同合法值。 | ① `verification_status == "cross_checked"`，`field_sources["issuing_authority"]` 含双源、`field_sources["valid_period"]` 仅含 `crop_ocr`，`field_verifications["valid_period"] == {"decision": "mismatch", "confidence": 0.95}`，`needs_review is True`，复核调用 `1` 次，`validate()` 通过。<br>② 同 ① 状态，但 `decision == "match"`、`needs_review is False`、`validate()` 通过。<br>③ `field_sources["valid_period"]` 仅含 `page_ocr`，`verification_status == "cross_checked"`，复核调用 `1` 次，`needs_review is True`，不触发额外 OCR，`validate()` 通过。<br>④ `"field_verifications" not in card`，复核调用 `0` 次，`needs_review is False`。 |
| [tests/test_harness.py](../../../tests/test_harness.py)<br>`test_result_validator_requires_single_read_period_for_cross_checked_visual_verification` | 构造 `card_side="back"`、`bbox=[5,10,80,60]`、`verification_status="cross_checked"`、`field_sources={"issuing_authority": [page_ocr, crop_ocr], "valid_period": [crop_ocr]}`、`field_verifications={"valid_period": {"decision": "mismatch", "confidence": 0.95}}`、`needs_review=True`。 | 1) 原始 payload `validate()` 通过；<br>2) 改 `needs_review=False` → 抛 `ContractValidationError`（匹配 `needs_review`）；<br>3) 将 `field_sources["valid_period"]` 改为双来源 `[page_ocr, crop_ocr]` → 抛 `ContractValidationError`（匹配 `field_verifications`）。 |

### 2. 修补项 2 回归测试（多证页无坐标背面防误合并）

| 测试文件与函数名 | 构造场景与输入 | 关键断言 |
| --- | --- | --- |
| [tests/test_credential_valid_period.py](../../../tests/test_credential_valid_period.py)<br>`test_merge_reads_does_not_pair_unlocated_back_when_multiple_visible` | 直接调用 `merge_reads(page_reads, crop_reads, multiple_visible=...)`，输入 1 条 `page_ocr` 背面与 1 条同签发机关、同有效期限的 `crop_ocr` 背面（带 `bbox`）。 | `multiple_visible=False` 合并为 1 个 `cross_checked` 区域（不破坏单证合并）；<br>`multiple_visible=True` 保留 2 个独立区域，两者均 `ambiguous=True`、均含 `ambiguous_region_association`、`verification_status == "incomplete"`、`needs_review is True`。 |
| [tests/test_page_ocr.py](../../../tests/test_page_ocr.py)<br>`test_multi_card_page_never_merges_unlocated_back_into_cross_checked` | 参数化 4 组 `visibility.multiple=True` 场景：<br>① **半漏读多证页**（`complete=False`：`page_ocr` 含缺住址正面 + 完整背面；`0.5` 裁图含同机关同期限背面 + 另一期限背面）；`verification=True, max_crops=4`。<br>② **`0.5` 零裁图 → `0.4` 回查补出同机关同期限背面**（`initial_crops=[]`）；`verification=True, max_crops=4`。<br>③ **3A-only 模式**（同 ①，但 `max_crops=0`）；`verification=True`。<br>④ **复核关闭态**（同 ①，`verification=False`）。 | 4 组均断言：无任何 `cross_checked` 背面，无坐标 `page_ocr` 背面保留为独立条目、`needs_review is True`、含 `ambiguous_region_association`，且均通过 `validate()`。<br>①② 额外断言无坐标 `page_ocr` 背面含 `field_verifications["valid_period"] == {"decision": "ambiguous"}`；<br>③④ 额外断言无坐标 `page_ocr` 背面**不含** `field_verifications`。 |

### 3. 修补项 3 回归测试（预算不饿死 + 目标补读日志指标）

| 测试文件与函数名 | 构造场景与输入 | 关键断言 |
| --- | --- | --- |
| [tests/test_page_ocr.py](../../../tests/test_page_ocr.py)<br>`test_zero_call_skipped_verification_pages_do_not_exhaust_budget` | 3 页 PDF，`PDF_PARSER_PAGE_OCR_VERIFICATION_MAX_PAGES=1`、`PDF_PARSER_PAGE_OCR_VERIFICATION_MAX_CROPS_PER_PAGE=1`：<br>- 第 1 页：整页读齐双面 + `0.5` 导出 2 裁图（超限跳过，0 次调用）；<br>- 第 2 页：整页读齐 2 张不同背面（多背面直接标 `ambiguous`，0 次调用）；<br>- 第 3 页：整页漏读，补读定位到 1 张单面背面裁图（3A 复核返回 `match(0.98)`）。 | 第 1 页 `decision == "unlocated"`（`needs_review is False`）；第 2 页两背面均为 `decision == "ambiguous"`（`needs_review is True`）；**第 3 页成功发起视觉复核且 `decision == "match"`**；`caplog` 包含 `verification_pages=1`、`verification_calls=1`、`verification_crop_limit=1`、`verification_ambiguous=1`；整份响应通过 `validate()`。 |
| [tests/test_page_ocr.py](../../../tests/test_page_ocr.py)<br>`test_target_ocr_retry_and_blank_text_log_under_verification_metrics` | 3B 唯一背面 `d3` 判 `mismatch(0.95)` 触发目标单图补读；vLLM 目标补读第 1 次抛 `httpx.ConnectError`，第 2 次重试返回空白 `"   "`；捕获 `uvicorn.error.pdf_parser.page_ocr` 日志。 | HTTP 200；`result["fields"]["valid_period"]` 保留原 `page_ocr` 候选、`result["source"] == "page_ocr"`、`result["needs_review"] is True`；`caplog` 包含 `verification_retries=1`、`fallback_retries=0`、`verification_target_ocr_calls=1`、`empty_crop_text page=1`；响应通过 `validate()`。 |

## 验证与验收

| 验收项 | 通过条件 |
| --- | --- |
| 本地交付门槛 | `uv run python .harness/scripts/harness_lint.py`、`uv run ruff format --check .`、`uv run ruff check .`、全量 `uv run pytest --basetemp .pytest-tmp`（含 Docker Compose CLI 测试，预期由 302 项增至约 314 项）全部通过。 |
| 行为与契约 | 上述 3 项修补对应的全部新增回归用例通过；复核关闭态与 3A-only 既有回归零改动通过；全部 HTTP 测试响应通过 `validate_result.py::validate`。 |
| 远端复核（如用户决定推进部署） | 仅在用户确认推送后，按[远端部署流程](../../workflows/remote-deploy-and-smoke.md)与[证件专项烟测](../../workflows/remote-validation.md#实体证件按需补读专项烟测)在 T4 隔离或现网环境复测关键页与 47/87 页样本。 |

## 进度记录

- 2026-12-09 完成阶段 1–3B 全量代码与测试复核，登记初版 P0/P1 修补清单。
- 2026-12-09 按用户确认裁剪范围：移除有效期告警卫生（下游自处理）与分段容错增强（暂缓），收敛为 3 项核心代码修补 + 2 处顺手文档收口。
- 2026-12-09 完成三项修补、严格契约回归及文档同步。新增用例在修补前复现问题，修补后通过。
- 2026-12-09 双轴评审确认规格和仓库规范，补齐裁图编码失败时的指标回归。

## 意外发现

双轴评审发现，损坏裁图可能通过 PNG 头部读取，却在复核 JPEG 编码时失败。原定的循环前计页仍会在
错误响应日志中多计一页。3A、3B 统一在图片准备成功后、发起首个复核请求前计页。新增合成裁图回归
覆盖 HTTP 502 和两项复核计数均为零。

## 决策记录

- **裁剪有效期告警卫生**：有效期业务告警由下游自行判断，网关保留冲突清空 `fields.valid_period` 与 `needs_review=true` 即可，不额外修补 `merge_valid_period_recheck()` 的 `warnings` 细节。
- **暂缓分段容错增强**：`enable_credential_segmentation` 默认关闭且当前遇到折行住址/双空格时安全回退整页原文，不产生误切；待真实大规模混排样本出现实际回退诉求时再按坏例定点优化。
- **保持 3A-only 与关闭态兼容**：在 `merge_reads()` 层统一禁止 `multiple_visible=True` 的无坐标国徽面误合并，但在 `max_crops_per_page == 0` 或复核关闭时不输出 `field_verifications`。
- **文档顺手收口**：仅借本次修补顺手补齐 `2026-12-07` 与 `2026-12-09` 两处状态链接，防止后续会话重复建设，不单独拆提交。

## 恢复与回滚

本修补收敛为单笔本地提交，如遇回归可直接按单笔提交回退。未推送前仅影响本地分支，T4 现网持续稳定运行 `1c58e67`。

## 结果总结

三项修补集中于一笔本地提交，新增 13 个回归用例。提交 SHA 随交付结果汇报。推送、T4 部署及真实烟测
待用户确认。

- `uv run python .harness/scripts/harness_lint.py` 通过。
- `uv run ruff format --check .` 通过，共 50 个文件。
- `uv run ruff check .` 通过。
- `uv run pytest --basetemp .pytest-tmp` 通过，共 315 项，包含 Docker Compose CLI 测试。
  测试输出有一条 Starlette 对 `httpx` 测试客户端的弃用警告。
