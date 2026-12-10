# Remote Deploy and Smoke Workflow

本工作流用于把已通过本地检查的运行时代码部署到 T4 服务器，并执行真实验证。目标信息见
[`../operations/remote-targets.md`](../operations/remote-targets.md)。

1. 运行[本地交付门槛](change.md#验证和交付)。
2. 记录已通过检查的提交 SHA 及开发分支。
3. 只读检查远端：

   ```sh
   ssh t4 "cd /home/mineru_dev/projects/ContractLens && pwd && git status --short --branch"
   ```

4. 远端存在未提交改动、分支不符或目录不存在时停止。不得使用强制覆盖、`git reset --hard`
   或递归删除。确认 T4 的当前提交和部署分支上游均可快进至目标提交，再将目标提交发布到
   部署分支。
5. 使用 fast-forward 同步代码，确认 T4 的 HEAD 等于已验证的目标 SHA。按根 `.env` 的
   `COMPOSE_FILE` 验证配置。首次从旧入口迁移时先执行下文的[入口迁移](#入口迁移)。

   ```sh
   ssh t4 "cd /home/mineru_dev/projects/ContractLens && git pull --ff-only"
   ssh t4 "cd /home/mineru_dev/projects/ContractLens && docker compose config --quiet"
   ```

6. 配置验证成功后，按变更范围更新整套服务。仅在首次启动、`pyproject.toml`、`uv.lock`、
   Dockerfile 或镜像构建参数变化时构建网关镜像：

   ```sh
   ssh t4 "cd /home/mineru_dev/projects/ContractLens && docker compose build --pull"
   ```

   无上述镜像输入变化时不构建。无论是否构建，都用同一生命周期入口更新并检查目标拓扑的全部容器：

   ```sh
   ssh t4 "cd /home/mineru_dev/projects/ContractLens && docker compose up -d --remove-orphans && docker compose ps"
   ```

   `src/` 的网关代码由只读挂载和 Uvicorn reload 读取；`paddleocr-server/` 的入口和 Pipeline
   配置也由只读目录挂载读取，变更后须重启或更新相应容器以重新加载。`uv sync --frozen` 只在
   Dockerfile 的镜像构建阶段执行；T4 宿主机不单独同步 Python 环境。不得用 `pkill`、递归删除或
   临时后台进程替代 Compose 管理。
7. 确认目标拓扑的全部容器处于运行且健康状态。网关镜像的 healthcheck 请求容器内
   `/openapi.json`，PaddleX 或代理及 worker 请求 `/health`，vLLM 请求 `/v1/models`。
   任一服务异常时，读取该服务的有限尾部日志后停止部署并报告，不得循环重启：

   ```sh
   ssh t4 "docker logs --tail 200 <container>"
   ```

8. 检查 `http://192.168.0.67:8888/openapi.json`、`http://192.168.0.67:8880/health` 和
   `http://192.168.0.67:8118/v1/models`。
9. 从本地显式选择已确认的 PaddleX 宿主机端点，通过 CLI 解析 PDF（显式关闭证件增强），
   将结果写入 `output/smoke/` 并调用 `validate_result.py`：

   ```sh
   PDF_PARSER_ENDPOINT="http://192.168.0.67:8880" uv run pdf-parser health
   PDF_PARSER_ENDPOINT="http://192.168.0.67:8880" uv run pdf-parser parse \
     resources/.../sample.pdf -o output/smoke/sample_result.json \
     --timeout 180 --concurrency 1 --no-enable-id-card-ocr
   uv run python .harness/scripts/validate_result.py output/smoke/sample_result.json
   ```

   FastAPI 上传、路由和 HTTP 输出的验证见 [真实验证流程](remote-validation.md)。涉及证件增强时，
   追加[证件 OCR 专项烟测](remote-validation.md#证件-ocr-专项烟测)。

日志和报告不得包含私钥、PDF Base64、Markdown 图片 Base64、完整远端响应或敏感正文。

## 入口迁移

首次升级到原生 Compose 时，在 `git pull` 前记录当前分支、项目名、容器和旧入口渲染的配置。
旧环境文件和完整渲染 JSON 只留在目标主机的受限目录。基于现场环境文件生成候选，保留同一拓扑
和 `COMPOSE_PROJECT_NAME`、镜像、模型、端口、缓存、设备及业务变量。T4 分卡拓扑设置
`COMPOSE_FILE=compose.cuda.yaml`。检查 Shell 中是否存在影响选择的 Compose 变量。

拉取目标提交后，用 `docker compose --env-file "$candidate" config --format json` 渲染候选，
核对与旧配置的服务、项目名、启动参数和设备映射一致，再原子替换根 `.env`。原拓扑通过健康检查
和真实解析后，保留一份已验证的原生 `.env` 供拓扑切换时回滚。

## 拓扑切换与回滚

停机前，用候选 `.env` 核对项目名、服务集合、镜像可用性和每张卡的实际分配。安排容器重建窗口，
保持当前 `.env` 执行 `docker compose down --remove-orphans`，确认旧容器释放设备后再原子
替换 `.env`。按常规流程启动和验证。切换失败时先以当前配置停下新拓扑，再恢复已验收的旧
`.env` 并启动旧拓扑，复核容器健康、设备映射和真实解析。
