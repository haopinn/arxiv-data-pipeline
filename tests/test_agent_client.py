import pytest

from src.client.agent_client import ask

BROKEN = ["sh", "-c", "echo out of credits >&2; exit 1"]
MISSING = ["no-such-agent-cli"]
LIMITED = ["echo", "You've hit your usage limit"]
READS_STDIN = ["cat"]
READS_ARGUMENT = ["echo", "{prompt}"]


def is_report(reply):
    return reply.startswith("#")


def test_falls_back_past_agents_that_cannot_answer(tmp_path):
    assert ask("# report", tmp_path, is_report, {"a": BROKEN, "b": MISSING, "c": LIMITED, "d": READS_STDIN}) == ("d", "# report")
    assert ask("# report", tmp_path, is_report, {"a": LIMITED, "b": READS_ARGUMENT}) == ("b", "# report")


def test_raises_when_no_agent_answers(tmp_path, capsys):
    with pytest.raises(RuntimeError):
        ask("# report", tmp_path, is_report, {"a": BROKEN, "b": LIMITED})
    assert "out of credits" in capsys.readouterr().out
