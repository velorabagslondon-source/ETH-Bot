# ETH Signal Bot — Android (APK) build guide

This document describes how to build the Android APK from source. End users
do **not** need to read this — they just install the prebuilt APK delivered
via the Devin session / GitHub Releases.

---

## Architecture overview

```
┌────────────────────────────────────────────────┐
│  Android APK                                   │
│                                                │
│  ┌─────────────────────────────────────────┐   │
│  │ android_main.py  (Kivy, UI process)     │   │
│  │   • Start / Stop button                  │   │
│  │   • Status label (reads heartbeat file)  │   │
│  │   • Open-dashboard intent → 127.0.0.1:8080│  │
│  │   • (Phase 4) WebView + Settings screens │   │
│  └─────────────────────────────────────────┘   │
│                       ⇕                        │
│  ┌─────────────────────────────────────────┐   │
│  │ android_service.py  (foreground service)│   │
│  │   • Calls main.main() — full bot stack: │   │
│  │       – Flask dashboard (127.0.0.1:8080)│   │
│  │       – aiogram Telegram bot             │   │
│  │       – APScheduler scan loop            │   │
│  │       – sync SQLAlchemy + sqlite3        │   │
│  │   • Writes data/service_heartbeat.txt    │   │
│  └─────────────────────────────────────────┘   │
└────────────────────────────────────────────────┘
```

The **UI process** (`android_main.py`) and the **service process**
(`android_service.py`) are independent Python interpreters launched by
python-for-android. They communicate via the heartbeat file in app-private
storage (kept simple on purpose — Phase 3 may swap this for OSC if we need
two-way control).

## Prerequisites (Linux build host)

The APK is built on Linux. macOS hosts can build too, but Linux is the
tested path. You do not need to install Android Studio or the NDK by hand —
Buildozer downloads everything on first run.

```bash
sudo apt update
sudo apt install -y \
    build-essential ccache git \
    openjdk-17-jdk \
    autoconf libtool pkg-config \
    zlib1g-dev libffi-dev libssl-dev \
    libncurses5-dev libncursesw5-dev \
    cmake unzip zip
```

Python 3.9+ is required for Buildozer itself.

## Build

```bash
cd ETH-Bot
python -m venv .buildozer-venv
source .buildozer-venv/bin/activate
pip install --upgrade pip setuptools wheel
pip install buildozer cython==0.29.36

# First debug build — downloads SDK/NDK (~5 GB), expect 45–60 min.
buildozer android debug

# APK lands in:
ls bin/ethsignalbot-1.0.0-arm64-v8a-debug.apk
```

For an unsigned release build:

```bash
buildozer android release
# Outputs an unsigned APK; sign with apksigner / jarsigner before
# distributing on Google Play. Sideloading does not require signing.
```

## Install on phone

Sideload via USB (developer options → USB debugging on, then `adb install`)
or transfer the APK file to the phone and tap to install (allow install
from unknown sources for the file manager).

```bash
adb install -r bin/ethsignalbot-1.0.0-arm64-v8a-debug.apk
adb logcat -s python:D     # tail logs
```

## Runtime layout on device

| Path                                               | Contents                          |
|----------------------------------------------------|-----------------------------------|
| `/data/data/com.velorabagslondon.ethsignalbot/`    | Private app dir (DB + logs)       |
| `…/files/data/signals.db`                          | Sync sqlite database              |
| `…/files/data/service_heartbeat.txt`               | Heartbeat file UI reads           |
| `…/files/logs/app_YYYY-MM-DD.jsonl`                | Loguru JSONL log sink             |

## What changed from the desktop build

| Concern                          | Desktop (PR #1)                  | Android (this branch)                |
|----------------------------------|----------------------------------|---------------------------------------|
| Database driver                  | aiosqlite + greenlet (PR #1)     | sync sqlite3 + sync SQLAlchemy        |
| GUI                              | Tkinter (`launcher.py --gui`)    | Kivy (`android_main.py`)              |
| Headless service                 | `launcher.py --headless`         | Foreground Service via p4a            |
| Dashboard                        | Flask on 127.0.0.1:8080          | Flask on 127.0.0.1:8080 (in service)  |
| Telegram delivery                | aiogram polling                  | aiogram polling (no change)           |

## Phases

- [x] **Phase 1** (PR #3): drop async-SQLAlchemy/aiosqlite/greenlet for cross-platform pip install.
- [ ] **Phase 2** (this PR): Buildozer + Kivy entrypoint + service skeleton.
- [ ] **Phase 3**: hook Start/Stop UI to the foreground service properly,
       persist user-edited `.env` to private storage, request battery
       optimization exclusion, surface signal counts in the UI.
- [ ] **Phase 4**: in-app WebView screen for the Flask dashboard + a
       Settings screen for editing `.env` values.
- [ ] **Phase 5**: signed release APK + GitHub Actions / artifact delivery.
