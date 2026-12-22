# Supercell Freebies

Automatically collects the free gifts from the [Supercell Store](https://store.supercell.com) for as many Supercell ID accounts as you like. Runs entirely on your own Windows PC, invisible in the background and at low priority.

[![Buy me a coffee on Ko-fi](https://img.shields.io/badge/Ko--fi-Buy%20me%20a%20coffee-FF5E5B?logo=ko-fi&logoColor=white)](https://ko-fi.com/spyfy)

![Dashboard](https://github.com/user-attachments/assets/9c2aae79-0626-49ff-b3e0-8969b00caa06)

## Features

- **Daily gifts, bonus track, community rewards and free offers** of every game in the store
- **Multiple accounts**, each with its own browser profile; single accounts can be paused
- **Redeem store codes** for several accounts at once, with the store's exact response
- **Dashboard** at http://127.0.0.1:8765 with history, calendar and streak
- **New games** are detected automatically from the store's home page; logos and images are always loaded live
- **Lightweight**: runs once a day shortly after the store reset (08:00 UTC) and after you sign in to Windows; if nothing is due, the script exits right away

![Redeem code](https://github.com/user-attachments/assets/b033cc1d-0f62-4067-8875-51712f6594fc)

## Requirements

- Windows 10 or 11
- [Google Chrome](https://www.google.com/chrome/)
- [Python 3](https://www.python.org/downloads/) (tick “Add python.exe to PATH” during installation, or run `winget install Python.Python.3.13`)

## Installation

1. Download **supercell-freebies.zip** from [Releases](https://github.com/Spyfy/supercell-freebies/releases/latest) and extract it in your Downloads folder.
2. Open PowerShell and run:
   ```powershell
   powershell -ExecutionPolicy Bypass -File "$env:USERPROFILE\Downloads\supercell-freebies\setup.ps1"
   ```
3. Setup copies everything to `C:\SupercellFreebies`, installs Playwright, creates two tasks in Windows Task Scheduler and opens the dashboard.
4. In the dashboard, add an account with **+** and sign in with your Supercell ID in the Chrome window.

## Update

Extract the new **supercell-freebies.zip** from [Releases](https://github.com/Spyfy/supercell-freebies/releases/latest) in your Downloads folder (replace the old folder) and run setup again:

```powershell
powershell -ExecutionPolicy Bypass -File "$env:USERPROFILE\Downloads\supercell-freebies\setup.ps1"
```

Your accounts and history are kept.

## Scheduled tasks

| Task | When | What |
|---|---|---|
| Supercell Freebies | daily 5 min after the store reset and 3 min after sign-in | collects whatever is due |
| Supercell Freebies Dashboard | at sign-in | dashboard in the background |

## Privacy

Everything stays on your PC. Sign-ins are stored in separate Chrome profiles under `C:\SupercellFreebies\profiles`. The dashboard is only reachable locally (127.0.0.1). No data is sent to third parties.

## Uninstall

```powershell
Get-ScheduledTask -TaskName "Supercell Freebies*" | Unregister-ScheduledTask -Confirm:$false
Remove-Item C:\SupercellFreebies -Recurse -Force
```

## Disclaimer

Unofficial hobby project, not affiliated with, endorsed or supported by Supercell. Supercell and all game names are trademarks of Supercell Oy. Automating the store may violate Supercell's Terms of Service. Use at your own risk. If Supercell changes the store, the script may stop working until it is updated.

## Support

This project is free. If it helps you, I'd appreciate a coffee on [Ko-fi](https://ko-fi.com/spyfy). ☕

## License

[MIT](LICENSE)
