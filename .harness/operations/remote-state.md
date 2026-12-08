# Remote State

本文件记录会过期的远端运行观测，不是客户端配置或永久产品规格。每次依赖这些信息前必须重新运行健康检查并核对实际响应。

## 2026-12-08 T4 CUDA 证件补读部署

沿用 PaddleOCR-VL-1.8-0.9B 和 PP-DocLayoutV4，将网关快进到 `f0818d5` 后完成
`scripts/docker.sh config` 与 `up`。三个容器均健康，推理容器沿用运行实例。
三个文档入口均提供 `enable_credential_fallback`，CLI 常规解析通过契约验证。

商务原件第 6、7 页在关闭和开启补读时分别用时 2.91 和 5.79 秒。第 6 页无额外布局
或子图 OCR。第 7 页一次低阈值回查补齐双面，身份证号码逐位吻合，背面有效期限仍有差异。
87 页基线在 `e9a9a7f` 上用时 80.93 秒，`f0818d5` 开启补读用时 86.52 秒，两个请求
均 HTTP 200 且通过输出契约。补读只触发一页。布局、分类和 OCR 分阶段耗时见
[补读验收报告](../reports/investigations/2026-12-08-credential-ocr-fallback-validation.md)。

## 2026-12-07 T4 CUDA 页级 OCR 隔离验证

用应用提交 `2bd2657` 按项目 CUDA Dockerfile 构建网关镜像。只读隔离网关通过
`127.0.0.1:18888/openapi.json` 返回 HTTP 200，在 `contractlens_default` 网络复用已运行的
systemone、PaddleX 与 PaddleOCR-VL 1.6。原网关 `8888/openapi.json`、PaddleX `8880/health`
和 vLLM `8118/v1/models` 同期返回 HTTP 200。隔离网关通过 `docker exec` 确认运行时装载
`pypdfium2==5.15.2`。T4 默认 NVIDIA runtime 在启动新网关时报告 NVML 驱动/库版本不匹配，
隔离网关通过 CPU `runc` 成功启动。

远端仓库工作区当时仍在 `fdfc0c1`。由于上游分支同时包含 PaddleOCR-VL 1.8 升级，此次从已推送
提交导出源码构建独立网关，原 Compose 栈继续服务。该次验收对应现有 1.6 推理栈。

同一份 47 页样本通过隔离网关 `POST /api/v1/documents/parse-split` 验证，响应仅在内存中校验。

| 请求开关 | HTTP | 秒 | 页级命中 / 补跑 | 输出契约 |
| --- | --- | --- | --- | --- |
| 都关闭 | 200 | 247.68 | 省略页级字段 | 通过 |
| 仅页级 OCR | 200 | 290.43 | 7 / 7 | 通过 |
| 页级 OCR 与子图增强 | 200 | 284.76 | 7 / 7 | 通过 |

两个页级请求均完成全部 47 页分类，传输重试和空白结果均为零。第 5、9、13、16 页的号码
与独立基准一致。第 18 页命中电子证照标签并读到通过校验码的号码。双开关返回的版面详情
仍包含两条子图 `IdCard` 元素。两个页级请求均满足 330 秒验收上限。

另经 T4 PaddleX 健康检查与程序生成的单页 PDF 完成 CLI 回归，结果通过契约校验。
对真实第 9 页单独请求 HTTP `parse` 返回 200，页级 OCR 原文中依次可识别身份证人像面字段、
毕业证书文本和身份证国徽面字段。记录仅保留字段种类及行序。

## 2026-11-30 T4 CUDA 证件 OCR 部署验证

在 `/home/mineru_dev/projects/ContractLens` 保留已存在的 `tmp/pdfs/`，将工作区快进到
`0bc5751`。当次显式选择 CUDA，完成配置校验、网关镜像重建和 Compose 更新。对应的脚本
子命令是 `CONTRACTLENS_PLATFORM=cuda bash scripts/docker.sh config`、
`CONTRACTLENS_PLATFORM=cuda bash scripts/docker.sh build` 和
`CONTRACTLENS_PLATFORM=cuda bash scripts/docker.sh up`。网关重新创建，PaddleX 和
vLLM 沿用运行中的 CUDA 容器。`.env` 配置本次验证的 systemone 端点，证件增强默认关闭。

网关 `8888/openapi.json`、PaddleX `8880/health`、vLLM `8118/v1/models` 均返回 HTTP 200，
三容器均健康。向实际网关 `/api/v1/documents/parse-split` 提交三页合成扫描附件，未传开关
与显式关闭均返回 3 个 `Picture`。显式开启后返回 2 个 `IdCard` 和 1 个 `IdCardOffshore`，
校验状态为 1 个 `valid`、2 个 `unapplicable`。三份响应均在内存通过结果契约验证。
在 T4 隔离网关中复用真实 PaddleX，并让测试分类端点超时，确认 HTTP 502 和脱敏错误。

隔离容器中依赖锁定检查、CUDA Compose 配置、Harness 和 Ruff 检查已通过。Pytest 为
97 项通过、4 项跳过。合成证件及响应仅在烟测进程内存中处理。

## 2026-11-27 T4 CUDA `.env` 部署验证

在 `/home/mineru_dev/projects/ContractLens` 停止并移除旧实验分支 `8f72fa0` 的七个容器，再切到
`codex/ascend-pipeline-replicas` 的 `cc28932`。根 `.env` 持久设置
`CONTRACTLENS_PLATFORM=cuda`，保留原有设备和端口配置。新栈使用已有镜像启动，PaddleX 使用 GPU 0，
vLLM 使用 GPU 1–4、DP=4。旧 `tmp/pdfs/` 文件保留。

未附加平台环境变量运行 `bash scripts/docker.sh config` 和 `up` 后，三个预期容器均健康，
无旧副本残留。用 `docker compose --dry-run -f compose.yaml down --remove-orphans` 预演停机，
确认停机范围覆盖三个容器，服务持续运行。

网关、PaddleX 和 vLLM 的三个检查端点均返回 HTTP 200。当时执行的检查如下，省略输出标签。

```bash
curl -sS --max-time 15 --noproxy '*' --fail -o /dev/null -w '%{http_code}\n' http://192.168.0.67:8888/openapi.json
curl -sS --max-time 15 --noproxy '*' --fail -o /dev/null -w '%{http_code}\n' http://192.168.0.67:8880/health
curl -sS --max-time 15 --noproxy '*' --fail -o /dev/null -w '%{http_code}\n' http://192.168.0.67:8118/v1/models
```

网关和 CLI 分别解析同一份生成的一页 PDF。两份结果均为一页，识别出预期标题并通过
`validate_result.py`。当时执行的解析命令如下，产物留在本地 `output/smoke/`。

```bash
curl -sS --max-time 180 --noproxy '*' --fail \
  --form 'file=@tmp/pdfs/t4-cuda-compose-cc28932.pdf;type=application/pdf' \
  --output output/smoke/t4-cuda-cc28932-gateway.json \
  http://192.168.0.67:8888/api/v1/documents/parse
.venv/bin/pdf-parser parse tmp/pdfs/t4-cuda-compose-cc28932.pdf \
  --endpoint http://192.168.0.67:8880 --timeout 180 --concurrency 1 \
  -o output/smoke/t4-cuda-cc28932-paddlex-cli.json
```

> 当时由 `cc28932` 的根 Compose 根据 `.env` 的平台值选择 CUDA。当前分支由 `scripts/docker.sh`
> 选择平台并为 `down` 传递 `--remove-orphans`。当前选择规则见[架构说明](../architecture/README.md#compose-拓扑)，
> 停机预演的实机证据对应 `cc28932`。

## 其他分支的历史观测（2026-11-13，T4 CUDA 副本实验）

T4 实验分支 `codex/t4-pipeline-replicas-benchmark` 记录了提交 `296f5f1` 上网关、
Nginx、四个 Pipeline worker 和 vLLM 均达到 healthy，并完成了直连代理的页面级基准。
当次未运行网关真实解析烟测。可执行
`git show f236d48:.harness/operations/remote-state.md` 查阅该分支的观测和基准索引。
该观测对应 T4 实验分支，当前分支的 Ascend 副本和服务在线状态均须单独核验。

## 历史观测（2026-09-11，统一 Compose 只读复核）

观测日期：2026-09-11（只读复核）

远端工作区位于 `codex/unify-inference-stack`，提交为 `5dfebe4`，工作区干净。执行
`bash scripts/docker.sh ps` 未列出任何容器；对 `127.0.0.1:8888/openapi.json` 和
`127.0.0.1:8880/health` 的本机请求均被拒绝连接。该记录只说明复核时统一栈没有运行，未对
其执行启动、重建、清理或修复操作。

部署或真实烟测前必须按远端工作流重新检查可用 GPU、端口和容器状态；不得把下述历史成功验证
当作当前在线状态。

## 历史观测（2026-09-11，统一 Compose CUDA 验证）

在同一分支和提交 `5dfebe4` 上，预检确认目标端口 `8888`、`8880`、`8118` 可用，且网关、PaddleX
与 vLLM 所需镜像已存在。未重建镜像：Dockerfile、锁定依赖和镜像参数没有变化，使用现有镜像由
`bash scripts/docker.sh up` 创建统一栈。

`bash scripts/docker.sh config`、`up` 和 `ps` 均成功。`api`、`paddleocr-vl-api`、
`paddleocr-vlm-server` 三个容器均达到 healthy；网关的 `/openapi.json` 和 PaddleX 的 `/health`
均返回成功。使用临时的一页含文本 PDF 通过 PaddleX 端点执行 `pdf-parser parse`，生成的结果经
`validate_result.py` 契约校验通过。临时输入未保存到仓库，烟测结果仅写入 `output/smoke/`。

该次运行结束时，Pipeline 使用 GPU 4，vLLM 使用 GPU 5、6；其余 T4 GPU 空闲。这是一次启动、
连通性和最小真实解析验证，不代表性能基线、模型质量比较或 Ascend 验证已经完成。

## 历史观测（2026-07-29，合并前部署）

部署状态：用户确认 T4 已切换到 Docker Compose，FastAPI 镜像已成功构建且容器正在运行。
该确认只覆盖部署方式和一次成功启动，不替代每次发布前的 `docker compose ps`、容器健康
状态、日志及 HTTP 端点检查。

端点：`http://192.168.0.67:8880/layout-parsing`

使用真实印章图片的 A/B 请求显示：基线请求有 14 个版面框但没有 seal；显式发送
`useLayoutDetection=true`、`layoutThreshold=0.5` 后有 15 个版面框，其中一个 seal 的
`score=0.8741052746772766`。使用单页 PDF 和 `fileType=0` 的同参数请求返回一个 seal：
`score=0.9355565309524536`、`coordinate=[592,0,861,222]`；同页
`parsing_res_list` 有 seal 块但没有 score 字段，`seal_res_list` 不存在。

该观测证明当前远端可从 `layout_det_res.boxes[label=seal]` 提供区域和置信度，不证明
0.5 是所有文档的最优阈值。

## 历史观测（2026-07-22）
项目默认地址：`http://192.168.0.194:8080`

最近一次在线验证显示：

- `use_doc_preprocessor: true`
- `use_seal_recognition: true`
- `use_table_recognition: true`
- `use_formula_recognition: true`
- `use_chart_recognition: true`
- `use_region_detection: true`
- 印章检测 `thresh: 0.3`
- 印章检测 `box_thresh: 0.65`
- 印章识别 `score_thresh: 0.5`

已知表现：表格可返回包含 `rowspan` / `colspan` 的 HTML；调整后的印章参数曾纠正“育限公司”并过滤低置信度 `cl`；高置信度短噪声 `41` 仍可能保留。服务首次推理可能受模型冷启动影响。

## 更新规则

新观测必须注明日期、端点、检查命令和响应证据范围，不保存 Base64、完整响应或敏感正文。旧值保留为历史时必须明确标注失效，不能无日期覆盖。
