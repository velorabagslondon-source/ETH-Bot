[app]

# ─────────────────────────────────────────────────────────────────────────
# ETH Signal Bot — Android (Buildozer / python-for-android)
#
# Build with:
#   pip install buildozer cython==0.29.36
#   buildozer android debug
#
# First build downloads Android SDK + NDK (~5 GB) and compiles every C
# extension recipe — expect ~45–60 min on a clean machine. Subsequent
# builds reuse the cache (~2–5 min).
# ─────────────────────────────────────────────────────────────────────────

title = ETH Signal Bot
package.name = ethsignalbot
package.domain = com.velorabagslondon

source.dir = .

# Use a non-default Kivy entrypoint so we don't collide with the bot's
# existing ``main.py`` (which is the asyncio runtime entrypoint).
source.main = android_main.py

# What to include in the APK. Keep it tight — we don't want test fixtures,
# screenshots, the local venv, or build caches inside the APK.
source.include_exts = py,png,jpg,kv,atlas,html,htm,css,js,json,svg,ttf,otf,db,txt,md,yaml,yml
source.include_patterns = app/**,resources/**,data/.gitkeep

source.exclude_exts = pyc,pyo,log,db-journal
source.exclude_dirs = tests,docs,build,dist,.git,.github,.venv,.buildozer,.buildozer-venv,__pycache__,android_build,bin
source.exclude_patterns = .env,.env.local,*.dmg,*.zip,data/*.db,logs/*.log

version = 1.0.0

# ─────────────────────────────────────────────────────────────────────────
# Python requirements
# ─────────────────────────────────────────────────────────────────────────
# python-for-android resolves these in order; entries with a leading
# `==X.Y.Z` lock the version, otherwise p4a uses its recipe's pinned
# version (or the latest release if no recipe exists).
#
# Recipes that p4a maintains and that this app relies on:
#   python3, kivy, android, hostpython3, openssl, sqlite3,
#   numpy, pandas, sqlalchemy, requests, aiohttp, multidict, yarl,
#   frozenlist, attrs, certifi, urllib3, idna, charset-normalizer,
#   six, python-dateutil, pytz
#
# Pure-Python deps (no recipe needed — p4a installs them via pip into
# the on-device site-packages):
#   flask, flask-cors, jinja2, markupsafe, werkzeug, itsdangerous, click,
#   blinker, aiogram, magic-filter, loguru, structlog, aiofiles, aiosignal,
#   async-timeout, propcache, sniffio, anyio, exceptiongroup, h11, httpcore,
#   httpx, tenacity, python-dotenv, typing-extensions, annotated-types,
#   pydantic, pydantic-core, pydantic-settings, apscheduler, tzdata,
#   tzlocal, psutil

requirements =
    python3,
    kivy==2.3.1,
    android,
    pyjnius,
    openssl,
    sqlite3,
    certifi,
    charset-normalizer,
    idna,
    urllib3,
    requests,
    six,
    python-dateutil,
    pytz,
    tzdata,
    tzlocal,
    typing-extensions,
    annotated-types,
    pydantic,
    pydantic-core,
    pydantic-settings,
    python-dotenv,
    click,
    blinker,
    itsdangerous,
    markupsafe,
    jinja2,
    werkzeug,
    flask==3.0.3,
    flask-cors,
    sqlalchemy==2.0.30,
    apscheduler,
    loguru,
    structlog,
    numpy==1.26.4,
    pandas==2.2.2,
    aiofiles,
    sniffio,
    anyio,
    exceptiongroup,
    h11,
    httpcore,
    httpx,
    tenacity,
    attrs,
    multidict,
    frozenlist,
    propcache,
    yarl,
    async-timeout,
    aiosignal,
    aiohttp==3.9.5,
    magic-filter,
    aiogram==3.13.1,
    psutil

# Local p4a recipes can be dropped into ``android/recipes/<name>/__init__.py``
# if a stock recipe is missing. We don't need any custom recipes yet, but
# the directory is reserved.
# p4a.local_recipes = ./android/recipes

# ─────────────────────────────────────────────────────────────────────────
# Android-specific configuration
# ─────────────────────────────────────────────────────────────────────────
[android]

# Target Android 11+ (Redmi Note 8 ships Android 9–11). minapi 28 = Android 9.
api = 31
minapi = 28

# NDK 25b is the version python-for-android currently builds against
# reliably for numpy/pandas + the OpenSSL recipe.
ndk = 25b

# arm64-v8a only — Redmi Note 8 is 64-bit ARM. Skipping armeabi-v7a halves
# the APK size and roughly halves the build time.
archs = arm64-v8a

# Permissions the bot actually needs:
#   INTERNET            — Deribit API, Telegram API, AI providers
#   FOREGROUND_SERVICE  — keep the bot alive while in background
#   WAKE_LOCK           — prevent the CPU from sleeping mid-scan
#   POST_NOTIFICATIONS  — display the foreground-service notification (Android 13+)
#   RECEIVE_BOOT_COMPLETED — autostart on boot (Phase 5; harmless to declare now)
permissions = INTERNET,FOREGROUND_SERVICE,WAKE_LOCK,POST_NOTIFICATIONS,RECEIVE_BOOT_COMPLETED

# Foreground services. Format: "ServiceName:script.py:type"
# - botservice:    arbitrary internal name; class becomes ServiceBotservice
# - foreground:    runs as Android foreground service (sticky notification,
#                  not killed under normal memory pressure)
services = Botservice:android_service.py:foreground

# Preserve the layout user expects for a portrait phone app.
orientation = portrait
fullscreen = 0

# Kivy hides the soft keyboard in fullscreen apps; we don't need that here.
android.allow_backup = False
android.private_storage = True

# Useful gradle hooks — left blank for now, room for Phase 5 to add
# things like an icon, splash, signing config, or release-build flags.
# android.add_aars =
# android.add_jars =
# android.add_src =
# android.gradle_dependencies =
# android.add_gradle_repositories =

# Logcat tags — handy to grep when debugging on-device:
# android.logcat_filters = *:S python:D


# ─────────────────────────────────────────────────────────────────────────
# Buildozer behaviour
# ─────────────────────────────────────────────────────────────────────────
[buildozer]

# 0 = error, 1 = info, 2 = debug. Bump to 2 while iterating.
log_level = 2
warn_on_root = 0
