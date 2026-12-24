"""The README's first demo must show what the README says, every time it is run."""

import re
import shlex
from pathlib import Path

import pytest

from revenue_engine import audit, config, demo, pipeline

README = (Path(__file__).resolve().parent.parent / "README.md").read_text()
LEAD = "data/inbound/lead_002.json"


def _run(monkeypatch, command):
    """Run one `uv run python -m revenue_engine.demo ...` line from the README."""
    monkeypatch.setattr("sys.argv", shlex.split(command)[4:])
    demo.main()


@pytest.fixture
def commands(tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.chdir(config.ROOT)
    monkeypatch.setattr(config, "RUNS_DIR", tmp_path)
    pipeline.run(LEAD)          # the repo ships with a proposal already waiting
    lines = [l for l in README.splitlines() if l.startswith("uv run") and LEAD in l]
    return lines[0], next(l for l in lines if "--approve" in l)


def test_first_demo_shows_the_tie_even_when_run_twice(commands, monkeypatch, capsys):
    show, approve = commands
    for command in (show, show, approve, show):
        _run(monkeypatch, command)
        out = capsys.readouterr().out
        if command == show:
            assert "TIE_BREAK" in out and "[fallback]" in out
            assert "85.7" in out and "Hivemetric" in out and "Pinemetric" in out
            assert "FINAL STATUS: pending_approval" in out


def test_the_tail_after_approving_shows_the_fallback_and_the_approval(commands, monkeypatch):
    for command in commands:
        _run(monkeypatch, command)
    n = int(re.search(r"^tail -(\d+) runs/audit.jsonl", README, re.M).group(1))
    tail = {r["stage"]: r for r in audit.read_tail(n)}
    assert tail["tie_break"]["fallback_used"] is True
    assert "assignment_applied" in tail
