# Stable System Invariants

本文件只记录跨模块、必须长期保持的行为。具体请求粒度等正在迁移的行为，以当前实现、测试和 active plan 共同判断，不在此重复固化。

## 仓库与部署边界

1. `src/pdf_parser/` 与 `paddleocr-server/` 是同一仓库中的两个逻辑模块，不再作为两个独立项目
   分别部署；它们仍保留各自的运行时依赖、模型/硬件配置和职责边界。
2. 从仓库根目录通过 `.env` 的 `COMPOSE_FILE` 选择拓扑，由原生 `docker compose` 管理
   `api`、`paddleocr-vl-api`、`paddleocr-vlm-server` 及所选 worker 的共同生命周期。
3. 统一 Compose 中，首轮解析使用 `http://paddleocr-vl-api:8080`。独立运行网关时通过
   `PDF_PARSER_ENDPOINT` 指定 PaddleX 地址。证件增强启用后，候选子图筛查使用配置的 systemone，
   命中后的 OCR 在 Compose 中使用 `http://paddleocr-vlm-server:8118`，独立运行时使用配置的
   vLLM 地址。HTTP 页级 OCR 通过相同端点发送完整原页和补跑命中页，与首轮版面解析并行。
   页级证件补读在两支路汇合后消费已导出裁图，必要时串行回查单页布局并识别新增的证件区。
   仅使用 PaddleX 导出裁图，常规布局阈值及推理配置沿用服务配置。证件分类和 OCR 请求体
   仅在内存中处理。字段视觉复核默认关闭。启用后可在已读齐页上用首轮裁图合问面别与有效期，
   或复核按需补读已定位单面上仍只有一个 OCR 来源的有效期限，即使签发机关已跨源一致。
   复核按文档限制实际发起视觉复核的页数、按页限制首轮候选数。双卡判定阻止单面归属，唯一定位且
   有效期不一致时最多补读目标子图一次。复核请求体仅在内存中处理。
4. 根 Compose 和 overlay 负责设备映射及推理容器编排。推理模块持有 Pipeline YAML 和
   平台相关启动配置，根 Compose 通过只读挂载或服务启动参数提供这些配置，网关模块不得复制或改变它们。

## 输入、编排与失败

1. PDF 输入在本地校验。无法以空密码解密、无页面或读取时报错时抛出 `InvalidPdfError`。
   `ingestion/pdf.py` 校验输入，提供页数、原始文件字节和按页切分能力。
2. 图像文档只接受 BMP、JPEG、PNG、TIFF 和 WEBP。API 要求扩展名匹配 Content-Type，
   并独立检查二进制签名是否属于支持的格式；当前签名识别结果不与扩展名交叉比对。
   `service.py::parse_image()` 再次读取并校验签名，失败抛出 `InvalidImageError`。
3. 页码从 1 开始，最终输出按 `page_num` 排序且页码唯一；图像固定归一化为第 1 页。
4. 每个 PDF 远端请求返回的 `layoutParsingResults` 条目数量必须等于本次提交的 PDF 页数，
   图像请求必须恰好返回一个条目。服务以原文页号生成每页结果及其引用。
5. 当前采用 fail-fast：任一输入、远端或归一化失败导致整份文档失败，不写伪成功结果。

## PaddleX 边界

1. PDF 请求显式包含 `fileType=0`；图像请求显式包含 `fileType=1`。两者都包含
   `visualize=false`、`useLayoutDetection`（默认 `true`）和可配置的 `layoutThreshold`。
2. 成功响应必须满足 HTTP 200、`errorCode == 0` 和预期的 `layoutParsingResults` 形状。
   当前客户端检查顶层 JSON 对象和返回页数；嵌套数据类型由后续处理消费，缺少完整的协议校验。
3. 传输错误和超时可以重试；明确业务错误不盲目重试。
4. 错误应包含可定位的图像、文档或页码上下文，并遵循根 AGENTS.md 的脱敏要求。
   PDF 整份和分段请求只报告页码范围、HTTP 状态和上游数字错误码。既有逐页及图像请求仍透传上游 `errorMsg`。
5. 远端启用能力和模型阈值属于运行观测，不得硬编码成客户端永久事实。

## 归一化与坐标

1. 存在版面块时，每个非印章块先使用 `block_content`/`text`，为空且 bbox 有效时使用中心点
   落在块内的整体 OCR；块外 OCR 不追加到正文。没有非印章版面详情时，整体 OCR 生成
   文本详情，包括仅有印章版面块的页面。完成印章处理后的正文仍为空时回退 Markdown 文本。
2. 有印章识别结果时，每个有效结果生成一个 `SealDetail`。缺少识别结果时，优先使用
   `layout_det_res` 中的印章检测框，无有效检测框时回退到 `parsing_res_list` 的
   印章块。每个区域生成一个 `SealDetail`、ID 和引用，`texts=[]`。重复结果或区域会保留。
3. 印章 `rec_texts[i]` 与同下标的 `rec_scores[i]`、`rec_polys[i]` 配对。同下标的
   polygon 缺失或无效时回退到 `rec_boxes[i]`。`dt_polys` 不参与配对。
4. 印章局部 polygon 只有取得可靠 `crop_bbox` 后才能逐点平移到页面坐标：`page_x = local_x + crop_bbox.x0`，`page_y = local_y + crop_bbox.y0`。
5. 每枚印章独立按服务端显式 `crop_bbox`、Markdown 图片键、版面检测印章框的顺序选择裁剪框；后两种来源只有在区域数量与识别结果数量一致时才能按原始下标绑定。
6. 多印章先按原始顺序绑定结果与区域；拥有显式裁剪框的条目独立保留该框，其余条目只有在
   Markdown 或版面区域总数与识别结果总数一致时才按原始下标绑定。全部条目取得区域后再按
   `(y0, x0)` 视觉排序编号；未取得可靠区域的条目仍保留文字和引用，但该条目的区域及文字
   坐标留空。
7. 坐标统一解释为 `page_pixels_top_left`。页面尺寸有效时，印章区域和印章文字坐标会裁剪到
   页面范围；普通版面元素的 `layout_bbox` 和 `position` 沿用 PaddleX 坐标，不保证位于页面内。
8. 页内所有 PaddleX 版面块均有 `block_order` 时，普通版面元素按该值升序。存在未编号的块时，
   普通版面元素沿用 PaddleX 原始列表顺序，最终详情按零基下标写入 `layout_order`。若最终序号
   重复或倒序，也按最终详情的零基下标重新编号。印章继续按独立的绑定规则追加。
9. 表格版面块的 `layout_fallback_text` 与正文同步修复 `<img>` 中 `alt="Image""` 的多余引号。

## 当前明确不保证

1. 不保证远端缺失尺寸或正文时主动失败；归一化模型可产生 `image_width/image_height == 0`
   或空 `document_content`。严格烟测验证器会将这些结果判为质量门槛失败。

## 输出与引用

1. 顶层兼容结构及每页必需字段不得无理由重命名或删除。
2. 正文使用 `[印章N]`，机器关联使用稳定的 `seal_id=page-<页码>-seal-<序号>`。
3. 印章引用的 `content_references.target_id` 必须等于对应 `seal_id`。
4. 引用偏移采用 Python 右开切片语义，必须满足 `document_content[start_offset:end_offset] == token`。
5. 不依赖 `document_details` 数组下标建立正文引用。
6. 证件详情使用 `IdCard` 或 `IdCardOffshore`，正文分别使用 `[身份证N]` 和 `[境外证件N]`。
   引用的 `target_id` 等于对应的 `id_card_id`。编号按页、按类型分别生成，坐标为子图或
   对应版面块的整页像素坐标。
7. 开启 HTTP 页级 OCR 时，`page_labels` 和 `page_ocr_contents` 写入对应原页的 `PageResult`。
   每个命中页发起一次逻辑补跑。整页 OCR 发生重复型长度截断时，可在同一页剩余 OCR 时间内
   以较小图像恢复一次。未命中页返回空列表。命中页首次 OCR 收到合法空白文本时保留标签和空
   OCR 列表。关闭开关时省略两字段。页级证件补读启用时以 `page_credentials` 按单面或区域
   交付。无实体证件标签的页面返回空数组，命中但无有效证据时返回需要复核的占位。
   任一页级开关关闭时省略 `page_credentials`。证件补读保留整页 OCR 原文，正文、元素、
   引用和 `parse_time` 沿用常规解析及可选子图增强的结果。
   已知同页有多份证件时，无坐标的整页 OCR 国徽面与归属待确认的裁图分别交付，标记归属歧义。
   字段视觉复核与裁图归属作为 `field_verifications` 随卡面交付。视觉不一致后，补读得到不同的
   合法候选时按字段保留冲突证据，读数相同时原 OCR 状态保持 `single_read_unverified`。
   OCR 状态为 `incomplete` 或 `conflict`，或任一字段视觉判定为 `mismatch`、`unclear`
   或 `ambiguous` 时，`needs_review=true`。`unlocated` 保留原 OCR 复核状态。
8. HTTP 请求显式开启证件分段时，在证件补读结束后按原文顺序返回 `page_ocr_contents`。
   各项文本用空字符串拼接后等于分段前的整页 OCR 原文。标记的证件类型必须命中
   `page_labels`。边界不明和电子证照页用单条整页原文交付。
   标准毕业证书前缀在标题上一非空行时并入该证书片段，分段须保留原始换行和独立证件边界。

完整字段结构由 `src/pdf_parser/models.py` 和相关测试定义；本文件不复制 Pydantic 字段清单。
