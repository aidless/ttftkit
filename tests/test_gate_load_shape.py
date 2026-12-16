"""负载形态可比性：闭环与开环不可互比，开环之间到达率必须一致。

与 server_env 同一教训：配置不同的两份读数放一起比，会把实验设计
差异误判成性能退化。缺 load_mode 键的报告（本键引入前的全部历史
实测）读成 closed-loop，历史互比不变。
"""
from __future__ import annotations

from ttftkit.gate import evaluate

POLICY = {"regressions": {"output_tokens_per_s": 10}}


def _report(value=100.0, **config_overrides):
    config = {
        "protocol": "openai-chat-stream", "model": "tiny", "concurrency": 1,
        "max_tokens": 8, "requests": 4,
        "prompt_sha256": "a" * 64, "profile": "test",
    }
    config.update(config_overrides)
    summary = {
        "requests": 4, "successful_requests": 4, "error_rate": 0.0,
        "output_tokens_per_s": value,
    }
    return {"kind": "run", "config": config, "summary": summary}


class TestLoadShape:
    def test_both_legacy_closed_loop_comparable(self):
        r = evaluate(_report(), POLICY, baseline=_report())
        assert r["exit_code"] == 0, r["reasons"]

    def test_open_vs_closed_incomparable_not_failed(self):
        base = _report()
        cand = _report(load_mode="open-loop", arrival_rate=40.0, arrival_seed=0)
        r = evaluate(cand, POLICY, baseline=base)
        assert r["exit_code"] == 2, r
        assert any("load_mode" in why for why in r["reasons"]), r["reasons"]

    def test_open_rate_differs_incomparable(self):
        base = _report(load_mode="open-loop", arrival_rate=40.0, arrival_seed=0)
        cand = _report(load_mode="open-loop", arrival_rate=80.0, arrival_seed=0)
        r = evaluate(cand, POLICY, baseline=base)
        assert r["exit_code"] == 2, r
        assert any("arrival_rate" in why for why in r["reasons"]), r["reasons"]

    def test_open_same_rate_different_seed_comparable(self):
        base = _report(load_mode="open-loop", arrival_rate=40.0, arrival_seed=0)
        cand = _report(load_mode="open-loop", arrival_rate=40.0, arrival_seed=99)
        r = evaluate(cand, POLICY, baseline=base)
        assert r["exit_code"] == 0, r["reasons"]

    def test_open_missing_rate_incomparable(self):
        base = _report(load_mode="open-loop", arrival_rate=40.0, arrival_seed=0)
        cand = _report(load_mode="open-loop", arrival_seed=0)
        r = evaluate(cand, POLICY, baseline=base)
        assert r["exit_code"] == 2, r["reasons"]

    def test_unknown_load_mode_incomparable(self):
        base = _report(load_mode="turbo-loop")
        r = evaluate(_report(), POLICY, baseline=base)
        assert r["exit_code"] == 2, r["reasons"]

    def test_regression_still_fails_when_shapes_match(self):
        # 形状检查不许把真退化洗成不可比：同为开环、退化超限照常 FAIL(1)。
        base = _report(value=100.0, load_mode="open-loop", arrival_rate=40.0, arrival_seed=0)
        cand = _report(value=50.0, load_mode="open-loop", arrival_rate=40.0, arrival_seed=1)
        r = evaluate(cand, POLICY, baseline=base)
        assert r["exit_code"] == 1, r
