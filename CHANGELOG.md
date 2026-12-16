# 变更记录

格式按 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)；版本号按语义化版本。

## [0.6.0] - 2026-12-16

### 新增

- **开环负载（`run --arrival-rate RPS --arrival-seed N`）**：按泊松到达率
  派发（间隔用逆 CDF `-ln(1-U)/rate` 生成，固定种子可复现；不用
  `random.expovariate`——其参数语义在 Python 3.12 前后翻转）。延迟/TTFT
  从**预定派发时刻**起算（`measure_request(origin_t0=...)`），抓闭环
  worker 测不出的服务端排队（coordinated omission）；每条记录带
  `scheduled_lag_ms`（调度→实际派发延迟）区分客户端迟到与服务端排队。
  开环报告写 `config.load_mode/arrival_rate/arrival_seed`（显式声明才写，
  闭环报告保持老形状）；参数校验 fail-closed（非有限/非正/bool/字符串
  一律拒跑）。
- **gate 负载形态可比性（`_check_load_shape`）**：闭环与开环互比、或
  到达率不同的开环互比，判不可比（exit 2），不是 FAIL 也不是通过；
  缺键老报告按 closed-loop 读，与全部历史报告兼容；未知 load_mode
  取值同样判不可比。种子不同可比（只是调度的另一次实现）。
- **`demo --open-loop`**：串行假端点（服务率 10 req/s）上闭环 c=4 与
  开环 40rps 对照，2026-12-16 实测 TTFT p95 406ms vs 1644ms（4.0×，
  差额全是排队）；`fake_server.start_serial_fake_server` 供测试/演示复用。

### 边界（不声称）

- `scan` 子命令仍是闭环多级扫描；开环目前只在 `run`。
- 开环 `duration_s` 含客户端排空尾巴，吞吐口径与闭环同为整轮墙钟，
  对比请看延迟/TTFT 分布。
- 开环时 `--concurrency` 不进执行（连接上限=全部请求）但仍如实记录；
  两份开环报告请用同一 `--concurrency` 复跑，否则按可比性键判不可比。

## [0.5.0] - 2026-12-11

### 新增

- **GitHub Action 入口（`action.yml`，复合 action）**：`uses: aidless/ttftkit@v0.5.0`
  即可对一份 run 报告过 gate（report/policy 必填，baseline 可选）。
  从 action 自身 checkout 安装 ttftkit，保证 action ref 与 gate 二进制同源；
  step 以 gate 退出码（0/1/2）结束，并写 `exit-code` output；
  `fail-on-gate: "false"` 为影子模式（只留读数，不阻断）。

发布状态：代码随本仓提交并打 tag v0.5.0；PyPI 上传由 release 工作流
（trusted publishing）执行，0.4.1 的发布流曾因 PyPI 侧 pending publisher
未登记而 failure，是否上架以 PyPI 版本列表为准。

## [0.4.1] - 2026-12-11

### 新增

- **`ttftkit demo` 一键离线演示**：进程内启动假端点（`ttftkit.fake_server`，与
  `scripts/fake_openai_server.py` 同一固定 SSE 流），跑 baseline+candidate 两轮、
  写 `run1/run2` 报告与 `policy.json`（口径同 `configs/policy.json`），最后过 gate。
  输出全程标注「数字是桩的固定延迟，不是真实模型性能」；退出码与 gate 一致
  （0 通过 / 1 不通过 / 2 用法错误）。装好后一条命令即可，不再需要背景启动脚本。

发布状态：代码随本仓提交并打 tag v0.4.1；PyPI 上传由 release 工作流（trusted
publishing）执行，是否已上架以 PyPI 版本列表为准，不在本文件里预写结论。

## [0.4.0] - 2026-11-19

### 实测

- **40 条独立 query 的双 flag 对照（2026-11-17）**：flag=0 两组各 2/40（0.050，Wilson [0.014,0.165]）、
  flag=1 两组各 0/40（上界 0.088）→ 决定性 PASS；代价 TPOT 2.7×、吞吐 −58~−63%、墙钟 2.6×。
  预注册按 8 样本外推期望 15/40，实测 2/40，未命中已登记。判决书
  `results/invariance-2026-11-10/verdict-queries40-pair.md`。
- **修 `build_report` 读不存在的 `metrics` 键**：夹具自造了 `run_benchmark` 从不产出的键，单测全绿、
  真跑 `KeyError: 'metrics'`。改为 `summary`，夹具同步，新增结构断言 + 变异 M64 锁住。



### 新增

- **服务端配置声明 `server_env`**：`run --server-env KEY=VALUE`（可重复）把服务端开关写进报告
  `config.server_env`；invariance / stability 的可比性键新增该字段，两侧声明不同即判不可比（退出码 `2`），
  缺键与 `{}` 等价于「未声明」。存在的理由：`VLLM_BATCH_INVARIANT=1` 是 vLLM 的 batch 不变性开关
  （flag=0 时 batch 改变输出属设计），没有这一项，闸会把配置差异判成实现缺陷。
  `scripts/invariance_queries40_run.py` 支持 `SERVER_ENV=VLLM_BATCH_INVARIANT=1` 并在判决书里写明。

## [0.3.0] - 2026-11-01

从「测一次」扩到「在约束下能撑多少」和「这一轮数字有多可信」。文献依据见 `docs/papers.md`。

### 新增

- **`ttftkit scan`**：多级并发逐级判 SLO（TTFT p95 / TPOT p95 / 错误率），输出
  「满足 SLO 的最高负载」（SLO-qualified goodput）。违反的那一级保留在报告里（`stopped_at`、`violations`），
  命中即停；缺 p95 记为不满足（`null` 不当通过）。`kind: "scan"` 报告不可过门禁 → 退出码 `2`。
- **客户端事件循环 lag**（`src/ttftkit/lag.py`）：测量窗口内每 10 ms 采一次唤醒延迟，
  报告新增「客户端（事件循环延迟）」段与 `summary.client_lag_p95_ms` 门禁标量；
  `lag_p95 > 5% × TTFT p95` 时提示「这一轮延迟是测量上界」。样本为 0 时是 `null`。
- **分位数 bootstrap 置信区间**：`distribution().ci` 给 p50/p95 的 95% 区间（种子固定 0、
  迭代数入库），样本 < 20 条为 `null`。
- **batch 不变性门禁**（`invariance` 规则）：策略加 `"invariance": {"against_baseline": true}` 并带
  `--baseline`，要求 candidate 与 baseline 的捕获输出逐字节一致（同 prompt 跑 `concurrency=1`
  与目标 batch 各一轮，`capture_outputs=True` 抓证据）。可比性只看 `protocol / model / max_tokens /
  prompt_sha256`；任一侧缺 `outputs` 是「没测」→ 退出码 `2`，不是通过。
- **采样解码分布稳定性门禁**（`stability` 规则）：`"stability": {"against_baseline": true,
  "max_divergence_rate": 0.2}`。temperature>0 时连续批处理的浮点噪声被采样放大，逐字节一致
  （invariance）是错误预期；stability 改判分歧率（输出不一致占比 ≤ 上限，0.0 退化为硬一致）。
  可比性键 = invariance 四键 + 采样参数（`temperature / top_p / seed`）。实测依据：贪心 8/8
  逐字节一致 vs 采样 0.7+seed 7/8 一致（`results/invariance-2026-11-10/verdict-sampled.md`）。
- `run` 采样参数：`--temperature / --top-p / --seed`（默认 temperature=0 贪心，历史行为不变）；
  采样参数进报告 `config`，不同采样路径的报告被判不可比。
- **多 prompt 独立样本口径**：`run_benchmark(prompts=[...])` 每请求独立 prompt + `seed+i` 独立种子，
  修掉「单 prompt × 单 seed 的 N 个请求是同一 query 的 N 份拷贝」导致的 divergence_rate 分母失真
  （verdict-matrix 补充发现 2）；`prompt_sha256` 变为逐请求哈希串联。
- **p99_basis**：count<20 的分布节点带 `"p99_basis": "max"`（p99 由末位 1–2 个样本主导，
  不是可分位估计，数值未必等于 max；verdict-matrix 补充发现 3）；gate 对 `*.p99`
  上限规则自动附 basis 见证检查（不改判决）。
- **stability 功效见证**：PASS 时若分歧率的 Wilson 95% 上界仍超过上限，gate 自动附
  kind=power 见证（不改判决）并给出所需样本数。实测 n=8、0/8 分歧、上限 0.2 的
  Wilson 上界 0.324，零分歧下需 n≥16；查询级重跑见 results/.../verdict-queries.md。
- **查询级矩阵跨跑留档**：`invariance_queries_run.py <tag>` 每跑写独立证据文件
  （此前无 tag 的首次跑被后续跑覆盖，已作为「转引层」如实标注）；
  `invariance_queries_multirun.py` 从落盘 JSON 现算三跑对照。稳定读数
  c=4 分歧 3/8、c=16 分歧 4/8，c=1 baseline 跨跑 8/8 可复现；重复跑同组
  8 条 query 不等于 24 个独立样本。判决书 verdict-queries-multirun.md。
- **p99 见证文案修正**：`p99 is the max of N samples` 改为「由末位样本主导、
  不是可分位估计」（canonical runD 实测 p99 123.7 vs max 123.9 反例）。
- **口径修正**：查询级重跑给出反例 p99=385.6 vs max=399.1，旧表述「p99 就是 max」
  收紧为「由末位样本主导」，代码注释、README、basis 见证文案同步修正。
- 门禁新增 `_check_client_evidence`：`client_lag_p95_ms` 必须能追溯到 `client` 块；
  报告 `kind` 不是 `run` 直接判配置错误。

### 变更

- `run` 报告新增 `kind: "run"`、`client` 段与 `config.client_timing`。
- 变异反证 32 → **41** 条（M31–M39，覆盖 lag/scan/CI/门禁来源校验，以及 client 块形状）。

### 修复

- **client 块形状的静默缺陷**：runner 一度把 `lag_stats()` 的平铺结果直接塞进 `report["client"]`，
  而 metrics/gate/report 都按 `client["lag_ms"]["p95_ms"]` 读，导致 `summary.client_lag_p95_ms`
  恒为 `null`、报告永远写「未取到 lag 样本」——整套客户端污染观测在真实运行里是死的，
  单测却因「null 分支」全绿。现在 runner 统一产出容器形状，并由端到端用例 + M39 变异钉住。
- `docs/papers.md` 的 A1 从「计划」改为「已实现（客户端 lag）」，A3 明确「`utilization.gpu` 只作负载指示」。

## [0.2.1] - 2026-11-01

第二轮独立审阅（N4–N8）后的门禁加固。全部是 **fail-open** 方向的问题：报告能被改得比真实情况更好看。

- **指纹溯源**：`config.hardware` 必须等于门禁用 `hardware` 块自己重算的指纹。此前只信 config 的自称，
  把块改成另一块卡而 config 不动，可比性门禁会被直接绕过（「写对就拦、写错反而不拦」）。
- **截断采样不能当证据**：`stop()` 卡在采样器里时峰值可能被低报，硬件规则遇到 `truncated` 判 FAIL。
- **物理合理性**：显存读数非负、峰值不得超过设备总量；`delta` 仍必须等于 `peak − baseline`。
- **Collector 参数**：无采样器（`Collector(None)`）与 `max_series < 2` 直接报错，不再在 `block()` /
  降采样里崩成 `AttributeError` / `IndexError` / `ZeroDivisionError`。
- **CI 3.10**：`tests/test_package.py` 不再 `import tomllib`（3.11+ 才有）——v0.2.0 的 3.10 job 就是挂在
  这里；版本判据不变（仍逐字比较 `pyproject` 的 `[project] version` 与 `ttftkit.__version__`）。
- **文档**：`docs/gate.md` 补硬件可比性两条与 fail-closed 清单新增行。

变异检查从 28 条增至 32 条（M27–M30 覆盖上述四项），全部实测变红。
- **变异检查本身**：M25 的锚点不再写死版本号（发版 bump 会让锚点漂成 `SETUP-FAIL`），
  子进程改为先摘掉 editable finder 再断言 import 到的 `ttftkit` 就在临时副本里——
  否则「变异没生效」会表现为「测试通过」这种假绿。plain 环境与 `pip install -e .` 环境都实测 32/32 全红。

## [0.2.0] — 2026-11-01

### 新增

- **GPU 显存 / 利用率采样**：`ttftkit run --gpu auto|none|command`。`auto` 依次探测 `nvidia-smi`、`rocm-smi`；
  `command` 允许任何输出同样 CSV 格式的命令。报告顶层新增 `hardware` 段，summary 新增
  `mem_used_peak_mb` / `mem_used_delta_mb` / `gpu_util_peak_pct` 三个标量，可直接用现有门禁规则判。
- **采集窗口三数**：`baseline`（窗口起点）、`peak`（峰值）、`delta = peak − baseline`。
  `delta` 抓的是阶梯式泄漏，比只看末值更稳。
- **影子门禁** `scripts/shadow_gate.py`：完整判定并打印逐条读数，默认不阻断；`--strict` 才透传退出码。
- **实测基线** `baselines/`：同机连跑 5 次 + 自变异统计（TTFT p95 极差 143.3% 等），`main.json` 取中位那一次。
- **判据**：门禁对硬件指标做证据链校验——summary 必须能追溯到 `hardware` 块、块内三数自洽、
  两侧 `config.hardware` 指纹相同才可比。
- **学习手册** `docs/labs.md`（8 个可复跑实验，含 JD 映射）与 `docs/ecosystem.md`（28 个已核实的上游项目）。

### 修复

- `stop()` 的 join 超时不再静默丢在途样本：记 `truncated=true` + `SamplerBusyAtStop`，报告声明峰值可能低报。
- 单样本时 `mem_used_delta_mb` 为 `null`（此前是 `0.0`，会冒充「测到没涨」并骗过绝对上限）。
- 采样器一次都没采到时仍返回 `hardware` 块（`samples=0`、错误可见），不再与「未采样」混为一谈。
- 硬件指纹拿不到设备时返回 `null`（此前返回字符串 `"none"`，truthy，会让两侧都被判成同一块卡）。
- `gpu_util_peak_pct` 方向修正：`limits` 是下限（要求真跑满卡），此前当成上限，99% 负载会被判失败。
- 影子门禁读不到输入（缺文件 / 坏 JSON）返回 2，与「规则不通过」区分。
- 报告三态渲染：未采样 / 采样失败 / 有读数；空 hardware 对象报 `ValueError`。

## [0.1.0] — 2026-10-31

### 新增

- OpenAI 兼容端点的闭环并发测量：TTFT（发出 → 首个非空 `delta.content`）、
  TPOT（解码段 ÷ `completion_tokens − 1`）、token 吞吐（分母为墙钟窗口）、错误率、
  `latency_ms.cv` 与 `degradation_ratio`。
- 门禁 `ttftkit gate`：绝对上限/下限 + 相对回归（对基线），退出码 0 / 1 / 2。
- Markdown + JSON 报告；SSE 异常隔离到单个请求；总时限（含服务器无换行滴流）。
- 变异反证脚本 `scripts/red_check.py`：每处修复回退后对应用例必须变红。
