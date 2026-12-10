# Remote Targets

## T4 服务器

确认日期：2026-09-11

- SSH 配置别名：`t4`
- 主机：`192.168.0.67`
- 用户：`mineru_dev`
- 项目目录：`/home/mineru_dev/projects/ContractLens`
- FastAPI：`http://192.168.0.67:8888`
- PaddleX：`http://192.168.0.67:8880`
- CUDA vLLM 诊断端口：`http://192.168.0.67:8118`
- 部署方式：T4 使用仓库根目录 CUDA Compose；Ascend 使用另行验收的 NPU 主机
- 固定 Compose 服务：`api`、`paddleocr-vl-api`、`paddleocr-vlm-server`。共卡拓扑增加
  `pipeline-1` 至 `pipeline-4`
- T4 生命周期入口：项目根目录的原生 `docker compose`。`.env` 的 `COMPOSE_FILE` 选择
  `compose.cuda.yaml` 或 `compose.cuda.yaml:compose.colocated.cuda.yaml`

2026-09-11 已在 T4 CUDA 环境完成一次统一 Compose 启动、端点检查和真实解析烟测；镜像、GPU
分配、端口和当前在线状态属于易变观测，唯一记录见 [`remote-state.md`](remote-state.md)。每次部署
前仍须只读确认远端分支、工作区、端口和容器状态。开发与部署分支可不同，发布时核对远端
上游与目标提交能否快进。

SSH 私钥和 `IdentityFile` 只存在于用户本机的 SSH 配置，不写入仓库。
