"""开环负载（arrival_rate）：泊松到达派发暴露闭环测不出的排队。

同一串行端点（服务率 10 req/s）：
- 闭环 c=4：客户端被完成速度限速，TTFT 只看到服务时间（~100ms 量级）；
- 开环 40 req/s：按到达时刻硬推，队列在锁前堆积，晚到请求的 TTFT
  （从预定时刻起算）膨胀到秒级。

若开环实现错把「实际派发时刻」当测量起点（coordinated omission），
两边读数会接近——本测试的断言正是冲着那条退化实现写的。
"""
from __future__ import annotations

import asyncio

import pytest

from ttftkit.fake_server import start_serial_fake_server, stop_fake_server
from ttftkit.runner import run_benchmark


@pytest.fixture(scope="module")
def serial_endpoint():
    server, thread = start_serial_fake_server(service_s=0.1)
    yield f"http://127.0.0.1:{server.server_port}/v1/chat/completions"
    stop_fake_server(server, thread)


def _run(endpoint, **kw):
    return asyncio.run(run_benchmark(
        endpoint=endpoint, model="fake-serial", prompt="ping",
        warmup=0, timeout_s=60, profile="open-loop-test", sampler=None, **kw))


def test_open_loop_exposes_queueing_closed_loop_hides(serial_endpoint):
    closed = _run(serial_endpoint, requests=24, concurrency=4)
    opened = _run(serial_endpoint, requests=24, concurrency=1,
                  arrival_rate=40.0, arrival_seed=0)
    assert closed["summary"]["successful_requests"] == 24
    assert opened["summary"]["successful_requests"] == 24
    c95 = closed["summary"]["ttft_ms"]["p95"]
    o95 = opened["summary"]["ttft_ms"]["p95"]
    # 服务率 10/s、到达 40/s：队尾等待约 (24×0.1 − 0.6) ≈ 1.8s 量级。
    # 闭环 c=4 在锁前也有排队（~4×100ms），故比值实测约 4×；若开环错把
    # 派发时刻当起点（coordinated omission），比值会塌到 ~1×。阈值 3×
    # 对 CI 抖动留了余量，又能抓住退化实现。
    assert o95 > 3 * c95, f"open-loop TTFT p95={o95} vs closed={c95}"
    # 排队发生在服务端，不是客户端调度迟到：派发延迟应远小于 TTFT 膨胀。
    lags = sorted(r["scheduled_lag_ms"] for r in opened["records"] if r["ok"])
    assert lags and lags[len(lags) // 2] < 100, lags
    assert lags[-1] < 500, lags


def test_open_loop_schedule_is_seeded_and_monotonic(serial_endpoint):
    a = _run(serial_endpoint, requests=8, concurrency=1, arrival_rate=100.0, arrival_seed=7)
    b = _run(serial_endpoint, requests=8, concurrency=1, arrival_rate=100.0, arrival_seed=7)
    # 同种子 → 同一调度偏移；started_at 即预定派发时刻，严格递增且同种子一致。
    sa = [r["started_at"] for r in a["records"]]
    sb = [r["started_at"] for r in b["records"]]
    assert sa == sorted(sa) and len(set(sa)) == 8
    oa = [round(s - sa[0], 6) for s in sa]
    ob = [round(s - sb[0], 6) for s in sb]
    assert oa == ob


def test_open_loop_config_keys_only_when_open(serial_endpoint):
    closed = _run(serial_endpoint, requests=2, concurrency=1)
    opened = _run(serial_endpoint, requests=2, concurrency=1, arrival_rate=50.0, arrival_seed=3)
    # 与 server_env 同惯例：显式声明才写键；闭环报告保持老形状（历史报告可比）。
    assert "load_mode" not in closed["config"]
    assert opened["config"]["load_mode"] == "open-loop"
    assert opened["config"]["arrival_rate"] == 50.0
    assert opened["config"]["arrival_seed"] == 3
    assert all(r["scheduled_lag_ms"] is None for r in closed["records"])
    assert all(r["scheduled_lag_ms"] is not None for r in opened["records"])


@pytest.mark.parametrize("kw", [
    {"arrival_rate": 0},
    {"arrival_rate": -5.0},
    {"arrival_rate": float("nan")},
    {"arrival_rate": float("inf")},
    {"arrival_rate": True},
    {"arrival_rate": "40"},
    {"arrival_seed": -1},
    {"arrival_seed": True},
    {"arrival_seed": 1.5},
])
def test_open_loop_params_fail_closed(kw):
    with pytest.raises(ValueError):
        asyncio.run(run_benchmark(
            endpoint="http://127.0.0.1:9/v1/chat/completions", model="m",
            prompt="p", requests=1, sampler=None, **kw))
