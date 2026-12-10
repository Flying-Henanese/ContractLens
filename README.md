# PDF Parser

HTTP 文档解析接口支持 PDF 以及 BMP、JPEG/JPG、PNG、TIFF、WEBP 图像；DOC/DOCX 需先转换。详细调用方式见 [docs/api.md](docs/api.md)。

FastAPI 服务的启动方式、接口路径和调用示例见 [`docs/api.md`](docs/api.md)。

一个基于 PaddleX `layout-parsing` Pipeline 的 PDF 文档解析工具。根目录的统一 Docker
Compose 同时编排本项目的 FastAPI 网关、PaddleX Pipeline 和 PaddleOCR-VL/vLLM 推理进程；
网关仍只负责输入校验、远端调用和兼容 JSON 归一化，不在自身容器中执行模型推理。

## 已实现

- 将 PDF 逐页拆分后调用 PaddleX，按本地页码组装文档结果。
- HTTP API 提供整份提交和最多四段并发提交两种 PDF 解析入口，便于用同一份文件对照吞吐。
- 支持请求超时、网络失败重试和受控并发。
- 将 PaddleX `prunedResult` 转换为与现有样例相近的 JSON。
- 输出正文、版面类型、边界框、阅读顺序、OCR/印章文本和处理耗时。
- 保留表格 HTML，按印章识别结果或检测区域生成结构化元素。
- 提供独立的 JSON 后处理模块，用于识别可能延续到下一页的表格。

## 安装

```powershell
uv sync
```

独立运行 CLI 或 FastAPI 时，需要通过 `PDF_PARSER_ENDPOINT` 配置可访问的 PaddleX 服务地址。

## 统一 Docker Compose 部署

`paddleocr-server/` 是已导入的 PaddleOCR-VL 推理模块，保留其 CUDA、Ascend、Pipeline 和
vLLM 配置。根目录 Compose 使用下列服务名管理整套推理栈：

```text
api                       对外文档接口，默认端口 8888
paddleocr-vl-api          PaddleX layout-parsing 入口，共卡模式下为 Nginx 代理，默认端口 8880
paddleocr-vlm-server      PaddleOCR-VL vLLM 后端，默认端口 8118（CUDA）
```

网关在 Compose 网络内固定通过 `http://paddleocr-vl-api:8080` 调用 Pipeline；这里的
`8080` 是 Pipeline 容器端口，不能替换为宿主机端口 `8880`。因此同一条命令会等待
vLLM、Pipeline 和网关按依赖顺序启动，`down` 也会停止整套栈。

从仓库根目录使用原生 `docker compose`。新部署将对应模板复制为 `.env`，由
`COMPOSE_FILE` 选择拓扑。CUDA 和昇腾模板均启用四卡共卡，每张卡运行一个 PaddleX worker
和一个 vLLM rank。设置四个互异的 `CONTRACTLENS_COLOCATED_DEVICE_1` 至
`CONTRACTLENS_COLOCATED_DEVICE_4`，并核对模型、镜像、缓存路径和每卡显存预算。

```bash
cp .env.template .env
docker compose config --quiet
docker compose up -d --remove-orphans
docker compose ps
```

昇腾新部署用 `cp .env.ascend.template .env`，并核对 worker 与 vLLM 的 CANN 可见编号。
两种模板都可以用 `docker compose --env-file <模板> config --services` 预览。
迁移现有部署时保留现场 `.env` 中的镜像、模型、端口、设备和业务参数，按拓扑补充
`COMPOSE_FILE`。CUDA 单 Pipeline 分卡部署使用 `COMPOSE_FILE=compose.cuda.yaml`。
拓扑列表、切换和回滚步骤见[部署指南](docs/container-deployment.md#compose-configuration)。

## 使用

HTTP 客户端可继续调用 `/api/v1/documents/parse`，或切换到 `/api/v1/documents/parse-whole`
和 `/api/v1/documents/parse-split`。三个入口都使用同一个 `file` 上传字段和结果结构。
见 [HTTP 接口与对照方法](docs/api.md#文档解析)。

检查服务：

```powershell
uv run pdf-parser health
```

解析 PDF：

```powershell
uv run pdf-parser parse "4-4通用表格\2大洋信息技术有限公司_商务_7.投标人信息表.pdf"
```

默认输出到当前工作目录的 `output/`，文件名为
`output/<原文件名>_result.json`。也可以指定输出位置：

```powershell
uv run pdf-parser parse input.pdf -o output\result.json
```

常用参数：

```text
--endpoint       PaddleX 服务地址
--timeout        单页超时秒数，默认 120
--retries        网络失败重试次数，默认 2
--concurrency    并行页数，默认 1
```

服务资源允许时可增加并发：

```powershell
uv run pdf-parser parse input.pdf --concurrency 2
```

独立运行时也支持 `.env` 文件或环境变量。可以先复制模板，再按实际远端
PaddleOCR-VL / PaddleX 服务地址修改 `PDF_PARSER_ENDPOINT`：

```powershell
Copy-Item .env.template .env
```

也可以在当前 PowerShell 会话中直接设置：

```powershell
$env:PDF_PARSER_ENDPOINT = "http://192.168.0.194:8080"
$env:PDF_PARSER_TIMEOUT_SECONDS = "180"
$env:PDF_PARSER_USE_LAYOUT_DETECTION = "true"
$env:PDF_PARSER_LAYOUT_THRESHOLD = "0.5"
# 如确实需要让请求继承系统 HTTP(S) 代理：
$env:PDF_PARSER_TRUST_ENV = "true"
```

CLI 参数优先于环境变量。默认不继承系统代理，避免内网 PaddleX 地址被错误发送到代理服务器。
客户端默认显式启用版面检测，并使用可配置的 `layoutThreshold=0.5`。该值与 PaddleOCR-VL
默认值及当前远端验证配置一致，是召回率与误检之间的中性起点，不代表所有文档的最优阈值。

### 证件子图增强

三个文档 HTTP 入口接受 `?enable_id_card_ocr=true`，CLI 支持 `--enable-id-card-ocr`
和 `--no-enable-id-card-ocr`。显式参数优先，其次使用 `PDF_PARSER_ID_CARD_ENABLED`，
默认关闭。开启前需配置 `PDF_PARSER_SYSTEMONE_ENDPOINT`，独立运行时还需配置
`PDF_PARSER_VLM_ENDPOINT`。Compose 使用同栈 vLLM。

命中的子图在文档结果中生成 `IdCard` 或 `IdCardOffshore` 详情及对应正文引用。分类请求体
由网关在内存中处理。开启增强的输出包含证件 OCR 文本和结构化字段，请按业务数据权限管理结果。
见 [HTTP 证件增强](docs/api.md#证件子图增强)。

### 页级证件标记与整页 OCR

三个文档 HTTP 入口接受默认关闭的 `?enable_page_ocr=true`。网关并行运行常规解析和
整页证件分类，每个命中页向同栈 vLLM 提交整页 OCR。明显重复的输出撞到长度上限时，网关以
长边 1800 像素重新渲染并最多重试一次。开启时，每页返回
`page_labels` 和 `page_ocr_contents`，可与子图增强同时使用。CUDA 与 Ascend 网关
镜像都通过根目录的依赖锁文件安装 PDF 渲染库。见 [HTTP 页级 OCR](docs/api.md#页级证件标记与整页-ocr)。

开启页级 OCR 后，可按请求用 `enable_credential_segmentation=true` 试用证件文本分段。
分行识别的标准毕业证书前缀会随紧邻的标题归入同一证书片段，允许两行之间有空行。
下游可按 `document_type` 筛选证件原文，或将全部 `text` 用空字符串拼接以恢复整页 OCR。
见 [页级证件文本分段](docs/api.md#页级证件文本分段)。

页级 OCR 开启时，实体证件按需补读默认生效，先从整页 OCR 检查大陆居民身份证字段。
需要补读时优先复用常规布局中的证件子图，再按需以 `0.4` 对单页重查布局。常规布局
默认使用 `0.5`。结构化卡面写入 `page_credentials`，原文仍在 `page_ocr_contents`。
大陆二代身份证补读筛除非 5／10／20 年的固定期限、异常签发年份和不一致的到期月日，
支持长期有效和闰日到期特例。正反面有共同读数证据时，发证年龄与期限档位不符会记录弱告警。
可用 `?enable_credential_fallback=false` 关闭补读。详见 [实体证件按需补读](docs/api.md#实体证件按需补读)。

可按请求传 `enable_credential_verification=true`，对补读后已定位的大陆居民身份证国徽面
复核仍只有一个 OCR 来源的有效期限，签发机关已跨源一致时仍适用。复核默认关闭。
整页 OCR 读齐后可通过首轮布局裁图定位国徽面，视觉不一致时
仅对该裁图补读。字段判定和定位状态写入 `field_verifications`，视觉不一致、无法确认或归属歧义
进入人工复核。不同的有效期限候选写入 `conflicts`。
详见 [身份证有效期限视觉复核](docs/api.md#身份证有效期限视觉复核)。

## 输出结构

```json
{
  "code": "success",
  "message": "",
  "tips": null,
  "data": {
    "task_id": "",
    "file_url": "",
    "status": 4,
    "message": "",
    "doc_recognize_result": [
      {
        "page_num": 1,
        "document_content": "...",
        "image_width": 1191,
        "image_height": 1684,
        "document_details": [
          {
            "type": "Seal",
            "seal_id": "page-1-seal-1",
            "reference_token": "[印章1]",
            "seal_region_bbox": [620, 1, 850, 198],
            "texts": [
              {
                "text": "大洋信息技术有限公司",
                "ocr_confidence": 0.8227,
                "layout_bbox": [629, 1, 844, 182]
              }
            ]
          }
        ],
        "content_references": [
          {
            "token": "[印章1]",
            "target_type": "Seal",
            "target_id": "page-1-seal-1",
            "start_offset": 4,
            "end_offset": 9
          }
        ],
        "parse_time": 1.23
      }
    ],
    "aigc": {
      "Label": "AIGCLabelType.AI_GENERATED",
      "ProcessingTypes": ["ocr"]
    }
  }
}
```

PaddleX 为页内所有块提供 `block_order` 时，普通版面元素按该值排序。存在未编号块时，
沿用普通版面元素在 PaddleX 原始列表中的阅读顺序，并按最终详情的零基下标设置 `layout_order`。
最终详情的序号出现重复或倒序时，也按零基下标重新编号。

`layout_fallback_text` 来自 PaddleX 版面块的 `block_content` 或 `text`，包括表格 HTML。
表格 HTML 会修复 `<img>` 的 `alt="Image""` 多余引号。
普通块原文为空时，`text` 可用框内 OCR 补充。`markdown.images` 的印章图片键可用于定位，
网关输出不携带该字段中的 Base64 图片。

`image_width`、`image_height` 和 `layout_bbox` 统一使用 PaddleX 渲染后的页面像素坐标系。印章 OCR 的 `rec_polys` 原本是裁剪图局部坐标；客户端优先读取 `seal_res_list[].crop_bbox`，当前服务没有该字段时从 `markdown.images` 的印章裁剪图键取得实际整数裁剪框，最后才回退到 `layout_det_res`。转换后的整页 polygon 存入 `texts[].position`，外接矩形存入 `texts[].layout_bbox`。

每个有效的印章识别结果生成一个 `Seal` 元素，多段文字放在 `texts[]` 中。缺少识别结果时，
按检测区域生成元素。`[印章N]` 通过 `content_references[].target_id` 关联 `seal_id`。

## 跨页表格识别

解析完成后，可独立检查结果 JSON 中的跨页表格候选：

```powershell
uv run python -m pdf_parser.cross_page_tables output\result.json
```

当前规则将上一页空间位置最靠后的表格，与下一页顶部没有其他版面元素的表格进行比较；HTML
表格按 `colspan` 展开后的最大列数相同时，输出一个候选。检测结果只包含页码、元素下标、列数和
两个表格的 `layout_bbox`，不会修改或合并原始 JSON。

## 开发与测试

```powershell
uv run ruff check .
uv run pytest
```

## 当前限制

- 当前印章区域和 `seal_res_list` 数量不一致时，不猜测对应关系；保留印章文字，但不输出可能错误的页面坐标。
- 公式识别依赖服务端启用相应模型。Pipeline 默认关闭图表结构化识别。
- 当前采用失败即停止策略，不生成不完整的“成功”结果；断点续跑将在后续版本加入。
- 跨页表格目前只做候选识别，不合并表格 HTML 或正文。

### 多 Pipeline 部署验证

CUDA 和 Ascend 四卡共卡已通过配置渲染验证，设备映射、显存峰值和真实解析需在目标主机验收。
Ascend 还支持两个或四个 worker 共用一张 Pipeline NPU 的分卡副本模式。
验收步骤见[部署指南](docs/container-deployment.md)和[昇腾指南](paddleocr-server/ASCEND.md#四卡共卡部署)。
