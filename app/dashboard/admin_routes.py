"""
app/dashboard/admin_routes.py

Feature 15 — Admin Control Panel
=================================

Provides privileged admin endpoints for live operational control
without restarting the bot. All endpoints require API key auth.

Endpoints:
    GET  /admin/                        — Admin HTML control panel UI
    GET  /admin/config                  — Dump live config (read-only snapshot)
    POST /admin/config/override         — Hot-patch config values at runtime
    POST /admin/scan/trigger            — Request an immediate out-of-schedule scan
    GET  /admin/blacklist               — List blacklisted instruments
    POST /admin/blacklist               — Add instrument to blacklist
    DELETE /admin/blacklist/<name>      — Remove instrument from blacklist
    POST /admin/signals/suppress/<grade>— Suppress signals below a grade
    GET  /admin/state/dump              — Full raw dashboard state JSON
    POST /admin/alerts/rules            — Update alert rule thresholds

Security:
    All /admin/* routes are protected by the API key auth decorator.
    If API_KEY is unset, admin routes return 403 (unlike regular routes
    which open-access when API_KEY is blank).

Config overrides:
    Only safe scalar fields are patchable at runtime. Structural changes
    (e.g. re-weighting scoring components) require a restart to re-validate.

Usage:
    from app.dashboard.admin_routes import register_admin_routes
    register_admin_routes(app)
"""
from __future__ import annotations

import os
import threading
import time
from datetime import datetime, timezone
from functools import wraps
from typing import Any, Dict, List, Optional, Set

from flask import Flask, Response, abort, jsonify, request

from app.logger import get_logger

log = get_logger("admin")
UTC = timezone.utc

# ── Shared mutable state (module-level, thread-safe) ──────────────────────
_blacklist:       Set[str]       = set()   # instrument names, e.g. "ETH-28MAR25-3000-C"
_overrides:       Dict[str, Any] = {}      # config key -> overridden value
_scan_requested:  threading.Event = threading.Event()
_suppress_below:  Optional[str]  = None    # e.g. "B" → only A+/A pass
_override_lock    = threading.Lock()
_scan_log:        List[dict]     = []      # manual scan trigger log

_GRADE_RANK = {"A+": 4, "A": 3, "B": 2, "FAIL": 1}

# ── Public interface for other modules ─────────────────────────────────────

def is_blacklisted(instrument_name: str) -> bool:
    return instrument_name in _blacklist


def get_overrides() -> dict:
    with _override_lock:
        return dict(_overrides)


def is_scan_requested() -> bool:
    """Check (non-blocking) if a manual scan has been requested."""
    return _scan_requested.is_set()


def clear_scan_request() -> None:
    """Called by scheduler after honouring the manual trigger."""
    _scan_requested.clear()


def is_suppressed(grade: str) -> bool:
    """Return True if this grade should be suppressed from signalling."""
    if _suppress_below is None:
        return False
    return _GRADE_RANK.get(grade, 0) < _GRADE_RANK.get(_suppress_below, 0)


# ── Auth decorator (strict — always requires key) ─────────────────────────

def _admin_auth(f):
    @wraps(f)
    def wrapped(*args, **kwargs):
        api_key = os.environ.get("API_KEY", "").strip()
        if not api_key:
            return jsonify({
                "error": "Admin panel requires API_KEY to be set.",
                "hint":  "Set API_KEY in your .env file.",
            }), 403
        auth = request.headers.get("Authorization", "")
        if auth != f"Bearer {api_key}":
            return jsonify({"error": "Unauthorized"}), 401
        return f(*args, **kwargs)
    return wrapped


# ── Route registration ─────────────────────────────────────────────────────

def register_admin_routes(app: Flask, dashboard_state_fn=None) -> None:
    """
    Register all /admin/* routes on the Flask app.

    Args:
        app:               Flask application instance.
        dashboard_state_fn: Callable returning current _dashboard_state dict.
                           If None, /admin/state/dump returns {}.
    """

    # ── Admin HTML UI ──────────────────────────────────────────────────────
    @app.route("/admin/")
    @_admin_auth
    def admin_index():
        return Response(_build_admin_html(), mimetype="text/html")

    # ── Live config ────────────────────────────────────────────────────────
    @app.route("/admin/config")
    @_admin_auth
    def admin_config_read():
        try:
            from app.config import get_config
            cfg = get_config()
            cfg_dict = {
                "paper_mode":             cfg.paper_mode,
                "scan_interval_seconds":  cfg.scan_interval_seconds,
                "min_score_threshold":    cfg.min_score_threshold,
                "min_grade":              cfg.min_grade,
                "max_open_trades":        cfg.max_open_trades,
                "max_daily_premium_usd":  cfg.max_daily_premium_usd,
                "dvol_rank_min":          cfg.dvol_rank_min,
                "dvol_rank_max":          cfg.dvol_rank_max,
            }
        except Exception as exc:
            cfg_dict = {"error": str(exc)}

        return jsonify({
            "live_config":  cfg_dict,
            "overrides":    get_overrides(),
            "suppress_below_grade": _suppress_below,
            "blacklist_size": len(_blacklist),
        })

    @app.route("/admin/config/override", methods=["POST"])
    @_admin_auth
    def admin_config_override():
        """
        Hot-patch safe scalar config values.
        Body: {"scan_interval_seconds": 180, "min_score_threshold": 65}
        Safe patchable keys only — structural/weight changes require restart.
        """
        SAFE_KEYS = {
            "scan_interval_seconds", "min_score_threshold", "dvol_rank_min",
            "dvol_rank_max", "max_open_trades", "max_daily_premium_usd",
        }
        data = request.get_json(silent=True) or {}
        accepted = {}
        rejected = {}

        with _override_lock:
            for k, v in data.items():
                if k in SAFE_KEYS:
                    _overrides[k] = v
                    accepted[k] = v
                else:
                    rejected[k] = "not patchable at runtime"

        log.info("Config overrides applied", accepted=accepted, rejected=rejected)
        return jsonify({
            "accepted":         accepted,
            "rejected":         rejected,
            "all_overrides":    get_overrides(),
            "note": "Overrides are in-memory only and reset on restart.",
        })

    # ── Manual scan trigger ────────────────────────────────────────────────
    @app.route("/admin/scan/trigger", methods=["POST"])
    @_admin_auth
    def admin_scan_trigger():
        _scan_requested.set()
        entry = {
            "requested_at": datetime.now(UTC).isoformat(),
            "requested_by": request.headers.get("X-Forwarded-For", request.remote_addr),
        }
        _scan_log.append(entry)
        if len(_scan_log) > 50:
            _scan_log.pop(0)
        log.info("Manual scan requested via admin panel", **entry)
        return jsonify({
            "status":   "queued",
            "message":  "Manual scan requested. Scheduler will honour it at next check.",
            "entry":    entry,
        })

    @app.route("/admin/scan/log")
    @_admin_auth
    def admin_scan_log():
        return jsonify(_scan_log[-20:])

    # ── Blacklist management ───────────────────────────────────────────────
    @app.route("/admin/blacklist", methods=["GET"])
    @_admin_auth
    def admin_blacklist_get():
        return jsonify({
            "blacklist":  sorted(_blacklist),
            "count":      len(_blacklist),
        })

    @app.route("/admin/blacklist", methods=["POST"])
    @_admin_auth
    def admin_blacklist_add():
        data = request.get_json(silent=True) or {}
        name = (data.get("instrument") or "").strip().upper()
        if not name:
            return jsonify({"error": "instrument field required"}), 400
        _blacklist.add(name)
        log.info("Instrument blacklisted", instrument=name)
        return jsonify({"blacklisted": name, "total": len(_blacklist)})

    @app.route("/admin/blacklist/<path:instrument>", methods=["DELETE"])
    @_admin_auth
    def admin_blacklist_remove(instrument: str):
        name = instrument.strip().upper()
        removed = name in _blacklist
        _blacklist.discard(name)
        return jsonify({"removed": removed, "instrument": name, "total": len(_blacklist)})

    # ── Grade suppression ──────────────────────────────────────────────────
    @app.route("/admin/signals/suppress/<grade>", methods=["POST"])
    @_admin_auth
    def admin_suppress_grade(grade: str):
        global _suppress_below
        grade = grade.upper().replace("PLUS", "+")
        valid = list(_GRADE_RANK.keys()) + ["NONE"]
        if grade not in valid:
            return jsonify({"error": f"Invalid grade. Use one of: {valid}"}), 400
        _suppress_below = None if grade == "NONE" else grade
        log.info("Grade suppression updated", suppress_below=_suppress_below)
        return jsonify({
            "suppress_below": _suppress_below,
            "effect": (
                f"Signals graded below {_suppress_below} will be suppressed."
                if _suppress_below else "No suppression active."
            ),
        })

    # ── Raw state dump ─────────────────────────────────────────────────────
    @app.route("/admin/state/dump")
    @_admin_auth
    def admin_state_dump():
        import json
        state = dashboard_state_fn() if dashboard_state_fn else {}
        return Response(
            json.dumps(state, indent=2, default=str),
            mimetype="application/json",
        )

    # ── Alert rules (delegates to alert_manager) ───────────────────────────
    @app.route("/admin/alerts/rules", methods=["GET"])
    @_admin_auth
    def admin_alert_rules_get():
        try:
            from app.alerts.alert_manager import alert_manager
            return jsonify(alert_manager.rules.to_dict())
        except ImportError:
            return jsonify({"error": "alert_manager not available"}), 503

    @app.route("/admin/alerts/rules", methods=["POST"])
    @_admin_auth
    def admin_alert_rules_update():
        try:
            from app.alerts.alert_manager import alert_manager
            data = request.get_json(silent=True) or {}
            alert_manager.rules.update(data)
            return jsonify({
                "updated":    data,
                "current":    alert_manager.rules.to_dict(),
            })
        except ImportError:
            return jsonify({"error": "alert_manager not available"}), 503

    log.info("Admin control panel routes registered at /admin/")


# ── Admin HTML UI template ─────────────────────────────────────────────────

def _build_admin_html() -> str:
    bl_list   = sorted(_blacklist)
    bl_rows   = "".join(
        f'<tr><td><code>{inst}</code></td>'
        f'<td><button class="btn-danger" onclick="removeBlacklist(\'{inst}\')">'
        f'✕ Remove</button></td></tr>'
        for inst in bl_list
    ) or '<tr><td colspan="2" style="color:#888">No instruments blacklisted</td></tr>'

    overrides_json = str(get_overrides()).replace("'", '"') if get_overrides() else "{}"
    suppress_val   = _suppress_below or "NONE"

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <title>ETH Bot — Admin Panel</title>
  <style>
    *{{box-sizing:border-box;margin:0;padding:0}}
    body{{background:#060810;color:#e2e8f0;font-family:'Segoe UI',sans-serif;padding:2rem}}
    h1{{color:#f59e0b;margin-bottom:1.5rem;font-size:1.6rem}}
    h2{{color:#94a3b8;font-size:1rem;margin:1.5rem 0 .75rem;text-transform:uppercase;letter-spacing:.05em}}
    .grid{{display:grid;grid-template-columns:1fr 1fr;gap:1.5rem}}
    .card{{background:#0d1117;border:1px solid #1e293b;border-radius:12px;padding:1.5rem}}
    .card h2{{margin-top:0}}
    input,select{{background:#161b27;border:1px solid #334155;color:#e2e8f0;padding:.5rem .75rem;border-radius:8px;width:100%;margin-bottom:.75rem;font-size:.9rem}}
    .btn{{background:#2563eb;color:#fff;border:none;padding:.5rem 1.2rem;border-radius:8px;cursor:pointer;font-size:.9rem;margin-right:.5rem}}
    .btn:hover{{background:#1d4ed8}}
    .btn-danger{{background:#dc2626;color:#fff;border:none;padding:.3rem .8rem;border-radius:6px;cursor:pointer;font-size:.8rem}}
    .btn-danger:hover{{background:#b91c1c}}
    .btn-warn{{background:#d97706}}
    .btn-warn:hover{{background:#b45309}}
    table{{width:100%;border-collapse:collapse;font-size:.85rem}}
    th{{text-align:left;padding:.5rem;color:#64748b;border-bottom:1px solid #1e293b}}
    td{{padding:.5rem;border-bottom:1px solid #1e293b}}
    #toast{{position:fixed;bottom:2rem;right:2rem;background:#0f172a;border:1px solid #334155;
            padding:.75rem 1.25rem;border-radius:10px;display:none;color:#94a3b8;font-size:.9rem}}
    pre{{background:#161b27;padding:1rem;border-radius:8px;font-size:.8rem;overflow-x:auto;color:#7dd3fc}}
    code{{color:#f59e0b;font-size:.85rem}}
    @media(max-width:768px){{.grid{{grid-template-columns:1fr}}}}
  </style>
</head>
<body>
  <h1>⚙️ ETH Signal Bot — Admin Control Panel</h1>
  <div style="color:#64748b;font-size:.85rem;margin-bottom:1.5rem">
    Active overrides: <code>{overrides_json}</code> &nbsp;|&nbsp;
    Suppress below grade: <code>{suppress_val}</code>
  </div>

  <div class="grid">

    <!-- Manual Scan -->
    <div class="card">
      <h2>🔄 Manual Scan</h2>
      <p style="color:#94a3b8;font-size:.88rem;margin-bottom:1rem">
        Request an immediate out-of-schedule scan. The scheduler will pick it up within seconds.
      </p>
      <button class="btn btn-warn" onclick="triggerScan()">⚡ Trigger Scan Now</button>
    </div>

    <!-- Grade Suppression -->
    <div class="card">
      <h2>🚦 Signal Grade Suppression</h2>
      <p style="color:#94a3b8;font-size:.88rem;margin-bottom:1rem">
        Suppress all signals below selected grade (e.g. "A" → only A+ pass).
      </p>
      <select id="suppressGrade">
        <option value="NONE">NONE — no suppression</option>
        <option value="B">B — suppress FAIL only</option>
        <option value="A">A — suppress B and FAIL</option>
        <option value="A+">A+ — suppress everything below A+</option>
      </select>
      <button class="btn" onclick="setSuppression()">Apply</button>
    </div>

    <!-- Config Override -->
    <div class="card">
      <h2>⚙️ Config Override</h2>
      <p style="color:#94a3b8;font-size:.88rem;margin-bottom:1rem">
        Hot-patch safe config values. Resets on restart.
      </p>
      <input type="text" id="overrideKey" placeholder="Key (e.g. min_score_threshold)">
      <input type="text" id="overrideVal" placeholder="Value (e.g. 70)">
      <button class="btn" onclick="applyOverride()">Apply Override</button>
    </div>

    <!-- Blacklist -->
    <div class="card">
      <h2>🚫 Instrument Blacklist</h2>
      <input type="text" id="blInstrument" placeholder="e.g. ETH-25APR25-3000-C">
      <button class="btn btn-danger" onclick="addBlacklist()">Add to Blacklist</button>
      <table style="margin-top:1rem">
        <thead><tr><th>Instrument</th><th>Action</th></tr></thead>
        <tbody id="blTable">{bl_rows}</tbody>
      </table>
    </div>

  </div>

  <div id="toast"></div>

  <script>
    const apiKey = prompt("Enter API key:");
    const headers = {{"Content-Type":"application/json","Authorization":"Bearer "+apiKey}};

    function toast(msg, err=false){{
      const t = document.getElementById("toast");
      t.textContent = msg;
      t.style.borderColor = err ? "#dc2626" : "#22c55e";
      t.style.display = "block";
      setTimeout(()=>t.style.display="none", 3500);
    }}

    async function triggerScan(){{
      const r = await fetch("/admin/scan/trigger", {{method:"POST", headers}});
      const d = await r.json();
      toast(r.ok ? "✅ Scan queued — scheduler will run shortly." : "❌ "+d.error, !r.ok);
    }}

    async function setSuppression(){{
      const grade = document.getElementById("suppressGrade").value;
      const r = await fetch("/admin/signals/suppress/"+grade, {{method:"POST", headers}});
      const d = await r.json();
      toast(r.ok ? "✅ "+d.effect : "❌ "+d.error, !r.ok);
    }}

    async function applyOverride(){{
      const k = document.getElementById("overrideKey").value.trim();
      const v = document.getElementById("overrideVal").value.trim();
      if(!k||!v)return toast("Fill both fields", true);
      const body = {{}};
      body[k] = isNaN(v) ? v : Number(v);
      const r = await fetch("/admin/config/override", {{method:"POST", headers, body:JSON.stringify(body)}});
      const d = await r.json();
      toast(r.ok ? "✅ Override applied: "+JSON.stringify(d.accepted) : "❌ "+d.error, !r.ok);
    }}

    async function addBlacklist(){{
      const name = document.getElementById("blInstrument").value.trim();
      if(!name)return toast("Enter instrument name", true);
      const r = await fetch("/admin/blacklist", {{method:"POST", headers, body:JSON.stringify({{instrument:name}})}});
      const d = await r.json();
      if(r.ok){{
        toast("✅ Blacklisted: "+d.blacklisted);
        const row = `<tr><td><code>${{d.blacklisted}}</code></td><td><button class="btn-danger" onclick="removeBlacklist('${{d.blacklisted}}')">✕ Remove</button></td></tr>`;
        document.getElementById("blTable").insertAdjacentHTML("beforeend", row);
      }} else toast("❌ "+d.error, true);
    }}

    async function removeBlacklist(name){{
      const r = await fetch("/admin/blacklist/"+encodeURIComponent(name), {{method:"DELETE", headers}});
      const d = await r.json();
      if(r.ok && d.removed){{
        toast("✅ Removed: "+name);
        document.querySelectorAll("#blTable tr").forEach(tr=>{{
          if(tr.querySelector("code")?.textContent===name) tr.remove();
        }});
      }} else toast("❌ Not found", true);
    }}
  </script>
</body>
</html>"""
