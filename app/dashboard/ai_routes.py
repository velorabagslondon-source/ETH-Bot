"""
app/dashboard/ai_routes.py

Flask routes for AI provider authentication and status.

Endpoints:
  GET  /ai                         — AI settings & status HTML page
  GET  /api/ai/status              — JSON status of all AI providers
  POST /api/ai/gemini/configure    — Set Google OAuth client_id + secret
  POST /api/ai/gemini/connect      — Start Google device flow
  GET  /api/ai/gemini/poll         — Poll for device flow completion
  POST /api/ai/gemini/disconnect   — Revoke Google credentials
  POST /api/ai/openai/connect      — Start OpenAI browser flow
  GET  /api/ai/openai/poll         — Poll for OpenAI browser callback
  POST /api/ai/openai/token        — Set OpenAI token directly (paste mode)
  POST /api/ai/openai/disconnect   — Clear OpenAI credentials
  GET  /api/ai/test                — Test active provider with a quick prompt
"""
from __future__ import annotations

import asyncio
import threading
import time
from typing import Any, Dict

from flask import Blueprint, Flask, Response, jsonify, render_template_string, request

from app.ai import get_ai_manager
from app.logger import get_logger

log = get_logger("dashboard.ai_routes")

ai_bp = Blueprint("ai", __name__)


# ── Helper: run async from sync Flask route ────────────────────────────────

def _run_async(coro) -> Any:
    """Run an async coroutine from a sync Flask route."""
    try:
        loop = asyncio.get_event_loop()
        if loop.is_running():
            # We're inside the asyncio event loop — schedule as a future
            future = asyncio.run_coroutine_threadsafe(coro, loop)
            return future.result(timeout=30)
        else:
            return loop.run_until_complete(coro)
    except Exception:
        return asyncio.run(coro)


# ── AI Settings Page ───────────────────────────────────────────────────────

AI_PAGE_HTML = r"""
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>AI Hub — ETH Signal Bot</title>
  <style>
    :root {
      --bg:#0f1117;--surface:#1a1d2e;--surface2:#222538;--border:#2a2d3e;
      --text:#e2e8f0;--muted:#8892a4;--accent:#6366f1;--accent2:#818cf8;
      --green:#22c55e;--red:#ef4444;--yellow:#f59e0b;--cyan:#06b6d4;
      --gemini:#4285f4;--openai:#10a37f;
    }
    *{box-sizing:border-box;margin:0;padding:0}
    body{background:var(--bg);color:var(--text);font-family:'Inter',system-ui,sans-serif;min-height:100vh}
    .topbar{background:var(--surface);border-bottom:1px solid var(--border);padding:14px 28px;display:flex;align-items:center;gap:16px}
    .topbar h1{font-size:19px;font-weight:700}
    .topbar a{color:var(--muted);text-decoration:none;font-size:13px}
    .topbar a:hover{color:var(--text)}
    .pill{padding:4px 12px;border-radius:20px;font-size:12px;font-weight:600;margin-left:auto}
    .pill-green{background:rgba(34,197,94,.15);color:var(--green);border:1px solid rgba(34,197,94,.3)}
    .pill-muted{background:rgba(136,146,164,.08);color:var(--muted);border:1px solid var(--border)}
    .pill-yellow{background:rgba(245,158,11,.15);color:var(--yellow);border:1px solid rgba(245,158,11,.3)}

    /* Layout */
    .layout{display:grid;grid-template-columns:320px 1fr;gap:0;height:calc(100vh - 57px)}
    .sidebar{background:var(--surface);border-right:1px solid var(--border);overflow-y:auto;display:flex;flex-direction:column}
    .main{overflow-y:auto;padding:24px}

    /* Sidebar nav */
    .nav-section{padding:16px 16px 8px;font-size:11px;font-weight:700;color:var(--muted);text-transform:uppercase;letter-spacing:.8px}
    .nav-item{display:flex;align-items:center;gap:10px;padding:10px 16px;cursor:pointer;border-radius:0;font-size:14px;transition:background .15s;border-left:3px solid transparent}
    .nav-item:hover{background:rgba(255,255,255,.04)}
    .nav-item.active{background:rgba(99,102,241,.1);border-left-color:var(--accent);color:var(--accent2)}
    .nav-item .ico{width:18px;text-align:center}

    /* Provider status mini cards in sidebar */
    .prov-card{margin:8px 12px;background:var(--surface2);border:1px solid var(--border);border-radius:8px;padding:12px}
    .prov-row{display:flex;align-items:center;justify-content:space-between;margin-bottom:6px}
    .prov-name{font-size:13px;font-weight:600}
    .dot{width:8px;height:8px;border-radius:50%;flex-shrink:0}
    .dot-green{background:var(--green)}
    .dot-red{background:var(--red)}
    .dot-yellow{background:var(--yellow)}
    .dot-muted{background:var(--muted)}

    /* Cards */
    .card{background:var(--surface);border:1px solid var(--border);border-radius:12px;padding:24px;margin-bottom:20px}
    .card-title{font-size:16px;font-weight:700;margin-bottom:16px;display:flex;align-items:center;gap:8px}
    .label{font-size:12px;font-weight:500;color:var(--muted);margin-bottom:5px;display:block}
    input[type=text],input[type=password],textarea{width:100%;background:var(--bg);border:1px solid var(--border);border-radius:7px;color:var(--text);padding:9px 13px;font-size:13px;outline:none;transition:border .2s;font-family:inherit}
    input:focus,textarea:focus{border-color:var(--accent)}
    textarea{resize:vertical;min-height:60px}
    .row2{display:grid;grid-template-columns:1fr 1fr;gap:14px;margin-bottom:14px}
    .mb12{margin-bottom:12px}
    .btn{padding:9px 18px;border-radius:7px;font-size:13px;font-weight:600;border:none;cursor:pointer;transition:all .15s;display:inline-flex;align-items:center;gap:7px}
    .btn-primary{background:var(--accent);color:#fff}
    .btn-primary:hover{background:#4f52c8}
    .btn-gemini{background:var(--gemini);color:#fff}
    .btn-gemini:hover{background:#3b6fd4}
    .btn-openai{background:var(--openai);color:#fff}
    .btn-openai:hover{background:#0d8a6b}
    .btn-danger{background:transparent;border:1px solid var(--red);color:var(--red)}
    .btn-danger:hover{background:rgba(239,68,68,.1)}
    .btn-muted{background:transparent;border:1px solid var(--border);color:var(--muted)}
    .btn-muted:hover{background:var(--surface2);color:var(--text)}
    .btn:disabled{opacity:.4;cursor:not-allowed}
    .btn-row{display:flex;gap:9px;flex-wrap:wrap;margin-top:14px}
    .divider{border:none;border-top:1px solid var(--border);margin:18px 0}
    .info-box{background:rgba(99,102,241,.07);border:1px solid rgba(99,102,241,.18);border-radius:8px;padding:12px 14px;font-size:12px;color:var(--muted);line-height:1.6;margin-bottom:14px}
    .info-box a{color:var(--accent)}
    .steps{list-style:none;counter-reset:s}
    .steps li{counter-increment:s;display:flex;gap:10px;margin-bottom:8px;font-size:12px;color:var(--muted)}
    .steps li::before{content:counter(s);min-width:20px;height:20px;background:var(--accent);color:#fff;border-radius:50%;display:flex;align-items:center;justify-content:center;font-size:10px;font-weight:700;flex-shrink:0}
    .steps li a{color:var(--accent)}

    /* Device code */
    .device-box{background:var(--bg);border:2px dashed var(--border);border-radius:10px;padding:20px;text-align:center;display:none;margin:12px 0}
    .device-box.show{display:block}
    .code{font-size:28px;font-weight:800;letter-spacing:5px;color:var(--accent);margin:8px 0}
    .url-link{color:var(--gemini);text-decoration:none;font-size:14px}
    .url-link:hover{text-decoration:underline}

    /* Chat */
    .chat-wrap{display:flex;flex-direction:column;height:calc(100vh - 200px);min-height:400px}
    .chat-messages{flex:1;overflow-y:auto;padding:16px;display:flex;flex-direction:column;gap:12px;border:1px solid var(--border);border-radius:10px 10px 0 0;background:var(--bg)}
    .msg{display:flex;flex-direction:column;max-width:85%}
    .msg.user{align-self:flex-end;align-items:flex-end}
    .msg.assistant{align-self:flex-start;align-items:flex-start}
    .msg-bubble{padding:10px 14px;border-radius:10px;font-size:13px;line-height:1.6;white-space:pre-wrap;word-break:break-word}
    .msg.user .msg-bubble{background:rgba(99,102,241,.25);border:1px solid rgba(99,102,241,.3);color:var(--text)}
    .msg.assistant .msg-bubble{background:var(--surface2);border:1px solid var(--border);color:var(--text)}
    .msg-meta{font-size:11px;color:var(--muted);margin-top:3px;padding:0 4px}
    .chat-input-row{display:flex;gap:8px;border:1px solid var(--border);border-top:none;border-radius:0 0 10px 10px;padding:10px;background:var(--surface)}
    .chat-input-row textarea{border-radius:6px;min-height:38px;max-height:120px;flex:1}
    .chat-input-row .btn{align-self:flex-end;white-space:nowrap}
    .typing{opacity:.5;font-style:italic}

    /* Sentiment */
    .sent-score{font-size:48px;font-weight:800;line-height:1}
    .sent-label{font-size:16px;font-weight:600;margin-top:4px}
    .sent-grid{display:grid;grid-template-columns:1fr 1fr;gap:14px;margin-top:16px}
    .sent-cell{background:var(--surface2);border:1px solid var(--border);border-radius:8px;padding:14px}
    .sent-cell-label{font-size:11px;color:var(--muted);margin-bottom:4px}
    .sent-cell-value{font-size:15px;font-weight:600}
    .gauge-bar{height:8px;border-radius:4px;background:var(--border);margin-top:8px;overflow:hidden}
    .gauge-fill{height:100%;border-radius:4px;transition:width .5s}
    .headlines-list{list-style:none;padding:0}
    .headlines-list li{padding:6px 0;border-bottom:1px solid var(--border);font-size:12px;color:var(--muted)}
    .headlines-list li:last-child{border-bottom:none}

    /* Briefing */
    .briefing-text{background:var(--bg);border:1px solid var(--border);border-radius:8px;padding:16px;font-size:13px;line-height:1.8;white-space:pre-wrap;min-height:200px;color:var(--text)}

    /* Memory stats */
    .stat-grid{display:grid;grid-template-columns:repeat(3,1fr);gap:12px}
    .stat-box{background:var(--surface2);border:1px solid var(--border);border-radius:8px;padding:14px;text-align:center}
    .stat-val{font-size:24px;font-weight:800;color:var(--accent2)}
    .stat-label{font-size:11px;color:var(--muted);margin-top:2px}
    .sig-table{width:100%;border-collapse:collapse;font-size:12px;margin-top:12px}
    .sig-table th{text-align:left;color:var(--muted);font-weight:500;padding:6px 8px;border-bottom:1px solid var(--border)}
    .sig-table td{padding:6px 8px;border-bottom:1px solid rgba(42,45,62,.5)}

    /* Hidden panels */
    .panel{display:none}
    .panel.active{display:block}

    .spinner{display:inline-block;width:13px;height:13px;border:2px solid rgba(255,255,255,.3);border-top-color:#fff;border-radius:50%;animation:spin .6s linear infinite}
    @keyframes spin{to{transform:rotate(360deg)}}
  </style>
</head>
<body>
  <div class="topbar">
    <a href="/">← Dashboard</a>
    <h1>🤖 AI Hub</h1>
    <span class="pill pill-muted" id="active-pill">Loading…</span>
  </div>

  <div class="layout">
    <!-- ── Sidebar ── -->
    <div class="sidebar">
      <!-- Provider status -->
      <div class="prov-card" id="prov-gemini">
        <div class="prov-row">
          <div class="prov-name">🔷 Gemini</div>
          <div class="dot dot-muted" id="dot-gemini"></div>
        </div>
        <div style="font-size:11px;color:var(--muted)" id="gemini-status-text">Not connected</div>
      </div>
      <div class="prov-card" id="prov-openai">
        <div class="prov-row">
          <div class="prov-name">🟢 OpenAI</div>
          <div class="dot dot-muted" id="dot-openai"></div>
        </div>
        <div style="font-size:11px;color:var(--muted)" id="openai-status-text">Not connected</div>
      </div>

      <!-- Nav -->
      <div class="nav-section">Features</div>
      <div class="nav-item active" onclick="showPanel('chat')" id="nav-chat"><span class="ico">💬</span> AI Chat</div>
      <div class="nav-item" onclick="showPanel('sentiment')" id="nav-sentiment"><span class="ico">📊</span> Sentiment</div>
      <div class="nav-item" onclick="showPanel('briefing')" id="nav-briefing"><span class="ico">📋</span> Daily Briefing</div>
      <div class="nav-item" onclick="showPanel('memory')" id="nav-memory"><span class="ico">🧠</span> AI Memory</div>

      <div class="nav-section">Settings</div>
      <div class="nav-item" onclick="showPanel('gemini-auth')" id="nav-gemini-auth"><span class="ico">🔷</span> Connect Gemini</div>
      <div class="nav-item" onclick="showPanel('openai-auth')" id="nav-openai-auth"><span class="ico">🟢</span> Connect OpenAI</div>

      <div style="flex:1"></div>
      <div style="padding:12px 16px;font-size:11px;color:var(--muted)">
        Telegram: /ask /aibrief /sentiment /aistatus
      </div>
    </div>

    <!-- ── Main ── -->
    <div class="main">

      <!-- AI CHAT PANEL -->
      <div class="panel active" id="panel-chat">
        <div class="card" style="padding:0;overflow:hidden">
          <div style="padding:16px 20px;border-bottom:1px solid var(--border);display:flex;align-items:center;justify-content:space-between">
            <div class="card-title" style="margin:0">💬 Chat with AI</div>
            <button class="btn btn-muted" style="font-size:12px;padding:6px 12px" onclick="clearChat()">Clear History</button>
          </div>
          <div style="padding:16px">
            <div class="chat-wrap">
              <div class="chat-messages" id="chat-messages">
                <div class="msg assistant">
                  <div class="msg-bubble">👋 Hello! I'm your ETH options AI assistant with access to live market data, recent signals, and your portfolio. Ask me anything — I can also look up current prices, sentiment, and performance stats in real time.</div>
                  <div class="msg-meta">AI Assistant · ready</div>
                </div>
              </div>
              <div class="chat-input-row">
                <textarea id="chat-input" placeholder="Ask about signals, regime, strategy, sentiment…" onkeydown="chatKeydown(event)"></textarea>
                <button class="btn btn-primary" id="chat-send-btn" onclick="sendChat()">Send</button>
              </div>
            </div>
            <div style="margin-top:10px;display:flex;gap:8px;flex-wrap:wrap">
              <span style="font-size:11px;color:var(--muted);align-self:center">Quick prompts:</span>
              <button class="btn btn-muted" style="font-size:11px;padding:5px 10px" onclick="quickPrompt('What is the current ETH market regime and what does it mean for options?')">📈 Market regime</button>
              <button class="btn btn-muted" style="font-size:11px;padding:5px 10px" onclick="quickPrompt('Show me recent signal performance and win rate')">🎯 Signal stats</button>
              <button class="btn btn-muted" style="font-size:11px;padding:5px 10px" onclick="quickPrompt('Should I be buying or selling premium right now based on the current vol regime?')">💡 Buy or sell premium?</button>
              <button class="btn btn-muted" style="font-size:11px;padding:5px 10px" onclick="quickPrompt('What are the top risks for ETH options traders today?')">⚠️ Today\'s risks</button>
            </div>
          </div>
        </div>
      </div>

      <!-- SENTIMENT PANEL -->
      <div class="panel" id="panel-sentiment">
        <div class="card">
          <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:20px">
            <div class="card-title" style="margin:0">📊 ETH Market Sentiment</div>
            <button class="btn btn-muted" style="font-size:12px;padding:6px 12px" onclick="loadSentiment(true)">🔄 Refresh</button>
          </div>
          <div id="sentiment-content">
            <div style="text-align:center;padding:40px;color:var(--muted)">Loading sentiment data… <span class="spinner"></span></div>
          </div>
        </div>
      </div>

      <!-- BRIEFING PANEL -->
      <div class="panel" id="panel-briefing">
        <div class="card">
          <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:20px">
            <div class="card-title" style="margin:0">📋 Daily AI Briefing</div>
            <button class="btn btn-primary" style="font-size:12px;padding:6px 12px" onclick="loadBriefing()" id="briefing-gen-btn">Generate</button>
          </div>
          <div id="briefing-provider" style="font-size:12px;color:var(--muted);margin-bottom:12px"></div>
          <div class="briefing-text" id="briefing-text">Click Generate to create today's AI market briefing. It covers ETH price action, volatility environment, strategy focus, key risks, and signal outlook.</div>
        </div>
      </div>

      <!-- MEMORY PANEL -->
      <div class="panel" id="panel-memory">
        <div class="card">
          <div class="card-title">🧠 AI Memory & Tracking</div>
          <div class="stat-grid" id="memory-stats">
            <div class="stat-box"><div class="stat-val">—</div><div class="stat-label">Total Signals</div></div>
            <div class="stat-box"><div class="stat-val">—</div><div class="stat-label">Win Rate</div></div>
            <div class="stat-box"><div class="stat-val">—</div><div class="stat-label">Avg AI Confidence</div></div>
          </div>
          <div style="margin-top:20px">
            <div style="font-size:13px;font-weight:600;margin-bottom:8px">Recent Signals in Memory</div>
            <table class="sig-table" id="memory-signals-table">
              <thead><tr>
                <th>Signal ID</th><th>Instrument</th><th>Grade</th><th>Score</th><th>AI Conf</th><th>Outcome</th>
              </tr></thead>
              <tbody id="memory-signals-body">
                <tr><td colspan="6" style="color:var(--muted);text-align:center;padding:20px">Loading…</td></tr>
              </tbody>
            </table>
          </div>
        </div>
      </div>

      <!-- GEMINI AUTH PANEL -->
      <div class="panel" id="panel-gemini-auth">
        <div class="card">
          <div class="card-title">🔷 Connect Gemini (Google OAuth)</div>
          <div class="info-box">
            Sign in with your Google account — no API key required. One-time setup:
            <ol class="steps" style="margin-top:8px">
              <li>Go to <a href="https://console.cloud.google.com" target="_blank">console.cloud.google.com</a> → Create project</li>
              <li>Enable <strong>Generative Language API</strong> (APIs & Services → Library)</li>
              <li>Credentials → Create OAuth 2.0 Client → Type: <em>TVs and Limited Input devices</em></li>
              <li>Paste Client ID &amp; Secret below → click <strong>Connect with Google</strong></li>
            </ol>
          </div>
          <div class="row2">
            <div><label class="label">Google OAuth Client ID</label><input type="text" id="google-client-id" placeholder="123456789.apps.googleusercontent.com"></div>
            <div><label class="label">Client Secret</label><input type="password" id="google-client-secret" placeholder="GOCSPX-…"></div>
          </div>
          <div class="device-box" id="device-code-box">
            <p style="color:var(--muted);font-size:13px">Visit this URL and enter the code:</p>
            <a class="url-link" id="device-url" href="#" target="_blank">Loading…</a>
            <div class="code" id="device-code">— — —</div>
            <p style="color:var(--muted);font-size:12px;margin-top:6px">Waiting for sign-in… <span class="spinner"></span></p>
          </div>
          <div class="btn-row">
            <button class="btn btn-gemini" id="btn-gemini-connect" onclick="geminiConnect()">Connect with Google</button>
            <button class="btn btn-danger" id="btn-gemini-disconnect" onclick="geminiDisconnect()" style="display:none">Disconnect</button>
            <button class="btn btn-muted" onclick="testProvider('gemini')">Test Connection</button>
          </div>
          <div id="gemini-test-result" style="margin-top:12px;font-size:12px;color:var(--muted);white-space:pre-wrap"></div>
        </div>
      </div>

      <!-- OPENAI AUTH PANEL -->
      <div class="panel" id="panel-openai-auth">
        <div class="card">
          <div class="card-title">🟢 Connect OpenAI / ChatGPT</div>
          <div class="info-box">
            Two options: (1) Browser login — opens ChatGPT sign-in and captures your session automatically. (2) Paste an API key from <a href="https://platform.openai.com/api-keys" target="_blank">platform.openai.com</a>.
          </div>

          <div style="font-size:13px;font-weight:600;margin-bottom:10px">Option A — Browser Login</div>
          <div class="btn-row" style="margin-top:0">
            <button class="btn btn-openai" id="btn-openai-browser" onclick="openaiConnect()">Open Browser Login</button>
            <span id="openai-browser-status" style="font-size:12px;color:var(--muted);line-height:34px"></span>
          </div>

          <div class="divider"></div>
          <div style="font-size:13px;font-weight:600;margin-bottom:10px">Option B — Paste Token / API Key</div>
          <div class="mb12"><label class="label">API Key or Session Token</label><input type="password" id="openai-token" placeholder="sk-…"></div>
          <div class="mb12"><label class="label">Organization ID (optional)</label><input type="text" id="openai-org" placeholder="org-…"></div>
          <div class="btn-row">
            <button class="btn btn-openai" onclick="openaiPaste()">Save Token</button>
            <button class="btn btn-danger" id="btn-openai-disconnect" onclick="openaiDisconnect()" style="display:none">Disconnect</button>
            <button class="btn btn-muted" onclick="testProvider('openai')">Test Connection</button>
          </div>
          <div id="openai-test-result" style="margin-top:12px;font-size:12px;color:var(--muted);white-space:pre-wrap"></div>
        </div>
      </div>

    </div><!-- /main -->
  </div>

  <script>
  // ── State ──────────────────────────────────────────────────────────────
  let geminiPollTimer = null, openaiPollTimer = null;
  const USER_ID = 'dashboard_' + (localStorage.getItem('ai_uid') || (() => {
    const id = Math.random().toString(36).slice(2);
    localStorage.setItem('ai_uid', id);
    return id;
  })());

  // ── Nav ────────────────────────────────────────────────────────────────
  function showPanel(name) {
    document.querySelectorAll('.panel').forEach(p => p.classList.remove('active'));
    document.querySelectorAll('.nav-item').forEach(n => n.classList.remove('active'));
    document.getElementById('panel-' + name).classList.add('active');
    document.getElementById('nav-' + name) && document.getElementById('nav-' + name).classList.add('active');
    if (name === 'sentiment') loadSentiment(false);
    if (name === 'memory')    loadMemory();
  }

  // ── API ────────────────────────────────────────────────────────────────
  async function api(method, path, body) {
    const opts = { method, headers: { 'Content-Type': 'application/json' } };
    if (body) opts.body = JSON.stringify(body);
    const r = await fetch(path, opts);
    return r.json();
  }

  // ── Status refresh ─────────────────────────────────────────────────────
  async function refreshStatus() {
    const data = await api('GET', '/api/ai/status');
    const g = data.providers.gemini, o = data.providers.openai;

    // Top pill
    const pill = document.getElementById('active-pill');
    if (data.any_authenticated) {
      pill.textContent = `✓ ${(data.active_provider || '').toUpperCase()} Active`;
      pill.className = 'pill pill-green';
    } else {
      pill.textContent = 'No Provider Connected';
      pill.className = 'pill pill-muted';
    }

    // Sidebar dots
    setDot('gemini', g.status); setDot('openai', o.status);
    document.getElementById('gemini-status-text').textContent = statusLabel(g.status);
    document.getElementById('openai-status-text').textContent = statusLabel(o.status);

    // Auth panel buttons
    document.getElementById('btn-gemini-connect').style.display = g.authenticated ? 'none' : '';
    document.getElementById('btn-gemini-disconnect').style.display = g.authenticated ? '' : 'none';
    document.getElementById('btn-openai-disconnect').style.display = o.authenticated ? '' : 'none';
    if (g.client_id_set) document.getElementById('google-client-id').placeholder = '(already set)';
  }

  function setDot(provider, status) {
    const el = document.getElementById('dot-' + provider);
    el.className = 'dot ' + ({
      authenticated: 'dot-green', pending: 'dot-yellow', error: 'dot-red'
    }[status] || 'dot-muted');
  }
  function statusLabel(s) {
    return { authenticated: '✓ Connected', pending: '⏳ Pending…', error: '✗ Error', unauthenticated: 'Not connected' }[s] || s;
  }

  // ── Chat ───────────────────────────────────────────────────────────────
  function chatKeydown(e) {
    if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); sendChat(); }
  }
  function quickPrompt(text) {
    document.getElementById('chat-input').value = text;
    sendChat();
  }

  async function sendChat() {
    const input = document.getElementById('chat-input');
    const msg = input.value.trim();
    if (!msg) return;
    input.value = '';

    appendMsg('user', msg);
    const typingEl = appendMsg('assistant', '⏳ Thinking…', true);
    document.getElementById('chat-send-btn').disabled = true;

    try {
      const r = await api('POST', '/api/ai/chat', { message: msg, user_id: USER_ID });
      typingEl.remove();
      if (r.error) {
        appendMsg('assistant', '❌ ' + r.error);
      } else {
        appendMsg('assistant', r.response, false, r.provider);
      }
    } catch (e) {
      typingEl.remove();
      appendMsg('assistant', '❌ Network error: ' + e.message);
    }
    document.getElementById('chat-send-btn').disabled = false;
  }

  function appendMsg(role, text, isTyping = false, provider = '') {
    const box = document.getElementById('chat-messages');
    const div = document.createElement('div');
    div.className = 'msg ' + role;
    const now = new Date().toLocaleTimeString();
    const meta = role === 'assistant' ? `AI${provider ? ' · ' + provider : ''} · ${now}` : `You · ${now}`;
    div.innerHTML = `<div class="msg-bubble${isTyping ? ' typing' : ''}">${escHtml(text)}</div><div class="msg-meta">${meta}</div>`;
    box.appendChild(div);
    box.scrollTop = box.scrollHeight;
    return div;
  }

  async function clearChat() {
    if (!confirm('Clear AI conversation history?')) return;
    await api('POST', '/api/ai/chat/clear', { user_id: USER_ID });
    const box = document.getElementById('chat-messages');
    box.innerHTML = `<div class="msg assistant"><div class="msg-bubble">History cleared. How can I help?</div></div>`;
  }

  function escHtml(t) {
    return t.replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/\n/g,'<br>');
  }

  // ── Sentiment ──────────────────────────────────────────────────────────
  async function loadSentiment(force) {
    document.getElementById('sentiment-content').innerHTML = '<div style="text-align:center;padding:40px;color:var(--muted)">Loading… <span class="spinner"></span></div>';
    try {
      const r = await api('GET', '/api/ai/sentiment' + (force ? '?refresh=1' : ''));
      if (r.error) { document.getElementById('sentiment-content').innerHTML = '❌ ' + r.error; return; }

      const scoreColor = r.score > 30 ? '#22c55e' : r.score < -30 ? '#ef4444' : '#f59e0b';
      const fgPct = r.fear_greed_value;
      const fgColor = fgPct > 60 ? '#22c55e' : fgPct < 40 ? '#ef4444' : '#f59e0b';

      document.getElementById('sentiment-content').innerHTML = `
        <div style="display:flex;align-items:center;gap:24px;margin-bottom:20px">
          <div>
            <div class="sent-score" style="color:${scoreColor}">${r.emoji} ${r.score > 0 ? '+' : ''}${r.score.toFixed(0)}</div>
            <div class="sent-label" style="color:${scoreColor}">${r.label.replace(/_/g,' ')}</div>
            <div style="font-size:11px;color:var(--muted);margin-top:4px">Updated ${r.age_minutes}min ago via ${r.provider || 'rule-engine'}</div>
          </div>
          <div style="flex:1">
            <div style="font-size:12px;color:var(--muted);margin-bottom:4px">ETH: <strong style="color:var(--text)">$${r.eth_price.toLocaleString(undefined,{maximumFractionDigits:2})}</strong>  24h: <strong style="color:${r.price_change_24h>=0?'var(--green)':'var(--red)'}">${r.price_change_24h.toFixed(2)}%</strong>  7d: <strong style="color:${r.price_change_7d>=0?'var(--green)':'var(--red)'}">${r.price_change_7d.toFixed(2)}%</strong></div>
            <div style="font-size:12px;color:var(--muted);margin-bottom:4px">Fear & Greed: <strong style="color:${fgColor}">${r.fear_greed_value}/100 — ${r.fear_greed_class}</strong></div>
            <div class="gauge-bar"><div class="gauge-fill" style="width:${fgPct}%;background:${fgColor}"></div></div>
          </div>
        </div>
        <div class="sent-grid">
          <div class="sent-cell">
            <div class="sent-cell-label">🤖 AI Summary</div>
            <div style="font-size:12px;color:var(--text);line-height:1.5;margin-top:4px">${r.ai_summary || 'Connect an AI provider for synthesis'}</div>
          </div>
          <div class="sent-cell">
            <div class="sent-cell-label">💡 Trading Implication</div>
            <div style="font-size:12px;color:var(--text);line-height:1.5;margin-top:4px">${r.trading_implication || '—'}</div>
          </div>
          <div class="sent-cell">
            <div class="sent-cell-label">⚠️ Key Risks</div>
            <ul style="font-size:12px;color:var(--text);line-height:1.6;margin-top:4px;padding-left:14px">${(r.key_risks||[]).map(x=>`<li>${x}</li>`).join('')||'<li>—</li>'}</ul>
          </div>
          <div class="sent-cell">
            <div class="sent-cell-label">📰 Recent Headlines</div>
            <ul class="headlines-list" style="margin-top:4px">${(r.top_headlines||[]).map(h=>`<li>${h.slice(0,80)}…</li>`).join('')||'<li style="color:var(--muted)">No headlines</li>'}</ul>
          </div>
        </div>`;
    } catch(e) {
      document.getElementById('sentiment-content').innerHTML = '❌ ' + e.message;
    }
  }

  // ── Briefing ───────────────────────────────────────────────────────────
  async function loadBriefing() {
    const btn = document.getElementById('briefing-gen-btn');
    btn.disabled = true; btn.innerHTML = '<span class="spinner"></span> Generating…';
    document.getElementById('briefing-text').textContent = 'Generating daily briefing with AI…';
    document.getElementById('briefing-provider').textContent = '';
    try {
      const r = await api('GET', '/api/ai/briefing');
      if (r.error) { document.getElementById('briefing-text').textContent = '❌ ' + r.error; }
      else {
        document.getElementById('briefing-text').textContent = r.text;
        document.getElementById('briefing-provider').textContent =
          `Generated by ${r.provider || 'AI'}${r.cached ? ' (cached)' : ' (new)'} · ${new Date().toLocaleString()}`;
      }
    } catch(e) {
      document.getElementById('briefing-text').textContent = '❌ ' + e.message;
    }
    btn.disabled = false; btn.textContent = 'Regenerate';
  }

  // ── Memory ─────────────────────────────────────────────────────────────
  async function loadMemory() {
    try {
      const r = await api('GET', '/api/ai/memory');
      if (r.error) return;
      const s = r.stats;
      document.getElementById('memory-stats').innerHTML = `
        <div class="stat-box"><div class="stat-val">${s.total}</div><div class="stat-label">Total Signals</div></div>
        <div class="stat-box"><div class="stat-val">${s.win_rate.toFixed(0)}%</div><div class="stat-label">Win Rate</div></div>
        <div class="stat-box"><div class="stat-val">${s.avg_ai_confidence.toFixed(0)}</div><div class="stat-label">Avg AI Confidence</div></div>`;
      const tbody = document.getElementById('memory-signals-body');
      if (!r.recent_signals || !r.recent_signals.length) {
        tbody.innerHTML = '<tr><td colspan="6" style="color:var(--muted);text-align:center;padding:16px">No signals in memory yet</td></tr>';
        return;
      }
      tbody.innerHTML = r.recent_signals.map(s => `
        <tr>
          <td style="font-family:monospace;color:var(--accent2)">${s.id}</td>
          <td>${s.instrument}</td>
          <td><span style="font-weight:600;color:${{'A+':'#22c55e','A':'#6366f1','B':'#f59e0b'}[s.grade]||'var(--muted)'}">${s.grade}</span></td>
          <td>${s.score}</td>
          <td>${s.ai_conf ? s.ai_conf.toFixed(0) : '—'}</td>
          <td style="color:${{'WIN':'#22c55e','LOSS':'#ef4444','OPEN':'var(--cyan)'}[s.outcome]||'var(--muted)'}">${s.outcome}</td>
        </tr>`).join('');
    } catch(e) {}
  }

  // ── Gemini Auth ─────────────────────────────────────────────────────────
  async function geminiConnect() {
    const cid = document.getElementById('google-client-id').value.trim();
    const cs  = document.getElementById('google-client-secret').value.trim();
    if (cid || cs) await api('POST', '/api/ai/gemini/configure', { client_id: cid, client_secret: cs });

    const btn = document.getElementById('btn-gemini-connect');
    btn.disabled = true; btn.innerHTML = '<span class="spinner"></span> Starting…';

    const res = await api('POST', '/api/ai/gemini/connect');
    if (res.error) { alert('Error: ' + res.error); btn.disabled = false; btn.textContent = 'Connect with Google'; return; }

    document.getElementById('device-url').href = res.verification_url;
    document.getElementById('device-url').textContent = res.verification_url;
    document.getElementById('device-code').textContent = res.user_code;
    document.getElementById('device-code-box').classList.add('show');
    btn.textContent = 'Waiting…';

    geminiPollTimer = setInterval(async () => {
      const s = await api('GET', '/api/ai/gemini/poll');
      if (s.status === 'authenticated') {
        clearInterval(geminiPollTimer);
        document.getElementById('device-code-box').classList.remove('show');
        btn.disabled = false; btn.textContent = 'Connect with Google';
        await refreshStatus(); showPanel('chat');
      } else if (s.status === 'error') {
        clearInterval(geminiPollTimer);
        alert('Auth failed: ' + (s.error || 'unknown'));
        document.getElementById('device-code-box').classList.remove('show');
        btn.disabled = false; btn.textContent = 'Connect with Google';
      }
    }, 3000);
  }

  async function geminiDisconnect() {
    if (!confirm('Disconnect Gemini?')) return;
    await api('POST', '/api/ai/gemini/disconnect');
    await refreshStatus();
  }

  // ── OpenAI Auth ────────────────────────────────────────────────────────
  async function openaiConnect() {
    const btn = document.getElementById('btn-openai-browser');
    btn.disabled = true; btn.innerHTML = '<span class="spinner"></span> Opening browser…';
    const res = await api('POST', '/api/ai/openai/connect');
    if (res.error) { alert('Error: ' + res.error); btn.disabled = false; btn.textContent = 'Open Browser Login'; return; }
    document.getElementById('openai-browser-status').textContent = 'Browser opened — complete login and return here';
    btn.textContent = 'Waiting…';
    openaiPollTimer = setInterval(async () => {
      const s = await api('GET', '/api/ai/openai/poll');
      if (s.status === 'authenticated') {
        clearInterval(openaiPollTimer);
        document.getElementById('openai-browser-status').textContent = '✓ Authenticated';
        btn.disabled = false; btn.textContent = 'Open Browser Login';
        await refreshStatus(); showPanel('chat');
      } else if (s.status === 'error') {
        clearInterval(openaiPollTimer);
        document.getElementById('openai-browser-status').textContent = 'Failed: ' + (s.error || 'error');
        btn.disabled = false; btn.textContent = 'Open Browser Login';
      }
    }, 2000);
  }

  async function openaiPaste() {
    const t = document.getElementById('openai-token').value.trim();
    const o = document.getElementById('openai-org').value.trim();
    if (!t) { alert('Token required'); return; }
    const r = await api('POST', '/api/ai/openai/token', { token: t, org_id: o });
    if (r.ok) { await refreshStatus(); showPanel('chat'); }
    else alert('Error: ' + (r.error || 'unknown'));
  }

  async function openaiDisconnect() {
    if (!confirm('Disconnect OpenAI?')) return;
    await api('POST', '/api/ai/openai/disconnect');
    await refreshStatus();
  }

  // ── Test ───────────────────────────────────────────────────────────────
  async function testProvider(provider) {
    const el = document.getElementById(provider + '-test-result');
    el.textContent = 'Testing… ⏳';
    const r = await api('GET', `/api/ai/test?provider=${provider}`);
    el.textContent = r.response || ('Error: ' + (r.error || 'no response'));
  }

  // ── Init ───────────────────────────────────────────────────────────────
  refreshStatus();
  setInterval(refreshStatus, 12000);
  </script>
</body>
</html>
"""



# ── Routes ─────────────────────────────────────────────────────────────────

@ai_bp.route("/ai")
def ai_page():
    return AI_PAGE_HTML


@ai_bp.route("/api/ai/status")
def ai_status():
    mgr = get_ai_manager()
    return jsonify(mgr.status_dict())


# ── Gemini ─────────────────────────────────────────────────────────────────

@ai_bp.route("/api/ai/gemini/configure", methods=["POST"])
def gemini_configure():
    data = request.get_json() or {}
    cid = data.get("client_id", "").strip()
    cs  = data.get("client_secret", "").strip()
    if not cid and not cs:
        return jsonify({"ok": False, "error": "No credentials provided"})
    get_ai_manager().gemini.update_credentials(cid, cs)
    return jsonify({"ok": True})


@ai_bp.route("/api/ai/gemini/connect", methods=["POST"])
def gemini_connect():
    try:
        result = _run_async(get_ai_manager().gemini.start_device_flow())
        return jsonify(result)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        log.error("Gemini connect error", error=str(exc))
        return jsonify({"error": str(exc)}), 500


@ai_bp.route("/api/ai/gemini/poll")
def gemini_poll():
    mgr = get_ai_manager().gemini
    return jsonify({
        "status":   mgr.status,
        "error":    mgr.error,
        "authenticated": mgr.is_authenticated,
    })


@ai_bp.route("/api/ai/gemini/disconnect", methods=["POST"])
def gemini_disconnect():
    _run_async(get_ai_manager().gemini.revoke())
    return jsonify({"ok": True})


# ── OpenAI ─────────────────────────────────────────────────────────────────

@ai_bp.route("/api/ai/openai/connect", methods=["POST"])
def openai_connect():
    try:
        auth_url = get_ai_manager().openai.start_browser_flow()
        # Start polling in background thread
        def _poll_bg():
            asyncio.run(get_ai_manager().openai.poll_callback(timeout=300))
        t = threading.Thread(target=_poll_bg, daemon=True, name="openai_oauth_poll")
        t.start()
        return jsonify({"ok": True, "auth_url": auth_url})
    except Exception as exc:
        log.error("OpenAI connect error", error=str(exc))
        return jsonify({"error": str(exc)}), 500


@ai_bp.route("/api/ai/openai/poll")
def openai_poll():
    mgr = get_ai_manager().openai
    return jsonify({
        "status":        mgr.status,
        "error":         mgr.error,
        "authenticated": mgr.is_authenticated,
    })


@ai_bp.route("/api/ai/openai/token", methods=["POST"])
def openai_set_token():
    data = request.get_json() or {}
    token  = data.get("token", "").strip()
    org_id = data.get("org_id", "").strip()
    if not token:
        return jsonify({"ok": False, "error": "Token is required"}), 400
    try:
        get_ai_manager().openai.set_token_directly(token, org_id)
        return jsonify({"ok": True})
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400


@ai_bp.route("/api/ai/openai/disconnect", methods=["POST"])
def openai_disconnect():
    _run_async(get_ai_manager().openai.revoke())
    return jsonify({"ok": True})


# ── Test ───────────────────────────────────────────────────────────────────

@ai_bp.route("/api/ai/test")
def ai_test():
    provider = request.args.get("provider") or None
    mgr      = get_ai_manager()

    if not mgr.any_authenticated:
        return jsonify({"error": "No AI provider authenticated"}), 400

    prompt = (
        "In 2 sentences, summarise the key factors that make ETH options "
        "attractive in a high implied volatility environment. Be concise."
    )

    try:
        response = _run_async(mgr.generate(prompt, max_tokens=200, prefer=provider))
        if response:
            return jsonify({"provider": mgr.active_provider, "response": response})
        return jsonify({"error": "No response from provider"}), 500
    except Exception as exc:
        return jsonify({"error": str(exc)}), 500


# ── AI Chat ────────────────────────────────────────────────────────────────

@ai_bp.route("/api/ai/chat", methods=["POST"])
def ai_chat():
    """Multi-turn AI chat with tool calling support."""
    data = request.get_json() or {}
    question = data.get("message", "").strip()
    user_id  = data.get("user_id", "dashboard_user")

    if not question:
        return jsonify({"error": "message is required"}), 400

    mgr = get_ai_manager()
    if not mgr.any_authenticated:
        return jsonify({"error": "No AI provider authenticated"}), 400

    try:
        from app.ai.ai_tools import run_tool_loop
        response = _run_async(run_tool_loop(
            ai_manager=mgr,
            initial_prompt=question,
            user_id=user_id,
            system=(
                "You are an expert ETH options trading AI assistant. You have access to "
                "live market data, signals, and portfolio state via tools. Be concise and "
                "focused on actionable trading insights. Use markdown formatting."
            ),
            max_rounds=5,
            include_memory_context=True,
        ))
        return jsonify({
            "response": response,
            "provider": mgr.active_provider,
        })
    except Exception as exc:
        log.error("AI chat error", error=str(exc))
        return jsonify({"error": str(exc)}), 500


@ai_bp.route("/api/ai/chat/clear", methods=["POST"])
def ai_chat_clear():
    """Clear conversation history for a user."""
    data    = request.get_json() or {}
    user_id = data.get("user_id", "dashboard_user")
    try:
        from app.ai.ai_memory import get_memory
        get_memory().clear_conv(user_id)
        return jsonify({"ok": True})
    except Exception as exc:
        return jsonify({"error": str(exc)}), 500


# ── Sentiment ──────────────────────────────────────────────────────────────

@ai_bp.route("/api/ai/sentiment")
def ai_sentiment():
    """Get current ETH sentiment analysis."""
    force = request.args.get("refresh") == "1"
    try:
        from app.ai.ai_sentiment import get_sentiment_engine
        result = _run_async(get_sentiment_engine().get_sentiment(force_refresh=force))
        return jsonify({
            "score":               result.score,
            "label":               result.label,
            "emoji":               result.emoji,
            "fear_greed_value":    result.fear_greed_value,
            "fear_greed_class":    result.fear_greed_class,
            "price_change_24h":    result.price_change_24h,
            "price_change_7d":     result.price_change_7d,
            "eth_price":           result.eth_price,
            "ai_summary":          result.ai_summary,
            "trading_implication": result.trading_implication,
            "key_risks":           result.key_risks,
            "top_headlines":       result.top_headlines,
            "provider":            result.provider,
            "age_minutes":         int((time.time() - result.generated_at) / 60),
        })
    except Exception as exc:
        log.error("AI sentiment error", error=str(exc))
        return jsonify({"error": str(exc)}), 500


# ── Daily Briefing ─────────────────────────────────────────────────────────

@ai_bp.route("/api/ai/briefing")
def ai_briefing_get():
    """Get today's daily briefing (cached or generate new)."""
    try:
        from app.ai.ai_memory import get_memory
        from app.dashboard.app import _dashboard_state
        state    = _dashboard_state
        existing = get_memory().today_briefing()
        if existing:
            return jsonify({"text": existing["text"], "provider": existing.get("provider"), "cached": True})

        # Generate fresh
        from app.ai.ai_briefing import generate_daily_briefing
        text = _run_async(generate_daily_briefing(
            eth_spot    = state.get("eth_spot", 0),
            dvol_rank   = state.get("dvol_rank_30d", 0),
            bias        = state.get("bias", "UNKNOWN"),
            regime      = state.get("regime", "UNKNOWN"),
            vol_regime  = state.get("vol_regime", "UNKNOWN"),
            iv_rv_ratio = state.get("iv_rv_ratio", 0),
        ))
        if not text:
            return jsonify({"error": "AI not available"}), 503

        from app.ai import get_ai_manager
        return jsonify({"text": text, "provider": get_ai_manager().active_provider, "cached": False})

    except Exception as exc:
        log.error("AI briefing error", error=str(exc))
        return jsonify({"error": str(exc)}), 500


# ── Memory & Stats ─────────────────────────────────────────────────────────

@ai_bp.route("/api/ai/memory")
def ai_memory_stats():
    """Return AI memory statistics and recent signals."""
    try:
        from app.ai.ai_memory import get_memory
        mem   = get_memory()
        stats = mem.signal_stats()
        sigs  = mem.get_recent_signals(10)
        briefing = mem.latest_briefing()
        return jsonify({
            "stats": stats,
            "recent_signals": [
                {
                    "id":       s.signal_id,
                    "instrument": s.instrument,
                    "grade":    s.grade,
                    "score":    round(s.score, 1),
                    "ai_conf":  s.ai_confidence,
                    "outcome":  s.outcome or "OPEN",
                    "generated_at": s.generated_at,
                }
                for s in reversed(sigs)
            ],
            "latest_briefing_date": briefing.get("date") if briefing else None,
        })
    except Exception as exc:
        return jsonify({"error": str(exc)}), 500


# ── Registration ───────────────────────────────────────────────────────────

def register_ai_routes(app: Flask) -> None:
    """Register the AI blueprint on the Flask app."""
    app.register_blueprint(ai_bp)
    log.info("AI routes registered at /ai and /api/ai/*")
