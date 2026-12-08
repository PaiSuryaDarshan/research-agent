import ast
import importlib.util
import re
import textwrap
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


def test_hermes_skill_flags_exist_in_cli_help(capsys):
    skill_flags = set(re.findall(r"(?<![\w-])--[a-z][a-z-]*\b", SKILL_PATH.read_text(encoding="utf-8")))
    assert "--resume" in skill_flags
    assert "--approve" not in skill_flags
    help_flags = set()
    for command in ("run", "scope", "parse"):
        with pytest.raises(SystemExit) as result:
            main([command, "--help"])
        assert result.value.code == 0
        help_flags.update(re.findall(r"(?<![\w-])--[a-z][a-z-]*\b", capsys.readouterr().out))
    assert skill_flags <= help_flags


def test_hermes_skill_requires_running_the_pipeline_first():
    skill = SKILL_PATH.read_text(encoding="utf-8")
    assert not re.search(r"(?im)^#{1,6}\s+Prerequisites\b", skill)
    assert "Never switch to arxiv" in skill


def test_hermes_skill_checks_run_status():
    skill = SKILL_PATH.read_text(encoding="utf-8")
    assert 'research-agent.exe status \\"<run folder>\\"' in skill


def test_hermes_skill_opens_popup_and_never_edits_files():
    skill = SKILL_PATH.read_text(encoding="utf-8")
    assert "Approval happens only in the pop-up" in skill
    assert "Change the scope only with the scope command." in skill
    assert 'research-agent.exe scope \\"<run folder>\\" --add-query' in skill
    assert "Never create, edit or delete any file, including scope.json and state.json." in skill
    assert "edit only the" not in skill
    assert "json.tool" not in skill
    assert "--yes" not in skill

    run_commands = []
    for example in re.findall(r"```python\n(.*?)\n\s*```", skill, flags=re.S):
        tree = ast.parse(textwrap.dedent(example))
        for call in ast.walk(tree):
            if isinstance(call, ast.Call) and isinstance(call.func, ast.Name) and call.func.id == "terminal":
                args = {arg.arg: ast.literal_eval(arg.value) for arg in call.keywords}
                if "research-agent.exe run " in args["command"]:
                    assert args["background"] is True
                    assert args["timeout"] == 1500
                    run_commands.append(args["command"])
    assert run_commands == [
        'D:/CodeDevelopment/AgenticSystem/research-agent/.venv/Scripts/'
        'research-agent.exe run "<topic>" --command-timeout 1500',
        'D:/CodeDevelopment/AgenticSystem/research-agent/.venv/Scripts/'
        'research-agent.exe run --resume "<run folder>" --command-timeout 1500',
    ]
