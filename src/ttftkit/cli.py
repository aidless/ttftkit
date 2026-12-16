"""命令行入口：run / gate / report。退出码 0=通过 1=不通过 2=用法或输入错误。"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import shlex
import sys
from pathlib import Path

from . import __version__
from .fake_server import start_fake_server, start_serial_fake_server, stop_fake_server
from .gate import evaluate
from .hardware import command_sampler, detect_sampler
from .report import markdown, write, write_scan
from .runner import BenchmarkFailed, run_benchmark
from .scan import scan

DEFAULT_PROMPT = "Explain in one paragraph why KV cache memory grows with context length."


def _sampler_for(args):
    """--gpu 三态：none 明确不采样；command 用给定命令；auto 探测本机工具。"""
    if args.gpu == "none":
        return None
    if args.gpu == "command":
        if not args.gpu_command:
            raise ValueError("--gpu command requires --gpu-command")
        argv = shlex.split(args.gpu_command)
        if not argv:
            raise ValueError("--gpu-command must not be empty")
        return command_sampler(argv)
    return detect_sampler()


def _load(path: str | Path) -> dict:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path}: expected a JSON object")
    return data


def _parse_kv(pairs) -> dict[str, str] | None:
    """["K=V", ...] -> {"K": "V"}；格式错误 fail-closed（配置声明错了比不声明更危险）。"""
    if not pairs:
        return None
    out: dict[str, str] = {}
    for item in pairs:
        key, sep, value = item.partition("=")
        if not sep or not key.strip():
            raise SystemExit(f"--server-env 需要 KEY=VALUE 形式，收到 {item!r}")
        out[key.strip()] = value.strip()
    return out


def cmd_run(args) -> int:
    if not math.isfinite(args.sample_interval) or args.sample_interval <= 0:
        raise ValueError(f"--sample-interval must be finite and positive, got {args.sample_interval!r}")
    sampler = _sampler_for(args)
    result = asyncio.run(
        run_benchmark(
            endpoint=args.endpoint,
            model=args.model,
            prompt=args.prompt,
            requests=args.requests,
            concurrency=args.concurrency,
            max_tokens=args.max_tokens,
            warmup=args.warmup,
            timeout_s=args.timeout,
            profile=args.profile,
            api_key=args.api_key,
            slo_ttft_ms=args.slo_ttft,
            slo_tpot_ms=args.slo_tpot,
            sampler=sampler,
            sample_interval_s=args.sample_interval,
            temperature=args.temperature,
            top_p=args.top_p,
            seed=args.seed,
            server_env=_parse_kv(args.server_env),
            arrival_rate=args.arrival_rate,
            arrival_seed=args.arrival_seed,
        )
    )
    json_path, md_path = write(result, args.output)
    summary = result["summary"]
    failed = summary["requests"] - summary["successful_requests"]
    print(f"报告：{json_path}  {md_path}")
    tps = summary["output_tokens_per_s"]
    tps_text = "n/a" if tps is None else f"{round(tps, 2)}"
    print(
        f"成功 {summary['successful_requests']}/{summary['requests']}，"
        f"错误率 {summary['error_rate']:.3f}，token 吞吐 {tps_text}"
    )
    if failed:
        print(f"ttftkit: {failed} 个请求失败，详见报告中的失败分类", file=sys.stderr)
        return 1
    return 0


def _parse_levels(text: str) -> list[int]:
    levels: list[int] = []
    for piece in text.split(","):
        piece = piece.strip()
        if not piece:
            raise ValueError(f"--levels must be comma-separated integers, got {text!r}")
        try:
            levels.append(int(piece))
        except ValueError:
            raise ValueError(f"--levels must be comma-separated integers, got {text!r}") from None
    return levels


def cmd_scan(args) -> int:
    """多级并发扫描：报「满足 SLO 的最高负载」。见 docs/papers.md C1。"""
    if not math.isfinite(args.sample_interval) or args.sample_interval <= 0:
        raise ValueError(f"--sample-interval must be finite and positive, got {args.sample_interval!r}")
    levels = _parse_levels(args.levels)
    sampler = _sampler_for(args)
    last_client: dict | None = None

    def run_level(level: int) -> dict:
        nonlocal last_client
        report = asyncio.run(
            run_benchmark(
                endpoint=args.endpoint,
                model=args.model,
                prompt=args.prompt,
                # 每个 worker 至少能拿到一个请求，否则高并发的「并发」是假的
                requests=max(args.requests, level),
                concurrency=level,
                max_tokens=args.max_tokens,
                warmup=args.warmup,
                timeout_s=args.timeout,
                profile=args.profile,
                api_key=args.api_key,
                slo_ttft_ms=args.slo_ttft,
                slo_tpot_ms=args.slo_tpot,
                sampler=sampler,
                sample_interval_s=args.sample_interval,
            )
        )
        last_client = report.get("client")
        return report

    result = scan(
        run_level,
        levels,
        slo_ttft_ms=args.slo_ttft,
        slo_tpot_ms=args.slo_tpot,
        slo_error_rate=args.slo_error_rate,
    )
    result["client"] = last_client  # 只保留最后一级的客户端读数（逐级数据在 levels[i]）
    json_path, md_path = write_scan(result, args.output)
    print(f"扫描报告：{json_path}  {md_path}")
    best = result["slo_rps"]
    if best is None:
        print("ttftkit: 没有任何级别满足 SLO", file=sys.stderr)
        return 1
    print(f"满足 SLO 的最高负载：{round(best, 3)} req/s（首次违反：{result['stopped_at']}）")
    return 0


def _print_gate_verdict(verdict) -> None:
    for check in verdict["checks"]:
        observed = check.get("observed")
        observed_text = "n/a" if observed is None else f"{observed:g}"
        print(
            f"[{check['status']:4}] {check['metric']:<24} 观测={observed_text:<12} {check.get('reason', '')}"
        )
    for reason in verdict["reasons"]:
        stream = sys.stderr if verdict["exit_code"] else sys.stdout
        print(f"ttftkit: {reason}", file=stream)
    print(f"结论：exit={verdict['exit_code']}（0=通过 1=不通过 2=配置/可比性错误）")


def cmd_gate(args) -> int:
    candidate = _load(args.report)
    policy = _load(args.policy)
    baseline = _load(args.baseline) if args.baseline else None
    verdict = evaluate(candidate, policy, baseline)
    _print_gate_verdict(verdict)
    return verdict["exit_code"]


def cmd_report(args) -> int:
    print(markdown(_load(args.report)))
    return 0


def _demo_open_loop(args) -> int:
    """开环演示：同一串行端点（服务率 10 req/s）跑闭环与开环各一轮。

    闭环 c=4 时客户端被完成速度限速，TTFT 只看到服务时间；开环按
    40 req/s 硬推（远超服务率），排队在 TTFT 里原形毕露——同一台
    「服务器」，两种负载形态给出数量级的 TTFT 读数，这正是闭环测量
    的 coordinated omission。数字仍是桩的（串行 100ms/请求），证明的
    是测量形态差异，不是任何真实端点性能。
    """
    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    server, thread = start_serial_fake_server(service_s=0.1)
    try:
        endpoint = f"http://127.0.0.1:{server.server_port}/v1/chat/completions"
        print("ttftkit demo --open-loop: 串行假端点（服务率 10 req/s，桩延迟 100ms/请求）。")
        n = 24
        closed = asyncio.run(run_benchmark(
            endpoint=endpoint, model="fake-serial", prompt=DEFAULT_PROMPT,
            requests=n, concurrency=4, max_tokens=5, warmup=0, timeout_s=60,
            profile="fake-serial-demo", sampler=None))
        opened = asyncio.run(run_benchmark(
            endpoint=endpoint, model="fake-serial", prompt=DEFAULT_PROMPT,
            requests=n, concurrency=1, max_tokens=5, warmup=0, timeout_s=60,
            profile="fake-serial-demo", sampler=None,
            arrival_rate=40.0, arrival_seed=0))
        for label, result in (("闭环 c=4", closed), ("开环 40rps", opened)):
            json_path, md_path = write(result, out_dir / f"openloop-{label.split()[0]}.json")
            s = result["summary"]
            ttft95 = s["ttft_ms"]["p95"]
            print(f"{label}：成功 {s['successful_requests']}/{s['requests']}，"
                  f"TTFT p95={ttft95:.1f} ms，报告 {json_path}")
        c95 = closed["summary"]["ttft_ms"]["p95"]
        o95 = opened["summary"]["ttft_ms"]["p95"]
        print(f"同一端点：开环 TTFT p95 是闭环的 {o95 / c95:.1f}×"
              "（差额全是闭环测不出的排队，不是服务变慢）")
        ok = (closed["summary"]["successful_requests"] == n
              and opened["summary"]["successful_requests"] == n)
        return 0 if ok else 1
    finally:
        stop_fake_server(server, thread)


def cmd_demo(args) -> int:
    """One-command offline demo: fake endpoint -> run x2 -> gate.

    The numbers are the stub's scripted delays (see fake_server.CHUNKS);
    the demo proves the chain, not any model's performance. Policy limits
    mirror configs/policy.json (absolute, generous) so the demo verdict
    does not hinge on same-stub jitter between the two runs.
    """
    if getattr(args, "open_loop", False):
        return _demo_open_loop(args)
    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    policy = {"limits": {"ttft_ms.p95": 1000, "tpot_ms.p95": 100, "error_rate": 0}}
    policy_path = out_dir / "policy.json"
    policy_path.write_text(json.dumps(policy, indent=2) + "\n", encoding="utf-8")
    server, thread = start_fake_server()
    try:
        endpoint = f"http://127.0.0.1:{server.server_port}/v1/chat/completions"
        print("ttftkit demo: 离线假端点（无 GPU / 模型 / 外网），数字是桩的固定延迟，不是真实模型性能。")
        print(f"假端点：{endpoint}（model=fake-offline）")

        def one_run(label: str) -> dict:
            result = asyncio.run(
                run_benchmark(
                    endpoint=endpoint,
                    model="fake-offline",
                    prompt=DEFAULT_PROMPT,
                    requests=args.requests,
                    concurrency=args.concurrency,
                    max_tokens=args.max_tokens,
                    warmup=0,
                    timeout_s=30,
                    profile="fake-offline-demo",
                    sampler=None,
                )
            )
            json_path, md_path = write(result, out_dir / f"{label}.json")
            summary = result["summary"]
            tps = summary["output_tokens_per_s"]
            tps_text = "n/a" if tps is None else f"{round(tps, 2)}"
            print(
                f"{label}：报告 {json_path}  {md_path}；成功 "
                f"{summary['successful_requests']}/{summary['requests']}，"
                f"错误率 {summary['error_rate']:.3f}，token 吞吐 {tps_text}"
            )
            return result

        baseline = one_run("run1")
        candidate = one_run("run2")
        verdict = evaluate(candidate, policy, baseline)
        _print_gate_verdict(verdict)
        print(
            f"演示文件：{out_dir / 'run1.json'}、{out_dir / 'run2.json'}、{policy_path}（另有同名 .md 报告）"
        )
        return verdict["exit_code"]
    finally:
        stop_fake_server(server, thread)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ttftkit", description="LLM 推理服务性能测量与回归门禁")
    # 版本号只有 __init__ 一个真相源；报 bug 时用户第一条信息就是这个
    parser.add_argument("--version", action="version", version=f"ttftkit {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="对 OpenAI 兼容端点做一次测量")
    run.add_argument("--endpoint", required=True, help="完整 URL，如 http://host:8000/v1/chat/completions")
    run.add_argument("--model", required=True)
    run.add_argument("--prompt", default=DEFAULT_PROMPT)
    run.add_argument("--requests", type=int, default=8)
    run.add_argument("--concurrency", type=int, default=1)
    run.add_argument("--max-tokens", type=int, default=32)
    run.add_argument("--warmup", type=int, default=0)
    run.add_argument("--timeout", type=float, default=60.0, help="单请求超时（秒，含整条 SSE 流的整体预算）")
    run.add_argument("--profile", default="unspecified", help="部署标识，如 rtx4090-vllm-0.6.3")
    run.add_argument("--slo-ttft", type=float, default=None, help="TTFT SLO(ms), 给出后算 goodput")
    run.add_argument("--slo-tpot", type=float, default=None, help="TPOT SLO(ms), 给出后算 goodput")
    run.add_argument("--output", default="results/run.json")
    run.add_argument("--api-key", default=os.environ.get("TTFTKIT_API_KEY"))
    run.add_argument("--gpu", choices=("auto", "none", "command"), default="auto",
                     help="显存采样：auto=探测 nvidia-smi/rocm-smi，none=不采样，command=用 --gpu-command")
    run.add_argument("--gpu-command", default=None,
                     help="自定义采样命令（须输出 nvidia-smi CSV 格式），配合 --gpu command")
    run.add_argument("--sample-interval", type=float, default=0.25,
                     help="采样间隔（秒），默认 0.25")
    run.add_argument("--temperature", type=float, default=0.0,
                     help="采样温度，默认 0（贪心解码，历史行为）")
    run.add_argument("--top-p", type=float, default=None,
                     help="nucleus 采样 top_p（0,1]，缺省不发送")
    run.add_argument("--server-env", action="append", default=None, metavar="KEY=VALUE",
                     help="服务端配置声明（可重复），如 --server-env VLLM_BATCH_INVARIANT=1。"
                          "写进报告 config.server_env，闸据此判断两份读数是否可比；"
                          "不声明就保持「未声明」，不会被当成默认值 0")
    run.add_argument("--seed", type=int, default=None,
                     help="随机种子（非负整数），缺省不发送")
    run.add_argument("--arrival-rate", type=float, default=None, metavar="RPS",
                     help="开环负载：按泊松到达率（请求/秒）派发，与完成无关；"
                          "延迟从预定派发时刻起算（抓闭环测不出的排队）。"
                          "缺省走闭环固定 worker。开环报告只与同到达率的开环报告可比")
    run.add_argument("--arrival-seed", type=int, default=0,
                     help="开环调度偏移的种子（非负整数，默认 0，可复现同一调度）")
    run.set_defaults(func=cmd_run)

    scan_cmd = sub.add_parser("scan", help="多级并发扫描：满足 SLO 的最高负载（SLO-qualified goodput）")
    scan_cmd.add_argument("--endpoint", required=True)
    scan_cmd.add_argument("--model", required=True)
    scan_cmd.add_argument("--prompt", default=DEFAULT_PROMPT)
    scan_cmd.add_argument("--levels", required=True, help="并发级别，升序逗号分隔，如 1,2,4,8")
    scan_cmd.add_argument("--requests", type=int, default=16,
                          help="每级请求数（不足该级并发时按并发数抬高）")
    scan_cmd.add_argument("--max-tokens", type=int, default=32)
    scan_cmd.add_argument("--warmup", type=int, default=0)
    scan_cmd.add_argument("--timeout", type=float, default=60.0)
    scan_cmd.add_argument("--profile", default="unspecified")
    scan_cmd.add_argument("--slo-ttft", type=float, default=None, help="TTFT p95 上限（ms）")
    scan_cmd.add_argument("--slo-tpot", type=float, default=None, help="TPOT p95 上限（ms）")
    scan_cmd.add_argument("--slo-error-rate", type=float, default=0.0, help="错误率上限，默认 0")
    scan_cmd.add_argument("--output", default="results/scan.json")
    scan_cmd.add_argument("--api-key", default=os.environ.get("TTFTKIT_API_KEY"))
    scan_cmd.add_argument("--gpu", choices=("auto", "none", "command"), default="auto")
    scan_cmd.add_argument("--gpu-command", default=None)
    scan_cmd.add_argument("--sample-interval", type=float, default=0.25)
    scan_cmd.set_defaults(func=cmd_scan)

    gate = sub.add_parser("gate", help="按策略判定一份报告能否放行")
    gate.add_argument("report")
    gate.add_argument("--policy", required=True)
    gate.add_argument("--baseline", default=None)
    gate.set_defaults(func=cmd_gate)

    report = sub.add_parser("report", help="把 JSON 报告渲染为 Markdown")
    report.add_argument("report")
    report.set_defaults(func=cmd_report)
    demo = sub.add_parser(
        "demo",
        help="一键离线演示：假端点 run×2 + gate（数字为桩的固定延迟，非真实模型性能）",
    )
    demo.add_argument("--output-dir", default="results/demo", help="演示报告输出目录")
    demo.add_argument("--requests", type=int, default=4, help="每轮请求数（默认 4）")
    demo.add_argument("--concurrency", type=int, default=2, help="并发（默认 2）")
    demo.add_argument("--max-tokens", type=int, default=5, help="单请求生成上限（默认 5）")
    demo.add_argument("--open-loop", action="store_true",
                      help="开环对比演示：串行假端点上闭环 vs 开环 TTFT 对照")
    demo.set_defaults(func=cmd_demo)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except BenchmarkFailed as exc:
        # 基础设施/服务端失败 → 「本轮不通过」（1），不是用法错误（2）
        print(f"ttftkit: error: {exc}", file=sys.stderr)
        return 1
    except (ValueError, OSError) as exc:
        print(f"ttftkit: error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
