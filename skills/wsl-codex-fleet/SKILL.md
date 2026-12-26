---
name: wsl-codex-fleet
description: Dispatch an authorized batch of independent Linux Codex CLI sessions through WSL from Windows and reconcile the live run with private receipts.
---

Find the installed distribution using `wsl.exe --list --verbose`. Select its existing Linux login with `--user` if needed. Run the bridge from a local drive using Python or the PowerShell wrapper. Keep the credentials in WSL. An agent reading a task manifest must have permission for every path it receives.

```powershell
python -B .\bridge.py --distro Ubuntu --json doctor
python -B .\bridge.py --distro Ubuntu --json run tasks.json --jobs 4 --dry-run
python -B .\bridge.py --distro Ubuntu --json run tasks.json --jobs 4 --run-id check01 --ephemeral
```

Replace Ubuntu with the selected distribution. Use one explicit private state root consistently when crossing directories. For actual writes require separate worktrees and `--allow-write`. Review both host and guest memory. Use `status --tasks`, `read`, and `cancel` with the same run ID. Verify outputs independently and report running, queued, failed, and delivered counts separately. Consult the [bridge guide](../../README.md) for path conventions and testing.
