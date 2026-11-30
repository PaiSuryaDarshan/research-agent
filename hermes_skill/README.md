# Hermes research-agent skill

The skill lets Hermes generate a research scope, show it for approval, then discover and screen papers and relay the CLI summary.

To install or update the skill, run these PowerShell commands from the repo root.

```powershell
$dest = "$env:LOCALAPPDATA\hermes\skills\research\research-agent"
New-Item -ItemType Directory -Force $dest | Out-Null
Copy-Item hermes_skill\research-agent\* $dest -Force
```

If the repo lives elsewhere, update the repo path, absolute executable paths, and workdirs in the installed `SKILL.md`.
