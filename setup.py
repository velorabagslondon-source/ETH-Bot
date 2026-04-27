"""
setup.py — py2app build script for ETH Signal Bot macOS .app

Usage (run on your Mac):
    pip install py2app
    python setup.py py2app

Output: dist/ETHSignalBot.app
Then drag that .app into a DMG.
"""

from setuptools import setup

APP = ["launcher.py"]

DATA_FILES = [
    ("", [".env.example", "requirements.txt"]),
    ("app", ["app/__init__.py"]),
    ("data", []),
    ("logs", []),
    ("resources", ["resources/icon.icns"]),
]

OPTIONS = {
    "py2app": {
        "app": APP,
        "argv_emulation": False,          # must be False on High Sierra
        "iconfile": "resources/icon.icns",
        "plist": {
            "CFBundleName": "ETH Signal Bot",
            "CFBundleDisplayName": "ETH Signal Bot",
            "CFBundleIdentifier": "com.ethsignalbot.app",
            "CFBundleVersion": "5.0.0",
            "CFBundleShortVersionString": "5.0",
            "NSHumanReadableCopyright": "ETH Signal Bot v5",
            "LSMinimumSystemVersion": "10.13.0",
            "NSHighResolutionCapable": True,
            "LSUIElement": False,           # show in Dock
            "NSRequiresAquaSystemAppearance": False,
        },
        "packages": [
            "app",
            "aiohttp",
            "aiofiles",
            "aiogram",
            "flask",
            "sqlalchemy",
            "aiosqlite",
            "pydantic",
            "pydantic_settings",
            "dotenv",
            "numpy",
            "structlog",
            "psutil",
            "apscheduler",
            "dateutil",
            "pytz",
        ],
        "includes": [
            "asyncio",
            "threading",
            "sqlite3",
            "ssl",
            "json",
            "logging",
            "tkinter",
            "tkinter.ttk",
            "tkinter.scrolledtext",
        ],
        "excludes": [
            "test",
            "unittest",
            "distutils",
        ],
        "semi_standalone": False,
        "site_packages": True,
    }
}

setup(
    name="ETHSignalBot",
    version="5.0.0",
    description="ETH Deribit Options Signal Bot",
    app=APP,
    data_files=DATA_FILES,
    options=OPTIONS,
    setup_requires=["py2app"],
)
