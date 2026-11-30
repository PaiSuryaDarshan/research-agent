import importlib.util
import re
from pathlib import Path

import pytest

from research_agent.cli import main


SKILL_PATH = Path(__file__).resolve().parents[1] / "hermes_skill" / "research-agent" / "SKILL.md"


def test_hermes_skill_frontmatter():
    assert SKILL_PATH.is_file()
    lines = SKILL_PATH.read_text(encoding="utf-8").splitlines()
    assert lines[0] == "---"
    end = lines.index("---", 1)
    if importlib.util.find_spec("yaml") is not None:
        import yaml

        metadata = yaml.safe_load("\n".join(lines[1:end]))
    else:
        # Read the top-level fields in this fixed frontmatter without a YAML dependency.
        metadata = {}
        for line in lines[1:end]:
            if line and not line[0].isspace():
                key, value = line.split(":", 1)
                metadata[key] = value.strip().strip("\"'")
    assert metadata["name"] == "research-agent"


def test_hermes_skill_uses_short_shell_neutral_instructions():
    skill = SKILL_PATH.read_text(encoding="utf-8")
    assert "& '" not in skill
    assert "python.exe -c" not in skill
    assert "D:/CodeDevelopment/AgenticSystem/research-agent/.venv/Scripts/research-agent.exe" in skill
    assert len(skill.splitlines()) <= 120


def test_hermes_skill_flags_exist_in_run_help(capsys):
    skill_flags = set(re.findall(r"(?<![\w-])--[a-z][a-z-]*\b", SKILL_PATH.read_text(encoding="utf-8")))
    assert {"--resume", "--approve"} <= skill_flags
    with pytest.raises(SystemExit) as result:
        main(["run", "--help"])
    assert result.value.code == 0
    help_flags = set(re.findall(r"(?<![\w-])--[a-z][a-z-]*\b", capsys.readouterr().out))
    assert skill_flags <= help_flags


def test_hermes_skill_requires_running_the_pipeline_first():
    skill = SKILL_PATH.read_text(encoding="utf-8")
    assert not re.search(r"(?im)^#{1,6}\s+Prerequisites\b", skill)
    assert "Never switch to arxiv" in skill
