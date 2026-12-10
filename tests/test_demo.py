"""ttftkit demo: one command, fake endpoint, run x2 + gate.

The demo numbers are the stub's scripted delays; the test pins the
contract a stranger relies on: exit 0, both run reports + policy on
disk, all requests successful, and the output says the numbers are not
real model performance.
"""

import json

from ttftkit.cli import main


def test_demo_end_to_end(tmp_path, capsys):
    out_dir = tmp_path / "demo"
    rc = main(["demo", "--output-dir", str(out_dir)])
    out = capsys.readouterr().out
    assert rc == 0, out
    assert "不是真实模型性能" in out
    assert "exit=0" in out
    for name in ("run1.json", "run2.json", "policy.json", "run1.md", "run2.md"):
        assert (out_dir / name).is_file(), name
    for name in ("run1.json", "run2.json"):
        report = json.loads((out_dir / name).read_text())
        summary = report["summary"]
        assert summary["requests"] == 4
        assert summary["successful_requests"] == 4
        assert summary["error_rate"] == 0
        assert report["config"]["model"] == "fake-offline"
        assert report["config"]["profile"] == "fake-offline-demo"
    policy = json.loads((out_dir / "policy.json").read_text())
    assert policy["limits"]["error_rate"] == 0


def test_demo_invalid_requests_is_usage_error(tmp_path):
    # run_benchmark validates fail-closed; the CLI maps that to exit 2.
    assert main(["demo", "--requests", "0", "--output-dir", str(tmp_path)]) == 2
