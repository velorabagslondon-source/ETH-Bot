# ETH Signal Bot v5 — macOS DMG Build Guide

> **Target:** macOS High Sierra 10.13 (Mid-2010 Mac)  
> **Built for:** Python 3.9 · py2app · hdiutil

---

## What you get

| File | Purpose |
|---|---|
| `launcher.py` | macOS GUI app (Tkinter) that starts/stops the bot |
| `setup.py` | py2app build config — creates `ETHSignalBot.app` |
| `create_dmg.sh` | Automated script that builds the `.app` + `.dmg` |
| `install_python39.sh` | One-time Python 3.9 installer |
| `main.py` | Bot entry point (called by the GUI launcher) |
| `requirements.txt` | Python dependencies |
| `app/` | Full bot source code |

---

## Step 1 — Install Python 3.9 (do this once)

Open **Terminal** and run:

```bash
cd ~/Desktop/ETHSignalBot
chmod +x install_python39.sh
./install_python39.sh
```

This downloads and installs Python 3.9.13 from python.org.  
It's the last version that supports macOS High Sierra.

**Already have Python 3.9?** Skip to Step 2.

---

## Step 2 — Build the DMG

```bash
chmod +x create_dmg.sh
./create_dmg.sh
```

The script will:
1. Create a Python virtual environment
2. Install all dependencies + py2app
3. Build `ETHSignalBot.app` via py2app
4. Create `ETHSignalBot.dmg` using macOS's built-in `hdiutil`

This takes **2–5 minutes** on a 2010 Mac.

---

## Step 3 — Install from the DMG

1. Double-click **`ETHSignalBot.dmg`**
2. Drag **ETH Signal Bot** → **Applications** folder
3. Eject the DMG

### First launch (Gatekeeper bypass — required for unsigned apps)

Right-click the app in Applications → **Open** → click **Open** in the dialog.  
You only need to do this once.

---

## Step 4 — First-run Setup Wizard

When the app opens you'll see a setup wizard:

| Field | Where to get it |
|---|---|
| **Telegram Bot Token** | Create a bot at [@BotFather](https://t.me/BotFather) |
| **Chat / Channel ID** | Forward a message to [@userinfobot](https://t.me/userinfobot) |
| **Admin IDs** | Your Telegram user ID (same bot above) |
| **Deribit Client ID/Secret** | [deribit.com → API](https://www.deribit.com/account/api) — leave blank for paper mode |

Click **Save & Continue** — your `.env` is written inside the app bundle.

---

## Step 5 — Start the Bot

Click **▶ Start Bot** in the main window.

- The live log console shows all output
- Click **🌐 Open Dashboard** to open `http://localhost:8080`
- Click **■ Stop** for a clean shutdown

---

## Troubleshooting

### "App is damaged" / can't open
```bash
xattr -rd com.apple.quarantine /Applications/ETH\ Signal\ Bot.app
```

### py2app build fails with SSL error
```bash
/Applications/Python\ 3.9/Install\ Certificates.command
```
Then re-run `./create_dmg.sh`.

### Port 8080 already in use
Edit `~/.../ETH Signal Bot.app/Contents/Resources/.env`  
Change `DASHBOARD__PORT=8080` to any free port (e.g. `8090`).

### Bot starts but no signals appear
- Check your Telegram Bot Token and Chat ID in ⚙ Settings
- Make sure `PAPER_MODE=true` (paper mode needs no Deribit keys)
- Check the log console for `ERROR` lines

---

## File locations inside the .app bundle

```
ETH Signal Bot.app/
└── Contents/
    └── Resources/
        ├── .env          ← your credentials (auto-created by wizard)
        ├── .env.example  ← reference copy
        ├── main.py       ← bot entry point
        ├── launcher.py   ← GUI
        ├── scheduler.py
        ├── app/          ← full bot source
        ├── data/         ← SQLite database
        └── logs/         ← log files
```

Click **📁 Show Logs** in the app to open the logs folder directly.

---

## Rebuild after code changes

```bash
rm -rf build dist
./create_dmg.sh
```

---

*ETH Signal Bot v5 · High Sierra 10.13 Compatible*
