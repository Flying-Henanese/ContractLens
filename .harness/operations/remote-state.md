# Remote State

本文件记录会过期的远端运行观测，不是客户端配置或永久产品规格。每次依赖这些信息前必须重新运行健康检查并核对实际响应。

## 2026-12-10 T4 PaddleX 单页块序核对

T4 项目分支为 `codex/ascend-npu-colocated`，工作区干净，`git rev-parse --short HEAD`
返回 `d033375`。`PDF_PARSER_ENDPOINT=http://192.168.0.67:8880 uv run pdf-parser health`
返回 `errorCode=0`。以 `PaddleXClient.parse_pdf_page` 将 47 页技术样本的第 14 页提交至
`POST /layout-parsing`，使用 `fileType=0`、`layoutThreshold=0.5`、`visualize=false`。

`prunedResult.parsing_res_list` 按原始位置返回 10 块，`block_id` 依次为 0 到 9。
页眉位于索引 0、表格位于索引 4，两块的 `block_order` 均为空。有编号的块在列表中依次为
1 到 8，页眉先于标题，表格先于下方正文。该页支持直接沿用混合编号列表中的阅读顺序。
脱敏标签、编号和坐标保存在 `output/smoke/t4-layout-order-stage1-page14-2026-12-10.json`。

再次请求同一页后，在本地用阶段 1 的归一化代码处理响应，并在内存中通过
`validate_result.py` 严格契约校验。保留普通版面元素的原始顺序，10 项 `layout_order`
连续为 0 到 9，两条印章引用的偏移与目标均通过校验。四列表格源 HTML 中该异常属性出现
0 次。脱敏验证见 `output/smoke/t4-layout-order-stage1-page14-local-validation-2026-12-10.json`。

## 2026-12-10 T4 原生 Compose 迁移与四卡共卡对照

`/home/mineru_dev/projects/ContractLens` 保留 `codex/ascend-npu-colocated` 分支，
从 `6d14891` 快进到 `0cb16fa`。Compose v2.35.1 下，旧入口与候选原生分卡 `.env`
的完整渲染 JSON 相等。设置 `COMPOSE_FILE=compose.cuda.yaml` 后复用三个既有容器，
`8888/openapi.json`、`8880/health`、`8118/v1/models` 均返回 HTTP 200。未构建或拉取镜像。

分卡时 PaddleX 使用 GPU 0，vLLM 在 GPU 1–4 上运行 DP4，每 rank 预算为 `0.35`。
PaddleX CLI 和网关 `/api/v1/documents/parse` 分别解析一页合成扫描 PDF 并通过严格契约。

共卡候选沿用原项目名、模型、端口和业务参数，使用本机现有的 `nginx:1.29.7-alpine`。
分卡栈 `down --remove-orphans` 释放设备后，将 `.env` 的 `COMPOSE_FILE` 改为
`compose.cuda.yaml:compose.colocated.cuda.yaml`。从开始停机到七个服务均健康用时 275 秒，
三个端点均返回 HTTP 200。`nvidia-smi` 与容器进程确认 `pipeline-1` 至 `pipeline-4` 各在
对应的 GPU 1–4 上运行，共享 vLLM 在这四张卡上均有计算进程。容器运行配置为 DP4、`mp`、
每 rank 显存预算 `0.35`，模型为 `PaddleOCR-VL-1.8-0.9B`。单页 CLI 和网关烟测均通过，
两种拓扑的四份结果均识别预期标题及一张表格。

网关、Nginx、vLLM、PaddleX worker 的镜像 ID 前 12 位分别为 `d70f652ae80e`、
`d5030d429039`、`e8b06b2d1814`、`37410a301569`。PaddleX 和 PaddleOCR 均为 3.8.0，
vLLM 为 0.19.0。

对照使用同一份 8 页含正文和表格的合成扫描 PDF。经网关 `/api/v1/documents/parse-split`
关闭页级 OCR 和证件子图增强，预热一次，再以并发 2 提交 8 次完整文档。按响应契约和页序统计
成功页数，显存为负载阶段每秒采样的整卡总值。GPU 0 包含同宿主机其他任务。

| 拓扑 | 成功请求／页 | 页/秒 | 请求 P95（秒） | 超时／重启 | GPU 0–4 显存峰值（MiB） |
| --- | --- | ---: | ---: | --- | --- |
| 分卡 | 8/8、64 | 1.478 | 11.000 | 0／0 | 14179、5033、4525、4277、4533 |
| 四卡共卡 | 8/8、64 | 3.044 | 6.912 | 0／0 | 6523、4595、4515、4647、4489 |

共卡吞吐为分卡的 2.06 倍。复核七个容器均健康、重启计数为零，容器状态和近期日志的
OOM 计数为零。T4 保留共卡拓扑，分卡 `.env` 与旧入口的基线留在宿主机受限目录。
烟测和对照摘要位于本机 `output/smoke/t4-native-compose-{split,colocated}-*.json`。

## 2026-12-09 T4 CUDA 证件 OCR 复核修补上线

T4 的 `codex/ascend-npu-colocated` 通过 `git pull --ff-only` 从 `1c58e67` 更新至
`6d14891f831c535c3fc7d22a3f9883ba90ff53fc`。CUDA `scripts/docker.sh config`、`up`、`ps`
通过。Compose 使用已有镜像重新创建网关，PaddleX 与 vLLM 沿用运行实例。三个容器均健康，
`8888/openapi.json`、`8880/health` 与 `8118/v1/models` 均返回 HTTP 200。容器内补读、证件
归一化与分段源码校验和与部署提交一致。服务实际使用 `PP-DocLayoutV4` 和
`PaddleOCR-VL-1.8-0.9B`。视觉复核默认关闭，每文档复核预算为 8 页，首轮定位每页裁图上限为 4。

CLI 直连 PaddleX `8880` 解析一页合成 PDF 用时 1.023 秒，严格契约通过。三个文档入口的
OpenAPI 均包含复核和分段开关。真实请求经 `/api/v1/documents/parse-split`，开启页级 OCR、
关闭旧子图增强。11 次 HTTP 请求均返回 200，在内存中通过严格结果契约和页序校验。

| 样本 | 复核关／开墙钟秒 | 开启态实际复核页／调用 | 开启态复核耗时 | 开启态预算余量秒 |
| --- | ---: | ---: | ---: | ---: |
| 技术 47 页 | 35.122／34.731 | 4／6 | 864.7 ms | 1165.269 |
| 商务 87 页 | 84.048／83.732 | 2／3 | 391.3 ms | 1116.268 |

商务 87 页关闭实体证件补读的全量对照用时 80.250 秒，结果按预期省略 `page_credentials`。

商务第 6、7 页开启复核均返回 `match`，号码和有效期两端均与独立 OCR 参照一致。第 7 页
在补读两态对照中覆盖 `0.4` 回查，开启补读时仅回查一次并补齐双面。商务第 61 页证书对照
的 `page_credentials` 为空。技术第 5 页为 `match`，第 9、16 页为 `unlocated`，第 13 页为
`ambiguous` 且进入人工复核。技术第 9 页每次恢复到 `1800px` 一次，保留证件双面和毕业证证据。
两份全量开启态均无复核重试或目标补读调用。

技术第 5、9、13、16 页的分段试接入对照通过。片段空串拼接所得整页 OCR 与关闭态逐字一致，
第 5、9 页各识别两条身份证片段和一条证书片段。全量复核开关对照的页级原文及标签一致，技术
第 36 页在独立请求间存在版面输出差异，与阶段 3B 隔离验收的观测一致。脱敏证据位于
`output/smoke/t4-credential-ocr-review-fixes-6d14891.json`。

## 2026-12-09 T4 CUDA 证件 OCR 阶段 3B

隔离网关从 `d6935fc` 启动，复用现网 `1c58e67` 的 CUDA 镜像与推理服务。三个生产容器均健康，
PaddleX 使用 `PP-DocLayoutV4`，vLLM 返回 `PaddleOCR-VL-1.8-0.9B`。`parse-split` 开启页级
OCR 和按需补读，按请求切换视觉复核。商务第 6／7 页关闭态除 `parse_time` 外与现网响应相同，
零复核调用。开启态两页判为 `match`，分别走 3B 首轮定位与 3A 补读后复核。既有 `0.4` 回查仍仅
第 7 页一次。

商务第 6 页在内存中替换通过有效期规则的候选值。补读得到不同值时，仅追加一次目标裁图 OCR，
有效期写入 `conflicts`；给补读注入同一个错误候选时，继续保留 `mismatch` 和人工复核状态。开启旧
子图 OCR 后，同框读数复用一次，新增目标 OCR 调用为零，仍输出冲突。三个对照均 HTTP 200，严格
契约和页序通过，未触发布局回查。此对照验证拦停与冲突保留，真实有效期参照来自跨引擎一致读数，
尚无人工真值或真实纠错率。

| 样本 | 关／开墙钟秒 | 复核调用 | systemone 复核累计耗时 | 开启态预算余量秒 |
| --- | ---: | ---: | ---: | ---: |
| 技术 47 页 | 33.449／33.959 | 6 | 860.9 ms | 1166.041 |
| 商务 87 页 | 84.195／84.535 | 3 | 376.0 ms | 1115.465 |

四份全量请求均 HTTP 200，严格结果契约和页序通过。技术第 5 页唯一定位并判为 `match`，第 9、16
页为 `unlocated` 且未新增复核告警，第 13 页的 `ambiguous` 是技术样本唯一新增复核页。商务全量
样本零新增复核页，证书对照页无证件条目。两份开启态全量样本均零目标补读、零复核重试，布局
回查次数与关闭态相同。

独立请求间，技术第 36 页、商务第 13、64 页的版面输出有差异，页级 OCR 原文和标签一致。隔离
探针在每次请求内对照实体证件处理前后的正文、版面元素、引用、页级原文和标签，所有请求均逐项
一致。常规 CLI 直连 PaddleX 的一页合成 PDF 用时 1.001 秒，严格契约通过。隔离网关已清理，
现网继续运行 `1c58e67`。脱敏统计位于 `output/smoke/t4-credential-ocr-stage3b-2026-12-09.json`。

## 2026-12-09 T4 CUDA 证件 OCR 阶段 3A

应用提交 `c1f5331` 在只读隔离网关验证。网关复用生产 CUDA 镜像和 `contractlens_default`
网络，调用原有 `PP-DocLayoutV4`、`PaddleOCR-VL-1.8-0.9B` 和 `vllm-sr/d3-flash`。
阶段 1 的现网提交 `1c58e67` 与三个容器均通过预检。隔离网关验证结束后已清理。

以下请求使用 `parse-split`，开启页级 OCR 和证件按需补读，关闭旧证件子图增强。
均 HTTP 200，页序和严格结果契约通过。墙钟预算以 1200 秒为上限。

| 样本 | 复核调用 | 结果 | 墙钟秒 | 预算余量秒 |
| --- | ---: | --- | ---: | ---: |
| 商务第 6／7 页（现网） | 0 | 关闭态基线 | 6.351 | 1193.649 |
| 商务第 6／7 页（隔离，关） | 0 | 除 `parse_time` 外全响应与现网一致 | 5.744 | 1194.256 |
| 商务第 6 页（开） | 0 | 无单面框，无复核告警 | 2.223 | 1197.777 |
| 商务第 7 页正例（开） | 1 | `match`，置信度 0.969，`needs_review=false` | 5.054 | 1194.946 |
| 商务第 7 页合法篡改负例（开） | 1 | `mismatch`，置信度 0.964，`needs_review=true` | 5.218 | 1194.782 |
| 技术 47 页（开） | 0 | 第 5／9／13／16 页无单面框，无复核告警 | 34.142 | 1165.858 |
| 商务 87 页（开） | 1 | 第 7 页 `match`，第 61 页证书对照无证件条目 | 82.264 | 1117.736 |

商务第 7 页正负例均保留 `single_read_unverified` 和原 OCR 来源，各执行一次既有布局回查和
两次子图 OCR。正例有效期与独立 OCR 参照一致。负例仅在隔离验证进程内替换经过有效期格式规则
的候选值，复核沿用同一真实裁图。两例复核用时 117.6 毫秒和 71.4 毫秒，整份商务样本中该调用
用时 87.0 毫秒。所有复核请求零重试，未出现 `unclear`。本次证据来自跨引擎一致参照及合成
篡改负例，尚无人工真值。常规 CLI 直连 PaddleX 一页合成 PDF 耗时 1.049 秒，严格契约通过。

脱敏证据位于 `output/smoke/t4-credential-ocr-stage3a-2026-12-09.json` 和
`output/smoke/t4-credential-ocr-stage3a-cli-2026-12-09.json`。

## 2026-12-09 T4 CUDA 证件 OCR 阶段 1

通过 `git pull --ff-only` 将 T4 的 `codex/ascend-npu-colocated` 从 `f0818d5` 更新至
`1c58e678dbece5910cf43c45d21a0115a7d3e5bf`，执行 CUDA Compose 的 `config`、`up` 和 `ps`。
三个容器沿用原有镜像及运行实例，网关通过 Uvicorn 自动重新加载。网关容器中证件归一化、页级 OCR
和 vLLM 客户端三个源码文件的校验和与新提交工作区一致。上传暂存目录 `/tmp` 为 tmpfs。

三个容器均健康，`8888/openapi.json`、`8880/health` 和 `8118/v1/models` 均返回 HTTP 200。
vLLM 模型接口返回 `PaddleOCR-VL-1.8-0.9B`，PaddleX 启动日志确认 `PP-DocLayoutV4`。
网关配置核对常规布局 `0.5`、补读回查 `0.4`、整页初次 OCR 长边上限 `2048px`。

CLI 直连 PaddleX `8880` 健康检查通过，显式关闭证件子图增强解析一页合成 PDF，24.369 秒返回
并通过严格结果契约。下表的真实样本均通过网关 `/api/v1/documents/parse-split`，开启页级 OCR、
关闭旧证件子图增强，并校验 HTTP 状态、页数、页序和 `validate_result.py` 契约。

| 样本 | 实体证件补读 | HTTP | 墙钟秒 | 观测 |
| --- | --- | --- | --- | --- |
| 商务第 6 页 | 开 | 200 | 2.587 | 直接交付双面八字段，额外可见性调用、布局回查和子图 OCR 均为零 |
| 商务第 6／7 页 | 关 | 200 | 2.703 | 省略 `page_credentials`，第 7 页整页 OCR 保留 29 字 |
| 商务第 6／7 页 | 开 | 200 | 5.920 | 第 7 页一次 `0.4` 回查、两次子图 OCR 补齐双面；号码及有效期两端与独立 OCR 参照一致，零告警 |
| 技术第 9 页 | 关 | 200 | 20.931 | `1800px` 恢复一次；整页 OCR 保留身份证双面和毕业证，常规正文保留毕业证 |
| 技术第 9 页 | 开 | 200 | 21.146 | `1800px` 恢复一次；保留相同类型的证据并交付双面 6／2 字段，零子图 OCR |
| 技术 47 页 | 开 | 200 | 33.111 | 命中 7 页；仅第 9 页缩图恢复一次，零补读回查；1200 秒预算余 1166.889 秒 |
| 商务 87 页 | 关 | 200 | 81.970 | 命中 14 页；无整页 OCR 恢复；预算余 1118.030 秒 |
| 商务 87 页 | 开 | 200 | 81.611 | 命中 14 页；仅第 7 页回查一次、子图 OCR 两次，证书对照页无证件条目；预算余 1118.389 秒 |

商务 87 页关闭和开启补读时，常规布局分别用时 76.148 和 72.462 秒。开启时，第 7 页回查
用时 1.318 秒，两次子图分类和 OCR 的任务耗时合计分别为 0.184 和 0.776 秒。所有完整样本
均无传输重试及空白整页 OCR。第 7 页有效期以独立 OCR 参照在内存中比较两端日期。
脱敏证据位于 `output/smoke/t4-credential-ocr-stage1-2026-12-09.json` 和
`output/smoke/t4-credential-ocr-stage1-cli-2026-12-09.json`。

## 2026-12-08 T4 CUDA PaddleOCR-VL 1.8 部署

T4 的 `/home/mineru_dev/projects/ContractLens` 从 `fdfc0c1` 快进到 `e9a9a7f`，通过根目录
`bash scripts/docker.sh config`、`up`、`ps` 更新统一 CUDA Compose。宿主机此前重启后，
NVIDIA 驱动为 580.196.07，官方镜像内 GPU 检查通过。PaddleOCR 和 PaddleX 均为 3.8.0，
vLLM 为 0.19.0，网关镜像为 `pdf-parser:vl18-e9a9a7f`。PaddleX 使用 GPU 0，vLLM 使用
GPU 1–4，四个数据并行副本。

`PaddleOCR-VL-1.8` 从 `/nas_data/models/PaddleOCR-VL-1.8` 复制到已有 PaddleX 模型缓存，
其中 `model.safetensors` 与 NAS 源文件逐字节相符。`PP-DocLayoutV4` 从官方模型链接预置到
同一缓存，PaddleX 启动日志确认使用缓存。旧镜像、旧 `.env` 备份和 1.6 缓存保留。

三个容器均健康。`8888/openapi.json` 与 `8880/health` 均返回 HTTP 200，`8118/v1/models`
声明 `PaddleOCR-VL-1.8-0.9B`，权重根目录为
`/home/paddleocr/.paddlex/official_models/PaddleOCR-VL-1.8`。
对同一份生成的单页扫描 PDF，CLI 直连 PaddleX 与网关 `/api/v1/documents/parse-split`
均返回一页，并通过 `validate_result.py`。本次常规网关烟测关闭证件和页级 OCR 开关。

在 T4 的 `8888` 网关对商务样本原 PDF 第 6、7 页运行两次 `/api/v1/documents/parse-split`，
均仅开启 `enable_page_ocr`。两次分别耗时 2.84、2.62 秒，均返回 HTTP 200 并通过结果契约
校验，两页均命中 `id_card`。第 6 页八个核验字段均与独立参照一致，包含 1.6 读错的有效期限。
第 7 页整页 OCR 仍漏读八个证件字段。用同一 1.8 模型仅遮挡页眉后，号码逐位吻合，住址与
有效期限有差异。按原像素裁出正反面后，号码和住址吻合，有效期限仍有差异。此次为两页复测。
脱敏证据位于 `output/smoke/t4-paddleocr-vl18-business-id-pages-2026-12-08.json` 和
`output/smoke/t4-paddleocr-vl18-business-p7-diagnosis-2026-12-08.json`。

对商务样本第 6、7、61、77、81、87 页，直接请求 T4 `8880/layout-parsing` 并比对 PP-DocLayoutV4
检测框与实际导出的 `image` 子图。网关使用的阈值 `0.5` 保留第 6 页正反面和第 7 页人像面三个
完整卡面。第 7 页国徽面分数为 `0.4213`，单页请求用 `0.4` 保留正反面，用 `0.3` 则多出一个
分数为 `0.3071` 的人像局部框。用 `0.4` 导出的两张子图回读，第 7 页号码逐位吻合、签发机关
一致，有效期限仍有差异。其余四页在 `0.5` 和 `0.3` 下均无完整证书或执照子图。
脱敏检测框和子图对照位于 `output/smoke/t4-pp-doclayout-v4-business-2026-12-08.json` 和
`output/smoke/t4-pp-doclayout-v4-business-crops-redacted-2026-12-08.png`。

## 2026-12-08 T4 CUDA 证件补读部署

沿用 PaddleOCR-VL-1.8-0.9B 和 PP-DocLayoutV4，将网关快进到 `f0818d5` 后完成
`scripts/docker.sh config` 与 `up`。三个容器均健康，推理容器沿用运行实例。
三个文档入口均提供 `enable_credential_fallback`，CLI 常规解析通过契约验证。

商务原件第 6、7 页在关闭和开启补读时分别用时 2.91 和 5.79 秒。第 6 页无额外布局
或子图 OCR。第 7 页一次低阈值回查补齐双面，身份证号码逐位吻合，背面有效期限仍有差异。
87 页基线在 `e9a9a7f` 上用时 80.93 秒，`f0818d5` 开启补读用时 86.52 秒，两个请求
均 HTTP 200 且通过输出契约。补读只触发一页。布局、分类和 OCR 分阶段耗时见
[补读验收报告](../reports/investigations/2026-12-08-credential-ocr-fallback-validation.md)。

后续复核确认，上述第 7 页的有效期限差异来自旧参照解析漏掉一端日期。用完整的起止日期比对后，
独立 OCR 参照与生产裁图 OCR 读数吻合。该复核属于隔离验证。 [证件 OCR 开发与验收记录](../reports/investigations/2026-12-08-credential-ocr-development-log.md#2026-12-08-身份证有效期校验与字段复核盲测)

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

> 当时由 `cc28932` 的根 Compose 根据 `.env` 的平台值选择 CUDA，停机预演的实机证据对应该提交。
> 当前入口见[架构说明](../architecture/README.md#compose-拓扑)。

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
