# Hermes research-agent skill

The skill lets Hermes generate a research scope, show it for approval, then discover and screen papers and report the results.

For a first install, run these PowerShell commands from the repo root.

```powershell
New-Item -ItemType Directory -Force "$env:LOCALAPPDATA\hermes\skills\research" | Out-Null
Copy-Item -Recurse -Force hermes_skill\research-agent "$env:LOCALAPPDATA\hermes\skills\research\research-agent"
```

If the repo lives elsewhere, update the repo path and each example's workdir in the installed `SKILL.md`.
