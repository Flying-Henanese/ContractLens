---
status: completed
owner: Codex
created: 2026-12-08
updated: 2026-12-08
scope:
  - T4 CUDA Compose
  - PaddleOCR-VL 1.8 model cache
supersedes: []
blocked_by: []
---

# T4 PaddleOCR-VL 1.8 部署

## 目标与约束

将现有 CUDA 栈升级至 PaddleOCR-VL 1.8，复用 NAS 权重并通过真实 PDF 验证。保留现有端口、GPU 分配和 1.6 回退所需的镜像、配置及缓存。

## 阶段与验收

1. 核对 T4 驱动、旧容器和 NAS 权重，预拉固定版本镜像。
2. 快进远端代码，准备模型缓存并构建换用新标签的网关镜像，使用统一 Compose 更新。
3. 核对三项健康检查和实际模型名，以真实 PDF 验证输出契约。

## 进度与决策

- NVIDIA 驱动已恢复至 580.196.07。旧检出为 `fdfc0c1`，工作区干净，目标为已推送的 `e9a9a7f`。
- 已将 NAS 权重预置到现有 PaddleX 缓存，`model.safetensors` 两端逐字节一致，共 1,917,255,968 字节。现有挂载可访问缓存。NAS 未发现 PP-DocLayoutV4，从官方模型源准备。
- 网关已在独立目录构建为 `pdf-parser:vl18-e9a9a7f`。远端旧配置、提交和镜像 ID 已保存到私有回退目录。
- 本地 Harness、Ruff 和 134 项测试已通过。
- 首次拉取期间 SSH 断开，vLLM 镜像已就绪。Pipeline 镜像通过一次性 systemd 作业完成补拉。
- T4 代码快进至 `e9a9a7f`。统一 Compose 切换完成，三个容器均健康。

## 回滚与结果

旧提交、原环境配置和旧镜像留在 T4，可用于恢复 1.6 栈。

网关和 PaddleX 健康端点均返回 200。vLLM 返回 `PaddleOCR-VL-1.8-0.9B`，权重来自挂载缓存；PaddleX 启动日志确认从同一挂载缓存加载 `PP-DocLayoutV4`。单页扫描 PDF 经 CLI 直连 PaddleX 和网关 `parse-split` 实际解析，两个结果均通过契约校验。
