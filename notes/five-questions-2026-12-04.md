# ttftkit 五问（2026-12-04）

层级：full。基线（实测命令在文末）：
- 53 个 py 文件 / 7,376 行（`git ls-files '*.py' | xargs wc -l`）
- `python3 -m pytest` → **304 passed in 24.63s**
- `python3 scripts/red_check.py` → **65/65 条测试成功变红**
- `python3 -m ruff check src tests scripts` → **All checks passed**
- `PYTHONPATH=src python3 -m ttftkit --help` → 0.25 s

## 1. 性能 ×100

**不适用**。这是一个测量客户端：墙钟由被测服务与网络决定，本地代码只做 SSE 解析与计时，`--help`
启动 0.25 s 里绝大部分是 import（Python 启动）。把解析提快 100 倍不会让任何 TTFT 数字变小或变准；
反而任何「优化」若改变取时间戳的位置（首字节 vs 首 token）会直接伪造指标——`red_check`
里已有专门的变异覆盖这一点。

裁决：不采纳（目标不适用）。基线数字如上，可复算。

## 2. 删一半代码保留功能

**不采纳删半**。7,376 行里没有成块死代码：`ruff` 全绿、`grep -rn "TODO\|FIXME" src scripts` 无命中；
测试 304 条覆盖 client/gate/lag/report/scan/hardware 全模块。删 3,600 行只能删功能或测试，按题面第 2 条作废。
若未来要瘦身，方向是合并 `gate.py`/`scan.py` 的 SLO 判定重复，但那需要先量两份判定的差异——本轮未做（写进待办）。

## 3. 边界与逻辑漏洞

枚举方法：①输入域（`--levels` 解析、count=0、负值）；②失败注入（坏 `choices`、非字符串 content、
截断报告、错误串回显）；③资源上限（总时限、warmup）；④可比性（硬件键、server_env）。

- 已有覆盖（读 `scripts/red_check.py` 的 65 条变异清单）：TTFT 取值时机、门禁边界、吞吐分母、
  token 口径、坏 `choices`、总时限、错误串回显、非字符串 `content`、残缺报告、warmup 退出码、
  `count=0` 带分位数、显存 `null`→`0`、硬件可比性、影子门禁退出码、label 恒 PASS、利用率方向、
  stop 截断、单样本 delta、零样本块、指纹 `none`、证据链不一致、影子读坏输入、指纹溯源、截断读数、
  物理不可能值、Collector 参数、lag 空样本 `null`、lag 真能测到阻塞、扫描违反即停、缺证据不算通过、
  scan 不可过门禁、lag 无来源、bootstrap 种子、小样本不给区间、client 块形状、server_env 可比性键、
  server_env 缺键回落、build_report 读真字段。
- 本轮新探：`--levels "abc"` → 由 `_parse_levels` 抛 `ValueError(--levels must be comma-separated integers)`，
  不是 traceback；`--levels ""` 同样被拒（`cli.py:99-109`）。未发现新漏洞。
- **边界声明**：65 条变异证明的是「这些具体修复不是摆设」，不是「无漏洞」的形式化证明；
  未覆盖项写进待办。

## 4. 假设无限时间，重审方案

最贵的设计决定是「报告即证据」：把每次运行的 config/硬件/指纹写进 JSON，gate 只读报告。这个方向是对的。
若重来，唯一会改的是把 `gate` 与 `scan` 的 SLO 判定抽成同一个纯函数（现在两处各自实现），
避免「扫描过了、门禁不过」的口径漂移——但这需要先量两处对同一报告是否真的等价，本轮未测量，不擅改。

## 5. 顶级工程师打磨一遍

- README 的 `65/65 条测试成功变红` 与实测一致（red_check 输出原文），无需改。
- 304 条测试 24.63 s，其中真实本地 SSE 服务占大头；未做并行化（会改变端口时序，风险大于收益）。
- 未动他人正在改的 `.github/workflows/pr-checks.yml`（工作区有未提交改动 + 两个 `.bak`），
  本轮提交只含本文件。

## 待办 / 未做

- [x] ~~gate 与 scan 的 SLO 判定是否等价~~ → 2026-12-04 核实：**不重复**。`gate.py` 只做报告
  完整性/指纹/客户端块一致性校验，完全不读 SLO 阈值；SLO 判定只在 `scan.py::violations` 一处。
  原待办基于错误假设，关闭。
- [ ] 负 `--levels`（如 `-1`）在 scan 里的语义未定义，未实测。
- [ ] 65 条变异之外的输入域（超长 label、非 UTF-8 端点名）未扫。
