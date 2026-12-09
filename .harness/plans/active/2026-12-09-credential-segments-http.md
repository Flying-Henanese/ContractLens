---
status: active
owner: Codex
created: 2026-12-09
updated: 2026-12-09
scope:
  - src/pdf_parser/api.py
  - src/pdf_parser/service.py
  - tests/test_page_ocr.py
  - tests/test_harness.py
  - .harness/scripts/validate_result.py
  - .harness/architecture/invariants.md
  - README.md
  - docs/api.md
supersedes:
  - docs/api.md 页级证件标记与整页 OCR 的单条文本交付约定（仅显式开启分段时扩展）
blocked_by: []
---

# HTTP 证件文本分段试接入

## 目标与用户价值

让调用现有文档解析 API 的下游按需读取独立身份证和证书片段，并能无损恢复整页 OCR 原文。

## 当前事实与约束

- [阶段 2 离线试切](2026-12-09-credential-ocr-implementation.md#2-小范围试验文本分段先过下游门控再决定是否试切)
  已在技术第 5／9 页得到各两条卡面和一条毕业证片段，卡面字段与基线一致，原文逐字可还原。
  脱敏结构核对已完成，生产发布前仍需对原件做人工归属复核。
- 三种 HTTP 路由与图像输入共用页级 OCR 编排。证件补读当前读取分段前的单条 OCR 原文。
- 保留未传分段开关的响应形状、失败语义和模型调用次数。本次为试接入，真实验证使用 T4 隔离网关。

## 实施阶段

- [x] 在三个文档入口新增仅请求级的 `enable_credential_segmentation`，默认关闭。
- [x] 常规解析与证件补读成功后执行响应分段，复用已有 `PageOcrContent` 和分段算法。
- [ ] 验证三个路由、图像、关闭态、补读字段、歧义回退、空白、错误及 T4 真实混排页。

## 验证与验收

- 开启页级 OCR 和分段时，按页标签标记片段；`"".join(item.text for item in page_ocr_contents)`
  逐字恢复分段前的 OCR 原文。未命中或合法空白仍返回空 OCR 列表。
- 显式开启分段但页级 OCR 关闭时返回 HTTP 400。关闭分段则交付单条整页文字。
- 合成测试断言补读结果、常规正文和引用与关闭态一致。严格结果校验核对片段类型与页标签。
- 通过本地四项门槛。T4 隔离网关复用现网推理服务，以技术第 5／9 页核对开关两态、拼接和结构化字段。
  真实输出仅在内存中处理，烟测报告仅保留脱敏计数和结论。

## 进度记录

- 2026-12-09 用户确认开始 HTTP 试接入。
- 2026-12-09 接入、请求参数与严格结果校验均已实现。本地 Harness 与 Ruff 两项通过，
  三个相关测试文件共 115 项通过，全量 Pytest 为 244 项通过。

## 意外发现

暂无。

## 决策记录

- 采用请求级布尔参数，省略参数时延续原有数组语义。分段只作用于页级 OCR 响应，不引入环境开关。
- 将分段放在补读之后，补读消费原样的整页 OCR，不引入额外模型请求。

## 恢复与回滚

调用方可省略开关或显式传 `false`。试验仅使用隔离网关，结束后清理该实例。

## 结果总结

待填写。
