"""
launcher.py — ETH Signal Bot v5 · Single-command launcher
══════════════════════════════════════════════════════════
Run modes:
  python launcher.py             # auto: GUI on macOS desktop, headless otherwise
  python launcher.py --headless  # force CLI / no GUI (for servers / Docker)
  python launcher.py --gui       # force the Premium macOS Tk GUI

Headless mode boots the same services the GUI's "Start Bot" button does:
  • Flask dashboard         (background thread)
  • Telegram bot            (asyncio task, only if a real token is set)
  • Background schedulers   (scan loop + tracking)

GUI mode keeps the original Obsidian × Gold trading-terminal experience.
"""

from __future__ import annotations

import argparse
import math
import os
import queue
import signal
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path
from typing import Callable, Optional

# ── Path resolution ───────────────────────────────────────────────────────────
if getattr(sys, "frozen", False):
    BASE_DIR = Path(sys.executable).parent.parent / "Resources"
else:
    BASE_DIR = Path(__file__).parent

ENV_FILE = BASE_DIR / ".env"
MAIN_PY = BASE_DIR / "main.py"
DATA_DIR = BASE_DIR / "data"
LOG_DIR = BASE_DIR / "logs"

DATA_DIR.mkdir(parents=True, exist_ok=True)
LOG_DIR.mkdir(parents=True, exist_ok=True)

# Make `import app.*` work whether launched from inside or outside the project.
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))


def _gui_available() -> bool:
    """Return True if a usable Tk display is available on this host."""
    try:
        import tkinter  # noqa: F401  (import test)
    except Exception:
        return False
    if sys.platform == "darwin":
        # macOS always ships the Aqua Tk display, even without DISPLAY.
        return True
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def _ensure_env_file() -> None:
    """Copy .env.example → .env on first run so pydantic-settings can load."""
    if ENV_FILE.exists():
        return
    example = BASE_DIR / ".env.example"
    if example.exists():
        ENV_FILE.write_text(example.read_text(encoding="utf-8"), encoding="utf-8")


def run_headless() -> int:
    """Start dashboard + telegram + scheduler in-process (no Tk window)."""
    _ensure_env_file()
    try:
        from main import main as _main  # type: ignore[import-not-found]
    except Exception as exc:  # pragma: no cover — import-time crash
        print(f"[launcher] Failed to import main.py: {exc}", file=sys.stderr)
        return 1
    _main()
    return 0


# ── GUI imports happen lazily so headless mode doesn't require Tk -------------
# We attempt the import at module load time so the rich Tk GUI classes below
# resolve, but fall back to no-op stubs when the interpreter was built without
# `_tkinter`. The headless code-path never touches these symbols.
try:
    import tkinter as tk  # noqa: E402
    from tkinter import messagebox, ttk  # noqa: E402, F401
    _TK_IMPORT_ERROR: Optional[BaseException] = None
except Exception as _exc:  # pragma: no cover — tk-less Python builds
    _TK_IMPORT_ERROR = _exc

    class _TkStub:
        """Minimal stand-in so the GUI class hierarchy still resolves at import."""

        class _Base:
            def __init__(self, *a, **k):
                raise RuntimeError(
                    "Tk GUI is unavailable on this Python build. "
                    "Run `python launcher.py --headless` instead."
                )

        Canvas = _Base
        Frame = _Base
        Toplevel = _Base
        Tk = _Base
        StringVar = _Base
        BooleanVar = _Base

    tk = _TkStub()  # type: ignore[assignment]
    messagebox = None  # type: ignore[assignment]
    ttk = None  # type: ignore[assignment]


# ══════════════════════════════════════════════════════════════════════════════
# DESIGN TOKENS — Obsidian Gold
# ══════════════════════════════════════════════════════════════════════════════
class T:
    BG_VOID      = "#050608"
    BG_DEEP      = "#080b0f"
    BG_SURFACE   = "#0d1218"
    BG_RAISED    = "#121820"
    BG_GLASS     = "#1a2332"

    GOLD_HOT     = "#f5c842"
    GOLD_WARM    = "#d4a853"
    GOLD_DIM     = "#8a6f35"
    GOLD_GHOST   = "#1e1608"

    GREEN        = "#00d97e"
    GREEN_DIM    = "#002d1a"
    RED          = "#ff4060"
    RED_DIM      = "#2d000f"
    AMBER        = "#ffb020"
    BLUE_ICE     = "#4db8ff"

    TEXT_PRIME   = "#f0f4f8"
    TEXT_BODY    = "#8fa3b8"
    TEXT_MUTED   = "#3d4f62"
    TEXT_GHOST   = "#1e2a38"

    BORDER_DIM   = "#111820"
    BORDER_GLOW  = "#2a2010"

    FD = ("Helvetica Neue", 26, "bold")
    FT = ("Helvetica Neue", 12, "bold")
    FB = ("Helvetica Neue", 11)
    FS = ("Helvetica Neue", 10)
    FX = ("Helvetica Neue", 9)
    FM = ("Menlo", 10)
    FMS = ("Menlo", 9)
    FN  = ("Menlo", 18, "bold")
    FNS = ("Menlo", 13, "bold")


# ══════════════════════════════════════════════════════════════════════════════
# CANVAS COMPONENTS
# ══════════════════════════════════════════════════════════════════════════════

class PulsingOrb(tk.Canvas):
    """Animated breathing status orb."""

    def __init__(self, parent, size=36, bg=T.BG_DEEP, **kw):
        super().__init__(parent, width=size, height=size,
                         bg=bg, highlightthickness=0, **kw)
        self.size = size
        self.cx = size // 2
        self.cy = size // 2
        self._state = "stopped"
        self._phase = 0.0
        self._animate()

    def set_state(self, s: str):
        self._state = s

    def _animate(self):
        self._phase = (self._phase + 0.06) % (2 * math.pi)
        p = (math.sin(self._phase) + 1) / 2

        self.delete("all")
        cx, cy = self.cx, self.cy
        r = self.size // 2 - 3

        colors = {
            "stopped": (T.TEXT_GHOST, T.BG_RAISED),
            "running": (T.GREEN,      T.GREEN_DIM),
            "warning": (T.AMBER,      "#1e1400"),
        }
        core, fill = colors.get(self._state, colors["stopped"])

        if self._state == "running":
            for ring, alpha in [(r+8, T.GREEN_DIM), (r+5, "#004d2b"), (r+2, "#006b3a")]:
                pulse_r = ring + int(p * 3)
                self.create_oval(cx-pulse_r, cy-pulse_r, cx+pulse_r, cy+pulse_r,
                                 outline=alpha, width=1, fill="")

        self.create_oval(cx-r, cy-r, cx+r, cy+r,
                         fill=fill, outline=core, width=1)

        if self._state != "stopped":
            inner = max(2, r // 3)
            self.create_oval(cx-inner, cy-inner, cx+inner, cy+inner,
                             fill=core, outline="")

        self.after(35, self._animate)


class ShimmerBar(tk.Canvas):
    """Gold shimmer activity bar."""

    def __init__(self, parent, width=800, height=2, **kw):
        super().__init__(parent, width=width, height=height,
                         bg=T.BG_VOID, highlightthickness=0, **kw)
        self._w = width
        self._active = False
        self._pos = 0.0
        self._draw_idle()

    def start(self):
        self._active = True
        self._run()

    def stop(self):
        self._active = False
        self._draw_idle()

    def _draw_idle(self):
        self.delete("all")
        self.create_line(0, 1, self._w, 1, fill=T.BORDER_DIM, width=2)

    def _run(self):
        if not self._active:
            return
        self._pos = (self._pos + 0.012) % 1.0
        self.delete("all")
        self.create_line(0, 1, self._w, 1, fill=T.BORDER_DIM, width=2)
        cx = self._pos * self._w
        span = self._w * 0.28
        x0, x1 = max(0, cx - span), min(self._w, cx + span)
        self.create_line(x0, 1, x1, 1, fill=T.GOLD_DIM, width=2)
        m = (x0 + x1) / 2
        s = (x1 - x0) * 0.3
        self.create_line(m-s, 1, m+s, 1, fill=T.GOLD_HOT, width=2)
        self.after(18, self._run)


class StatCard(tk.Frame):
    """Metric card with accent top bar and flash animation."""

    def __init__(self, parent, label: str, value: str = "—",
                 accent: str = T.GOLD_HOT, **kw):
        super().__init__(parent, bg=T.BG_SURFACE,
                         highlightbackground=T.BORDER_DIM,
                         highlightthickness=1, **kw)
        self._accent = accent
        tk.Frame(self, bg=accent, height=2).pack(fill="x")
        body = tk.Frame(self, bg=T.BG_SURFACE)
        body.pack(fill="both", expand=True, padx=14, pady=10)
        self._var = tk.StringVar(value=value)
        self._val_lbl = tk.Label(body, textvariable=self._var,
                                 font=T.FNS, bg=T.BG_SURFACE, fg=accent)
        self._val_lbl.pack(anchor="w")
        tk.Label(body, text=label.upper(), font=T.FX,
                 bg=T.BG_SURFACE, fg=T.TEXT_MUTED).pack(anchor="w", pady=(2, 0))

    def set(self, val: str, flash=False):
        self._var.set(val)
        if flash:
            self._val_lbl.config(fg=T.TEXT_PRIME)
            self._val_lbl.after(150, lambda: self._val_lbl.config(fg=self._accent))


class GoldButton(tk.Canvas):
    """Premium canvas button — gold, ghost, danger, success styles."""

    STYLES = {
        "gold":    (T.GOLD_HOT,  T.GOLD_WARM,  "#000000",   T.GOLD_DIM),
        "ghost":   (T.BG_RAISED, T.BG_GLASS,   T.TEXT_BODY, T.BORDER_DIM),
        "danger":  (T.RED,       "#c0203a",     "#ffffff",   T.RED_DIM),
        "success": (T.GREEN,     "#00a860",     "#000000",   T.GREEN_DIM),
        "ice":     (T.BLUE_ICE,  "#2a7abf",     "#000000",   "#0a1a2d"),
    }

    def __init__(self, parent, text: str, command: Callable,
                 style: str = "ghost", width=160, height=36, **kw):
        super().__init__(parent, width=width, height=height,
                         bg=T.BG_DEEP, highlightthickness=0,
                         cursor="hand2", **kw)
        self._text = text
        self._cmd = command
        self._style = style
        self._w = width
        self._h = height
        self._hover = False
        self._disabled = False
        self._draw()
        self.bind("<Enter>",    lambda e: self._set_hover(True))
        self.bind("<Leave>",    lambda e: self._set_hover(False))
        self.bind("<Button-1>", lambda e: not self._disabled and self._cmd())

    def _set_hover(self, val):
        self._hover = val
        self._draw()

    def _draw(self):
        self.delete("all")
        w, h, r = self._w, self._h, 5
        c = self.STYLES.get(self._style, self.STYLES["ghost"])
        f1, f2, tc, bc = c

        if self._disabled:
            f1 = f2 = T.BG_RAISED
            tc = T.TEXT_GHOST
            bc = T.BORDER_DIM

        fill = f2 if (self._hover and not self._disabled) else f1
        pts = [r, 0, w-r, 0, w, 0, w, r, w, h-r, w, h,
               w-r, h, r, h, 0, h, 0, h-r, 0, r, 0, 0]
        self.create_polygon(pts, smooth=True, fill=fill, outline=bc, width=1)

        if self._hover and not self._disabled and self._style != "ghost":
            self.create_line(r+2, 1, w-r-2, 1, fill="#ffffff22", width=1)

        font = T.FT if self._style == "gold" else T.FS
        self.create_text(w//2, h//2, text=self._text, font=font, fill=tc)

    def set_disabled(self, val: bool):
        self._disabled = val
        self._draw()


# ══════════════════════════════════════════════════════════════════════════════
# SETUP WIZARD
# ══════════════════════════════════════════════════════════════════════════════

class SetupWizard(tk.Toplevel):

    def __init__(self, parent_app: "App"):
        super().__init__(parent_app.root)
        self.parent_app = parent_app
        self.result: Optional[dict] = None
        self.title("ETH Signal Bot — Configuration")
        self.configure(bg=T.BG_VOID)
        self.resizable(False, False)
        self.grab_set()
        self.focus_set()
        self._entries: dict[str, tk.StringVar] = {}
        self._checks:  dict[str, tk.BooleanVar] = {}
        self._build()
        w, h = 600, 680
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        self.geometry(f"{w}x{h}+{(sw-w)//2}+{(sh-h)//2}")

    def _build(self):
        # Gold top stripe
        tk.Frame(self, bg=T.GOLD_HOT, height=3).pack(fill="x")

        # Header
        hdr = tk.Frame(self, bg=T.BG_DEEP)
        hdr.pack(fill="x")
        tk.Label(hdr, text="⚡", font=("Helvetica Neue", 28),
                 bg=T.BG_DEEP, fg=T.GOLD_HOT).pack(side="left", padx=(24, 8), pady=18)
        htxt = tk.Frame(hdr, bg=T.BG_DEEP)
        htxt.pack(side="left", pady=18)
        tk.Label(htxt, text="CONFIGURATION", font=("Helvetica Neue", 14, "bold"),
                 bg=T.BG_DEEP, fg=T.TEXT_PRIME).pack(anchor="w")
        tk.Label(htxt, text="ETH Signal Bot  ·  Premium v5",
                 font=T.FX, bg=T.BG_DEEP, fg=T.TEXT_MUTED).pack(anchor="w")

        tk.Frame(self, bg=T.BORDER_DIM, height=1).pack(fill="x")

        # Scrollable form
        wrapper = tk.Frame(self, bg=T.BG_VOID)
        wrapper.pack(fill="both", expand=True)

        cv = tk.Canvas(wrapper, bg=T.BG_VOID, highlightthickness=0)
        sb = ttk.Scrollbar(wrapper, orient="vertical", command=cv.yview)
        cv.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        cv.pack(side="left", fill="both", expand=True)

        form = tk.Frame(cv, bg=T.BG_VOID)
        cv.create_window((0, 0), window=form, anchor="nw", width=576)
        form.bind("<Configure>",
                  lambda e: cv.configure(scrollregion=cv.bbox("all")))

        def section(title):
            f = tk.Frame(form, bg=T.BG_VOID)
            f.pack(fill="x", padx=24, pady=(18, 6))
            tk.Label(f, text=title.upper(), font=("Helvetica Neue", 8, "bold"),
                     bg=T.BG_VOID, fg=T.GOLD_DIM).pack(side="left")
            tk.Frame(f, bg=T.BORDER_DIM, height=1).pack(
                side="left", fill="x", expand=True, padx=(10, 0), pady=2)

        def field(key, label, default="", secret=False, hint=""):
            var = tk.StringVar(value=default)
            self._entries[key] = var
            row = tk.Frame(form, bg=T.BG_VOID)
            row.pack(fill="x", padx=24, pady=3)
            lf = tk.Frame(row, bg=T.BG_VOID, width=160)
            lf.pack(side="left")
            lf.pack_propagate(False)
            tk.Label(lf, text=label, font=T.FS,
                     bg=T.BG_VOID, fg=T.TEXT_BODY, anchor="w").pack(fill="x")
            if hint:
                tk.Label(lf, text=hint, font=T.FX,
                         bg=T.BG_VOID, fg=T.TEXT_MUTED, anchor="w").pack(fill="x")
            inp = tk.Entry(row, textvariable=var, font=T.FMS,
                           bg=T.BG_SURFACE, fg=T.TEXT_PRIME,
                           insertbackground=T.GOLD_HOT, relief="flat",
                           highlightbackground=T.BORDER_DIM,
                           highlightcolor=T.GOLD_DIM, highlightthickness=1,
                           show="•" if secret else "")
            inp.pack(side="left", fill="x", expand=True, ipady=7)
            inp.bind("<FocusIn>",  lambda e, w=inp: w.config(highlightbackground=T.GOLD_DIM))
            inp.bind("<FocusOut>", lambda e, w=inp: w.config(highlightbackground=T.BORDER_DIM))

        def chk(key, label, default=True):
            var = tk.BooleanVar(value=default)
            self._checks[key] = var
            cb = tk.Checkbutton(form, text=label, variable=var, font=T.FS,
                                bg=T.BG_VOID, fg=T.TEXT_BODY,
                                selectcolor=T.BG_SURFACE,
                                activebackground=T.BG_VOID,
                                activeforeground=T.GOLD_HOT, relief="flat")
            cb.pack(anchor="w", padx=24, pady=2)

        section("Telegram")
        field("tg_token",  "Bot Token",           hint="Required · @BotFather")
        field("tg_chat",   "Chat ID",             hint="Required · channel/group")
        field("tg_admins", "Admin IDs",           hint="Optional · comma-separated")

        section("Deribit API  (leave empty for paper mode)")
        field("db_id",     "Client ID",           hint="Optional")
        field("db_secret", "Client Secret",       hint="Optional", secret=True)

        section("Premium Integrations")
        field("webhook",   "Webhook URL",         hint="Discord / Slack / custom")
        field("api_key",   "API Key",             hint="Bearer token for /api/*", secret=True)

        section("Operational")
        field("scan_ivl",  "Scan Interval (sec)", default="120")
        field("port",      "Dashboard Port",      default="8080")
        field("max_sig",   "Max Daily Signals",   default="3")
        chk("paper",   "Paper mode  (no live orders)")
        chk("testnet", "Use Deribit testnet")
        chk("b_grade", "Send B-grade signals", default=False)

        tk.Frame(form, bg=T.BG_VOID, height=16).pack()

        # Action bar
        tk.Frame(self, bg=T.BORDER_DIM, height=1).pack(fill="x")
        actions = tk.Frame(self, bg=T.BG_DEEP)
        actions.pack(fill="x", padx=24, pady=16)
        GoldButton(actions, "Cancel", self.destroy,
                   style="ghost", width=100, height=34).pack(side="left")
        GoldButton(actions, "Save & Launch →", self._save,
                   style="gold", width=160, height=34).pack(side="right")

    def _save(self):
        e, c = self._entries, self._checks
        if not e["tg_token"].get().strip() or not e["tg_chat"].get().strip():
            messagebox.showerror("Required Fields",
                                 "Telegram Bot Token and Chat ID cannot be empty.",
                                 parent=self)
            return

        content = f"""# ETH Signal Bot — auto-generated .env
TELEGRAM_BOT_TOKEN={e['tg_token'].get().strip()}
TELEGRAM_CHAT_ID={e['tg_chat'].get().strip()}
TELEGRAM_ADMIN_IDS={e['tg_admins'].get().strip()}

DERIBIT_CLIENT_ID={e['db_id'].get().strip()}
DERIBIT_CLIENT_SECRET={e['db_secret'].get().strip()}

PAPER_MODE={'true' if c['paper'].get() else 'false'}
SCAN_INTERVAL_SECONDS={e['scan_ivl'].get().strip() or '120'}
LOG_LEVEL=INFO
DATABASE_URL=sqlite+aiosqlite:///./data/signals.db

DERIBIT__USE_TESTNET={'true' if c['testnet'].get() else 'false'}
DERIBIT__REQUEST_TIMEOUT_SECONDS=15
DERIBIT__MAX_RETRIES=3

GATE__SCORE_THRESHOLD_A_PLUS=90.0
GATE__SCORE_THRESHOLD_A=83.0
GATE__SCORE_THRESHOLD_B=75.0
GATE__SEND_B_GRADE={'true' if c['b_grade'].get() else 'false'}
GATE__MAX_DAILY_SIGNALS={e['max_sig'].get().strip() or '3'}

FILTERS__MAX_SPREAD_PCT=0.10
FILTERS__MIN_BID_VALUE=0.30
FILTERS__MIN_DTE=4
FILTERS__MAX_DTE=45
FILTERS__MIN_OPEN_INTEREST=50
FILTERS__MIN_VOLUME_24H=10

PORTFOLIO__MAX_CONCURRENT_TRADES=3
PORTFOLIO__MAX_DAILY_PREMIUM_RISK_USD=500.0
PORTFOLIO__MAX_SAME_DIRECTION_EXPOSURE=2
PORTFOLIO__LOSS_STREAK_THRESHOLD=3
PORTFOLIO__UNIT_SIZE_USD=100.0

ENTRY__REQUIRE_CANDLE_CLOSE=true
ENTRY__ENTRY_VALIDITY_MINUTES=90
ENTRY__DO_NOT_CHASE_ATR_MULTIPLE=1.2
ENTRY__SLIPPAGE_BIAS_SINGLE=0.10
ENTRY__SLIPPAGE_BIAS_SPREAD=0.15

EXITS__TARGET_1_GAIN_PCT=0.35
EXITS__TARGET_2_GAIN_PCT=0.65
EXITS__MAX_LOSS_PCT=0.50
EXITS__TIME_STOP_DTE_FRACTION=0.50
EXITS__INVALIDATION_ATR_MULTIPLE=1.50

SCORING__DIRECTIONAL_EDGE=18.0
SCORING__VOLATILITY_EDGE=16.0
SCORING__SKEW_DISLOCATION=10.0
SCORING__OI_VOLUME_CONFIRMATION=10.0
SCORING__STRIKE_OPTIMIZATION=9.0
SCORING__EXPIRY_QUALITY=7.0
SCORING__LIQUIDITY_QUALITY=9.0
SCORING__PAYOFF_ASYMMETRY=8.0
SCORING__EXPECTED_MOVE_ALIGNMENT=7.0
SCORING__REGIME_FIT=4.0
SCORING__PORTFOLIO_CLEARANCE=2.0

DASHBOARD__PORT={e['port'].get().strip() or '8080'}
DASHBOARD__HOST=0.0.0.0
DASHBOARD__ENABLE_DASHBOARD=true

API_KEY={e['api_key'].get().strip()}
WEBHOOK_URL={e['webhook'].get().strip()}
WEBHOOK_SECRET=
"""
        ENV_FILE.write_text(content, encoding="utf-8")
        self.result = {"port": e["port"].get().strip() or "8080"}
        self.destroy()


# ══════════════════════════════════════════════════════════════════════════════
# MAIN APPLICATION
# ══════════════════════════════════════════════════════════════════════════════

class App:
    """ETH Signal Bot — Premium macOS GUI  ·  Obsidian × Gold"""

    def __init__(self):
        self.root = tk.Tk()
        self.root.title("ETH Signal Bot  ·  v5 Premium")
        self.root.configure(bg=T.BG_VOID)
        self.root.resizable(True, True)
        self.root.minsize(900, 660)

        self._process: Optional[subprocess.Popen] = None
        self._log_queue: queue.Queue = queue.Queue()
        self._running = False
        self._start_time = 0.0
        self._dashboard_port = "8080"
        self._signal_count = 0
        self._scan_count = 0

        self._build_titlebar()
        self._build_body()
        self._apply_geometry()

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.after(80, self._drain_queue)
        self.root.after(1000, self._tick)

        if not ENV_FILE.exists():
            self.root.after(500, self._open_setup)
        else:
            self._read_env()

    # ── Geometry ──────────────────────────────────────────────────────────────

    def _apply_geometry(self):
        w, h = 1020, 740
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        self.root.geometry(f"{w}x{h}+{(sw-w)//2}+{(sh-h)//2}")

    # ══════════════════════════════════════════════════════════════════════════
    # TITLE BAR
    # ══════════════════════════════════════════════════════════════════════════

    def _build_titlebar(self):
        # Gold left accent + header
        bar = tk.Frame(self.root, bg=T.BG_DEEP, height=56)
        bar.pack(fill="x")
        bar.pack_propagate(False)

        # 3-px gold left stripe
        tk.Frame(bar, bg=T.GOLD_HOT, width=3).pack(side="left", fill="y")

        # Logo
        tk.Label(bar, text="⚡", font=("Helvetica Neue", 24),
                 bg=T.BG_DEEP, fg=T.GOLD_HOT).pack(side="left", padx=(16, 6))

        name = tk.Frame(bar, bg=T.BG_DEEP)
        name.pack(side="left")
        tk.Label(name, text="ETH SIGNAL BOT",
                 font=("Helvetica Neue", 13, "bold"),
                 bg=T.BG_DEEP, fg=T.TEXT_PRIME).pack(anchor="w")
        tk.Label(name, text="DERIBIT OPTIONS  ·  PREMIUM EDITION",
                 font=T.FX, bg=T.BG_DEEP, fg=T.GOLD_DIM).pack(anchor="w")

        # Right cluster
        right = tk.Frame(bar, bg=T.BG_DEEP)
        right.pack(side="right", padx=20)

        self._orb = PulsingOrb(right, size=30, bg=T.BG_DEEP)
        self._orb.pack(side="right", padx=(6, 0))

        slbl = tk.Frame(right, bg=T.BG_DEEP)
        slbl.pack(side="right")
        self._status_lbl = tk.Label(slbl, text="OFFLINE",
                                    font=("Helvetica Neue", 10, "bold"),
                                    bg=T.BG_DEEP, fg=T.TEXT_MUTED)
        self._status_lbl.pack(anchor="e")
        self._mode_lbl = tk.Label(slbl, text="PAPER MODE",
                                  font=T.FX, bg=T.BG_DEEP, fg=T.TEXT_GHOST)
        self._mode_lbl.pack(anchor="e")

        # Scan shimmer bar
        self._shimmer = ShimmerBar(self.root, width=1020)
        self._shimmer.pack(fill="x")

        # Divider
        tk.Frame(self.root, bg=T.BORDER_DIM, height=1).pack(fill="x")

    # ══════════════════════════════════════════════════════════════════════════
    # BODY  (sidebar + main)
    # ══════════════════════════════════════════════════════════════════════════

    def _build_body(self):
        body = tk.Frame(self.root, bg=T.BG_VOID)
        body.pack(fill="both", expand=True)

        self._build_sidebar(body)
        self._build_main(body)

    # ── Sidebar ───────────────────────────────────────────────────────────────

    def _build_sidebar(self, parent):
        sb = tk.Frame(parent, bg=T.BG_DEEP, width=230)
        sb.pack(side="left", fill="y")
        sb.pack_propagate(False)

        # Right border
        tk.Frame(sb, bg=T.BORDER_DIM, width=1).pack(side="right", fill="y")

        inner = tk.Frame(sb, bg=T.BG_DEEP)
        inner.pack(fill="both", expand=True, padx=0)

        def section_label(txt):
            tk.Label(inner, text=txt.upper(),
                     font=("Helvetica Neue", 8, "bold"),
                     bg=T.BG_DEEP, fg=T.GOLD_DIM).pack(
                anchor="w", padx=18, pady=(20, 6))

        def rule():
            tk.Frame(inner, bg=T.BORDER_DIM, height=1).pack(
                fill="x", padx=14, pady=14)

        # ── Metric cards ──────────────────────────────────────────────────
        section_label("Live Metrics")

        self._card_uptime  = StatCard(inner, "Uptime",       "—:—:—", T.GOLD_HOT)
        self._card_uptime.pack(fill="x", padx=14, pady=3)

        self._card_signals = StatCard(inner, "Signals Today", "0",     T.BLUE_ICE)
        self._card_signals.pack(fill="x", padx=14, pady=3)

        self._card_scans   = StatCard(inner, "Scans Run",     "0",     T.TEXT_MUTED)
        self._card_scans.pack(fill="x", padx=14, pady=3)

        self._card_pid     = StatCard(inner, "Process ID",    "—",     T.TEXT_MUTED)
        self._card_pid.pack(fill="x", padx=14, pady=3)

        rule()

        # ── Controls ──────────────────────────────────────────────────────
        section_label("Controls")

        self._btn_start = GoldButton(inner, "▶  START BOT",
                                     self._start_bot,
                                     style="gold", width=196, height=40)
        self._btn_start.pack(padx=14, pady=3)

        self._btn_stop = GoldButton(inner, "■  STOP BOT",
                                    self._stop_bot,
                                    style="danger", width=196, height=40)
        self._btn_stop.pack(padx=14, pady=3)
        self._btn_stop.set_disabled(True)

        rule()

        section_label("Navigation")

        for text, cmd, style in [
            ("⬡  Open Dashboard",  self._open_dashboard, "ice"),
            ("⚙  Configuration",   self._open_setup,     "ghost"),
            ("📁  View Logs",       self._open_logs,      "ghost"),
        ]:
            GoldButton(inner, text, cmd, style=style,
                       width=196, height=34).pack(padx=14, pady=2)

        # Footer
        rule()
        tk.Label(inner, text="ETH Signal Bot  v5.0\nHigh Sierra Compatible",
                 font=T.FX, bg=T.BG_DEEP, fg=T.TEXT_GHOST,
                 justify="center").pack(pady=4)

    # ── Main panel ────────────────────────────────────────────────────────────

    def _build_main(self, parent):
        main = tk.Frame(parent, bg=T.BG_VOID)
        main.pack(side="left", fill="both", expand=True)

        # Console header
        con_hdr = tk.Frame(main, bg=T.BG_VOID)
        con_hdr.pack(fill="x", padx=20, pady=(14, 0))

        tk.Label(con_hdr, text="LIVE OUTPUT",
                 font=("Helvetica Neue", 8, "bold"),
                 bg=T.BG_VOID, fg=T.GOLD_DIM).pack(side="left")

        # Legend
        for color, label in [(T.BLUE_ICE, "SIGNAL"), (T.AMBER, "WARN"),
                              (T.RED, "ERROR"), (T.GREEN, "OK")]:
            tk.Label(con_hdr, text="●", font=T.FX,
                     bg=T.BG_VOID, fg=color).pack(side="left", padx=(10, 1))
            tk.Label(con_hdr, text=label, font=T.FX,
                     bg=T.BG_VOID, fg=T.TEXT_MUTED).pack(side="left")

        GoldButton(con_hdr, "Clear", self._clear_console,
                   style="ghost", width=55, height=22).pack(side="right")

        # Console frame
        cframe = tk.Frame(main, bg=T.BG_SURFACE,
                          highlightbackground=T.BORDER_DIM, highlightthickness=1)
        cframe.pack(fill="both", expand=True, padx=20, pady=(6, 0))

        # Gold top bar on console
        tk.Frame(cframe, bg=T.GOLD_HOT, height=2).pack(fill="x")

        self._console = tk.Text(
            cframe,
            font=T.FMS,
            bg=T.BG_SURFACE,
            fg=T.TEXT_BODY,
            insertbackground=T.GOLD_HOT,
            relief="flat", bd=0,
            highlightthickness=0,
            state="disabled",
            wrap="word",
            padx=16, pady=10,
            spacing1=1, spacing3=2,
            selectbackground=T.GOLD_GHOST,
            selectforeground=T.TEXT_PRIME,
        )
        vsb = ttk.Scrollbar(cframe, orient="vertical",
                            command=self._console.yview)
        self._console.configure(yscrollcommand=vsb.set)
        vsb.pack(side="right", fill="y")
        self._console.pack(side="left", fill="both", expand=True)

        # Tags
        self._console.tag_configure("TS",      foreground=T.TEXT_GHOST)
        self._console.tag_configure("INFO",    foreground=T.TEXT_BODY)
        self._console.tag_configure("DEBUG",   foreground=T.TEXT_MUTED)
        self._console.tag_configure("WARNING", foreground=T.AMBER)
        self._console.tag_configure("ERROR",   foreground=T.RED)
        self._console.tag_configure("SIGNAL",  foreground=T.BLUE_ICE,
                                    font=("Menlo", 9, "bold"))
        self._console.tag_configure("SUCCESS", foreground=T.GREEN)
        self._console.tag_configure("SYS",     foreground=T.GOLD_DIM,
                                    font=("Menlo", 9, "italic"))

        # Status bar
        sbar = tk.Frame(main, bg=T.BG_DEEP, height=26)
        sbar.pack(fill="x", side="bottom")
        sbar.pack_propagate(False)
        tk.Frame(sbar, bg=T.BORDER_DIM, height=1).pack(fill="x")

        self._status_bar = tk.StringVar(value="Ready  ·  Open Configuration to begin")
        tk.Label(sbar, textvariable=self._status_bar,
                 font=T.FX, bg=T.BG_DEEP, fg=T.TEXT_MUTED).pack(
            side="left", padx=14, pady=4)

        self._clock = tk.Label(sbar, text="", font=T.FX,
                               bg=T.BG_DEEP, fg=T.TEXT_GHOST)
        self._clock.pack(side="right", padx=14)

    # ══════════════════════════════════════════════════════════════════════════
    # BOT PROCESS MANAGEMENT
    # ══════════════════════════════════════════════════════════════════════════

    def _start_bot(self):
        if self._running:
            return
        if not ENV_FILE.exists():
            self._log_sys("No configuration found — opening setup…")
            self._open_setup()
            return

        self._read_env()
        self._log_sys(f"Initializing  ·  {BASE_DIR}")

        env = os.environ.copy()
        env["PYTHONPATH"] = str(BASE_DIR)
        env["PYTHONUNBUFFERED"] = "1"

        try:
            self._process = subprocess.Popen(
                [sys.executable, str(MAIN_PY)],
                cwd=str(BASE_DIR), env=env,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, bufsize=1,
            )
        except Exception as ex:
            messagebox.showerror("Launch Failed", str(ex), parent=self.root)
            return

        self._running = True
        self._start_time = time.time()
        self._signal_count = 0
        self._scan_count = 0

        self._orb.set_state("running")
        self._status_lbl.config(text="LIVE", fg=T.GREEN)
        self._btn_start.set_disabled(True)
        self._btn_stop.set_disabled(False)
        self._shimmer.start()
        self._card_pid.set(str(self._process.pid))
        self._status_bar.set(
            f"Running  ·  PID {self._process.pid}  ·  Dashboard → localhost:{self._dashboard_port}")

        threading.Thread(target=self._read_stdout, daemon=True).start()
        self._log_sys(f"Process started  PID={self._process.pid}")

    def _stop_bot(self):
        if not self._running or not self._process:
            return
        self._log_sys("Sending SIGTERM…")
        try:
            self._process.send_signal(signal.SIGTERM)
            self._process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self._process.kill()
        except Exception:
            pass
        self._on_stopped()

    def _on_stopped(self):
        self._running = False
        self._process = None
        self._orb.set_state("stopped")
        self._status_lbl.config(text="OFFLINE", fg=T.TEXT_MUTED)
        self._btn_start.set_disabled(False)
        self._btn_stop.set_disabled(True)
        self._shimmer.stop()
        self._card_pid.set("—")
        self._card_uptime.set("—:—:—")
        self._status_bar.set("Bot stopped  ·  Ready to restart")
        self._log_sys("Process terminated.")

    def _read_stdout(self):
        if not self._process:
            return
        for line in self._process.stdout:
            self._log_queue.put(line.rstrip())
        self._log_queue.put("__ENDED__")

    def _drain_queue(self):
        try:
            while True:
                line = self._log_queue.get_nowait()
                if line == "__ENDED__":
                    if self._running:
                        self._on_stopped()
                else:
                    self._append(line)
        except queue.Empty:
            pass
        self.root.after(80, self._drain_queue)

    def _append(self, line: str):
        tag = "INFO"
        up = line.upper()
        if "WARNING" in up or "WARN" in up:
            tag = "WARNING"
        elif "ERROR" in up or "CRITICAL" in up:
            tag = "ERROR"
            self._orb.set_state("warning")
        elif "DEBUG" in up:
            tag = "DEBUG"
        elif any(k in up for k in ("SIGNAL", "GRADE A", "A+", "⚡")):
            tag = "SIGNAL"
            self._signal_count += 1
            self._card_signals.set(str(self._signal_count), flash=True)
        elif any(k in up for k in ("SUCCESS", "STARTED", "READY", "CONNECTED")):
            tag = "SUCCESS"
        if any(k in up for k in ("SCAN", "SCANNING")):
            self._scan_count += 1
            self._card_scans.set(str(self._scan_count))

        ts = time.strftime("%H:%M:%S")
        self._console.config(state="normal")
        self._console.insert("end", f"{ts}  ", "TS")
        self._console.insert("end", line + "\n", tag)
        self._console.see("end")
        self._console.config(state="disabled")

    def _log_sys(self, msg: str):
        ts = time.strftime("%H:%M:%S")
        self._console.config(state="normal")
        self._console.insert("end", f"{ts}  ", "TS")
        self._console.insert("end", f"[SYS]  {msg}\n", "SYS")
        self._console.see("end")
        self._console.config(state="disabled")

    def _clear_console(self):
        self._console.config(state="normal")
        self._console.delete("1.0", "end")
        self._console.config(state="disabled")

    # ── Tick ──────────────────────────────────────────────────────────────────

    def _tick(self):
        self._clock.config(text=time.strftime("%a %d %b  %H:%M:%S"))
        if self._running:
            el = int(time.time() - self._start_time)
            h, r = divmod(el, 3600)
            m, s = divmod(r, 60)
            self._card_uptime.set(f"{h:02d}:{m:02d}:{s:02d}")
        self.root.after(1000, self._tick)

    # ── Helpers ───────────────────────────────────────────────────────────────

    def _open_dashboard(self):
        url = f"http://localhost:{self._dashboard_port}"
        webbrowser.open(url)
        self._log_sys(f"Dashboard → {url}")

    def _open_logs(self):
        subprocess.Popen(["open", str(LOG_DIR)])

    def _open_setup(self):
        if self._running:
            messagebox.showinfo("Bot Running",
                                "Stop the bot before changing settings.",
                                parent=self.root)
            return
        wiz = SetupWizard(self)
        self.root.wait_window(wiz)
        if wiz.result:
            self._dashboard_port = wiz.result.get("port", "8080")
            self._log_sys("Configuration saved — ready to start.")

    def _read_env(self):
        if not ENV_FILE.exists():
            return
        for line in ENV_FILE.read_text().splitlines():
            if line.startswith("DASHBOARD__PORT="):
                self._dashboard_port = line.split("=", 1)[1].strip() or "8080"
            if line.startswith("PAPER_MODE="):
                val = line.split("=", 1)[1].strip().lower()
                mode = "PAPER MODE" if val == "true" else "⚠  LIVE MODE"
                fg = T.TEXT_GHOST if val == "true" else T.AMBER
                self._mode_lbl.config(text=mode, fg=fg)

    def _on_close(self):
        if self._running:
            if not messagebox.askyesno("Quit",
                                       "Bot is running. Stop it and quit?",
                                       parent=self.root):
                return
            self._stop_bot()
        self.root.destroy()

    def run(self):
        self.root.mainloop()


# ── Entry ─────────────────────────────────────────────────────────────────────


def _parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="launcher",
        description="ETH Signal Bot launcher — starts the dashboard, "
                    "Telegram bot, and scan scheduler.",
    )
    mode = p.add_mutually_exclusive_group()
    mode.add_argument(
        "--headless", action="store_true",
        help="Run the bot in-process without launching the Tk GUI.",
    )
    mode.add_argument(
        "--gui", action="store_true",
        help="Force the Premium macOS Tk GUI even on systems without a desktop.",
    )
    return p.parse_args(argv)


def main() -> int:
    args = _parse_args(sys.argv[1:])

    # Honour ETH_BOT_HEADLESS=1 from the environment for cron / systemd / Docker.
    env_headless = os.environ.get("ETH_BOT_HEADLESS", "").strip().lower() in {
        "1", "true", "yes", "on",
    }

    if args.headless or env_headless:
        return run_headless()

    if args.gui:
        App().run()
        return 0

    # Auto-detect: if no usable display is available, fall back to headless so
    # `python launcher.py` always boots the bot in a single command.
    if not _gui_available():
        print(
            "[launcher] No GUI display detected — starting in headless mode.",
            file=sys.stderr,
        )
        return run_headless()

    App().run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
