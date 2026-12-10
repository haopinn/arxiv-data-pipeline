"""Ask whichever coding agent CLI works today: Claude Code, then Codex, then agy. All of them are read-only."""
import subprocess
from pathlib import Path
from typing import Callable

HOME = Path.home()
TIMEOUT_SECONDS = 1200


def agent_commands(readable: list[Path]) -> dict[str, list[str]]:
    """In order of preference. Subscriptions come and go, so any of them may fail."""
    # agy writes files without asking in print mode, so it only sees `readable`, its CLI and its own state.
    agy_sandbox = ["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp",
                   "--tmpfs", str(HOME), "--bind", str(HOME / ".gemini"), str(HOME / ".gemini"),
                   "--unshare-pid", "--die-with-parent"]
    for path in [HOME / ".local/bin", *readable]:
        agy_sandbox += ["--ro-bind", str(path), str(path)]
    return {
        "claude": ["claude", "-p", "--model", "opus", "--safe-mode", "--no-session-persistence",
                   "--tools", "Read,Grep,Glob", "--allowedTools", "Read,Grep,Glob"],
        "codex": ["codex", "exec", "-s", "read-only", "--ephemeral", "--ignore-user-config", "--color", "never", "-"],
        # agy only takes the prompt as an argument, and Linux limits one argument to 128 KB.
        "agy": [*agy_sandbox, "agy", "--sandbox", "-p", "{prompt}"],
    }


def ask(prompt: str, workdir: Path, accept: Callable[[str], bool], commands: dict[str, list[str]]) -> tuple[str, str]:
    """Return (agent name, reply) from the first agent whose reply passes `accept`."""
    for name, command in commands.items():
        try:
            reply = subprocess.run(
                [prompt if part == "{prompt}" else part for part in command],
                input="" if "{prompt}" in command else prompt,
                capture_output=True, text=True, check=True, timeout=TIMEOUT_SECONDS, cwd=workdir,
            ).stdout.strip()
        except FileNotFoundError:
            problem = "not installed"
        except subprocess.CalledProcessError as error:
            problem = f"exit code {error.returncode}: {(error.stderr + error.stdout).strip()[-300:]}"
        except subprocess.TimeoutExpired:
            problem = f"no reply in {TIMEOUT_SECONDS} seconds"
        else:
            if accept(reply):
                return name, reply
            problem = f"unusable reply: {reply[:300]}"
        print(f"{name} failed, {problem}", flush=True)
    raise RuntimeError(f"No agent could answer: {', '.join(commands)}")
