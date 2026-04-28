"""
android_main.py — Kivy entrypoint for the ETH Signal Bot Android app.

This module is what python-for-android (Buildozer) invokes when the APK
launches. It deliberately stays small — its only job in Phase 2 is to:

  • Render a minimal Kivy UI so the APK is visibly alive.
  • Provide a Start / Stop control surface for the bot foreground service
    (defined in ``android_service.py``).
  • Expose hooks the later phases will fill in (WebView for the Flask
    dashboard, an .env editor, status streaming).

The actual signal-engine + Telegram + Flask dashboard runs in a separate
Android **foreground service** so the bot keeps scanning when the user
switches away from the app. The service is started/stopped from this UI
via ``android.PythonService`` (provided by python-for-android).

On non-Android hosts (Linux laptop, macOS desktop), this file still imports
and runs — pyjnius/android-only calls are guarded with ``try/except`` so
the same source can be smoke-tested on the dev machine.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Optional

# ── Path bootstrap ────────────────────────────────────────────────────────
# On Android, ``app`` and friends sit next to this file inside the APK's
# private data dir. Make sure imports work in both contexts.
HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))


def _is_android() -> bool:
    """True when running inside an Android APK built by python-for-android."""
    return "ANDROID_ARGUMENT" in os.environ or "ANDROID_PRIVATE" in os.environ


# ── Kivy imports (deferred so this module is importable on any platform) ─
def _make_app():
    from kivy.app import App
    from kivy.uix.boxlayout import BoxLayout
    from kivy.uix.button import Button
    from kivy.uix.label import Label
    from kivy.clock import Clock

    class BotApp(App):
        title = "ETH Signal Bot"

        def build(self):  # type: ignore[override]
            root = BoxLayout(orientation="vertical", padding=24, spacing=16)

            self.header = Label(
                text="[b]ETH Signal Bot[/b]\nv8 — Android",
                markup=True,
                size_hint_y=None,
                height=88,
                halign="center",
            )
            root.add_widget(self.header)

            self.status = Label(
                text="Status: idle",
                size_hint_y=None,
                height=44,
                halign="center",
            )
            root.add_widget(self.status)

            self.start_btn = Button(text="Start bot", size_hint_y=None, height=64)
            self.start_btn.bind(on_release=lambda *_: self.start_service())
            root.add_widget(self.start_btn)

            self.stop_btn = Button(text="Stop bot", size_hint_y=None, height=64)
            self.stop_btn.bind(on_release=lambda *_: self.stop_service())
            root.add_widget(self.stop_btn)

            self.dashboard_btn = Button(
                text="Open dashboard (127.0.0.1:8080)",
                size_hint_y=None,
                height=64,
            )
            self.dashboard_btn.bind(on_release=lambda *_: self.open_dashboard())
            root.add_widget(self.dashboard_btn)

            root.add_widget(Label())  # spacer
            self.footer = Label(
                text="Telegram delivers signals to your chat.\nThis screen is the local control panel.",
                size_hint_y=None,
                height=64,
                halign="center",
            )
            root.add_widget(self.footer)

            Clock.schedule_interval(self._poll_service_status, 2.0)
            return root

        # ── Service control ────────────────────────────────────────────────
        def start_service(self) -> None:
            if not _is_android():
                self.status.text = "Status: (would start service on real Android)"
                return
            try:
                from jnius import autoclass

                package_id = os.environ.get(
                    "P4A_BOOTSTRAP_NAME", "com.velorabagslondon.ethsignalbot"
                ).replace(".", "/")
                service = autoclass(f"{package_id}/ServiceBotservice")  # type: ignore[arg-type]
                mActivity = autoclass("org.kivy.android.PythonActivity").mActivity  # noqa: N806
                service.start(mActivity, "")
                self.status.text = "Status: bot service started"
            except Exception as exc:  # pragma: no cover — Android runtime path
                self.status.text = f"Start failed: {exc}"

        def stop_service(self) -> None:
            if not _is_android():
                self.status.text = "Status: (would stop service on real Android)"
                return
            try:
                from jnius import autoclass

                package_id = os.environ.get(
                    "P4A_BOOTSTRAP_NAME", "com.velorabagslondon.ethsignalbot"
                ).replace(".", "/")
                service = autoclass(f"{package_id}/ServiceBotservice")  # type: ignore[arg-type]
                mActivity = autoclass("org.kivy.android.PythonActivity").mActivity  # noqa: N806
                service.stop(mActivity)
                self.status.text = "Status: bot service stopped"
            except Exception as exc:  # pragma: no cover — Android runtime path
                self.status.text = f"Stop failed: {exc}"

        def open_dashboard(self) -> None:
            """Phase 4 will replace this with an in-app WebView screen."""
            url = "http://127.0.0.1:8080/"
            if not _is_android():
                self.status.text = f"Would open {url} in WebView"
                return
            try:
                from jnius import autoclass, cast

                Intent = autoclass("android.content.Intent")
                Uri = autoclass("android.net.Uri")
                PythonActivity = autoclass("org.kivy.android.PythonActivity")
                intent = Intent(Intent.ACTION_VIEW, Uri.parse(url))
                current = cast("android.app.Activity", PythonActivity.mActivity)
                current.startActivity(intent)
            except Exception as exc:  # pragma: no cover — Android runtime path
                self.status.text = f"Open failed: {exc}"

        # ── Status polling ─────────────────────────────────────────────────
        def _poll_service_status(self, _dt: float) -> None:
            """Light-touch heartbeat. Phase 3 wires this to a shared file."""
            heartbeat: Optional[str] = None
            try:
                hb = HERE / "data" / "service_heartbeat.txt"
                if hb.exists():
                    heartbeat = hb.read_text(encoding="utf-8").strip()
            except Exception:
                heartbeat = None
            if heartbeat:
                self.status.text = f"Status: {heartbeat}"

    return BotApp


def main() -> None:
    BotApp = _make_app()
    BotApp().run()


if __name__ == "__main__":
    main()
