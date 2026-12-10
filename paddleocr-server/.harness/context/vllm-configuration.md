# vLLM Configuration

CUDA 从 `vllm_config.yaml` 和入口脚本生成运行时配置。根 Ascend 使用 Compose 中的
`vllm serve` 命令行参数，详见 [运行配置](runtime-and-config.md#huawei-ascend)。以下 YAML
片段是模板初值，根 Compose 可按平台选择生效值。

## 模型与并行方式

```yaml
tensor-parallel-size: 1
data-parallel-size: 2
data-parallel-backend: mp
```

- `tensor-parallel-size: 1`：一个完整模型实例使用一张可见 GPU/NPU。
- `data-parallel-size: 2`：模板默认启动两个完整模型实例。
- `data-parallel-backend: mp`：单机使用多进程管理数据并行实例。

Pipeline 只配置一个 vLLM API 地址。vLLM 在该入口后调度多个 DP rank，不需要
额外的反向代理或手工维护多个服务地址。

分卡模式从 `VLM_DATA_PARALLEL_SIZE` 获取并行副本数，CUDA 默认 `2`，Ascend 默认 `3`。
两种模板均选择共卡，overlay 固定四个 rank 和 `mp`。昇腾共卡从
`CONTRACTLENS_COLOCATED_VLM_RT_IDS` 读取四个互异且数值升序的 CANN 可见编号。
设备列表数量必须与模型实例数一致。

## 显存与调度

```yaml
gpu-memory-utilization: 0.8
max-num-seqs: 16
max-num-batched-tokens: 16384
```

- `gpu-memory-utilization` 控制每个实例可使用的显存比例；在昇腾环境中沿用该
  参数名，但对应 NPU HBM 使用比例。共卡每卡预算通过
  `COLOCATED_VLM_GPU_MEMORY_UTILIZATION` 设置，CUDA 模板为 `0.35`，昇腾模板为 `0.3`。
- `max-num-seqs` 控制每个模型实例同时调度的最大序列数。
- `max-num-batched-tokens` 控制单轮调度允许的最大 token 批量。

三者需要和 Pipeline 的版面块并发、输入规模及设备容量一起压测。提高调度
上限可能改善吞吐，也可能增加显存/HBM、排队和尾延迟。

## 缓存与模型加载

```yaml
no-enable-prefix-caching: true
mm-processor-cache-gb: 0
trust-remote-code: true
```

- OCR 图片请求通常难以从前缀缓存获益，因此关闭前缀缓存。
- 多模态预处理器缓存设置为 0 GiB，避免长期占用内存。
- PaddleOCR-VL 需要加载模型仓库中的自定义实现，因此启用
  `trust-remote-code`。

CUDA 模板保留图执行的运行时默认值。Ascend 的图模式以命令行和实际启动日志为准。

## 环境变量覆盖

根 CUDA 入口脚本和根 Ascend Compose 使用：

```text
VLM_MODEL
VLM_DATA_PARALLEL_SIZE
VLM_DATA_PARALLEL_BACKEND
VLM_GPU_MEMORY_UTILIZATION
VLM_MAX_NUM_SEQS
VLM_MAX_NUM_BATCHED_TOKENS
```

CUDA 分卡使用 `VLM_GPU_IDS`，昇腾分卡使用 `VLM_NPU_IDS`。共卡通过
`CONTRACTLENS_COLOCATED_DEVICE_{1..4}` 选择四张物理卡，昇腾另配 CANN 可见编号。
CUDA 入口脚本会拒绝以下配置：

- 数据并行大小不是正整数。
- 并行后端不是 `mp` 或 `ray`。
- 可见设备数量与数据并行实例数不一致。

CUDA 入口在容器启动时执行这些检查。根 Ascend 直接启动 vLLM，`VLM_MODEL` 用于
`--served-model-name`，本地权重路径由 Compose 的挂载和命令行决定。两平台的静态
Compose 解析均需配合部署前设备预检。

## 设备隔离

- 分卡部署的 Pipeline 与 VLM 设备分离。两种平台的 `colocated` 模式每卡运行一个
  Pipeline worker 和一个 vLLM rank，四个 rank 共用一个 vLLM API Server。
- CUDA 共卡由 Compose 分配物理 GPU，`CUDA_VISIBLE_DEVICES` 使用容器可见编号。
- 昇腾通过 `ASCEND_RT_VISIBLE_DEVICES` 选择可见 NPU，副本的显式设备挂载与可见编号需在实机核对。
- 容器内设备会重新编号，Pipeline 使用 `gpu:0` 或 `npu:0` 是预期行为。
- `start_vl.sh` 会检查 CUDA 设备重叠；CUDA 和昇腾 Compose 当前不会交叉比较
  Pipeline 与 VLM 设备列表，需由部署者预检。

## 修改验证

修改 vLLM 配置后至少检查：

- `/v1/models` 健康检查正常。
- 每个预期设备加载一个完整模型实例。
- 所有 DP rank 在并发压测时均能承担负载。
- 没有 OOM/HBM OOM、调度超时或持续排队。
- 记录单实例/多实例下的吞吐、p50、p95 和设备利用率。
