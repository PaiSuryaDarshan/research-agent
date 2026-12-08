import os
import re
from pathlib import Path

from dotenv import dotenv_values

PARSE_RESERVE_SECONDS = 5 * 60 + 25 * 25
FALLBACK_PARSE_MINUTES = 20
HERMES_SKILL_TIMEOUT = 1500


def _seconds(value: str | None) -> int | None:
    if value and (clean := value.strip().strip("'\"")).isascii() and clean.isdecimal():
        return int(clean) or None
    return None


def _profile_timeout(home: Path) -> tuple[int | None, str]:
    # Read the scalar terminal.timeout without bringing YAML into this project.
    try:
        lines = (home / "config.yaml").read_text(encoding="utf-8-sig").splitlines()
    except OSError:
        lines = []
    terminal = False
    indent = None
    for line in lines:
        content = line.partition("#")[0].rstrip()
        if not content:
            continue
        if not content[0].isspace():
            terminal = content == "terminal:"
            indent = None
        elif terminal:
            level = len(content) - len(content.lstrip())
            indent = level if indent is None else min(indent, level)
            if level == indent and (match := re.fullmatch(r"timeout:\s*(.*)", content.strip())):
                if value := _seconds(match[1]):
                    return value, "Hermes config.yaml terminal.timeout"
    try:
        settings = dotenv_values(home / ".env", interpolate=False)
    except OSError:
        settings = {}
    if value := _seconds(settings.get("TERMINAL_TIMEOUT")):
        return value, "Hermes .env TERMINAL_TIMEOUT"
    return None, "fallback (Hermes timeout unavailable)"


def parse_budget(command_timeout: int | None = None) -> dict:
    if command_timeout is not None:
        timeout, source = command_timeout, "--command-timeout"
    elif value := _seconds(os.getenv("TERMINAL_TIMEOUT")):
        timeout, source = value, "TERMINAL_TIMEOUT environment"
    else:
        home = os.getenv("HERMES_HOME")
        local = os.getenv("LOCALAPPDATA")
        profile = Path(home).expanduser() if home else Path(local) / "hermes" if local else Path.home() / ".hermes"
        timeout, source = _profile_timeout(profile)
    minutes = FALLBACK_PARSE_MINUTES if timeout is None else max(0, timeout - PARSE_RESERVE_SECONDS) / 60
    return {"command_timeout_seconds": timeout, "source": source, "reserve_seconds": PARSE_RESERVE_SECONDS,
            "max_minutes": minutes}
