"""Standalone launcher for the LinkedIn 1st-Degree Referral Outreach Hub (/referrals)."""
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser

from aiohttp import web

from src.web.server import create_app

PRIMARY_PORT = 5000
FALLBACK_PORT = 5050


def _is_port_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def _has_referral_hub(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/referrals/status", timeout=1.5) as resp:
            return resp.status == 200
    except Exception:
        return False


def _pick_port() -> tuple[int, bool]:
    """Returns (port, already_running)."""
    if _is_port_open(PRIMARY_PORT):
        if _has_referral_hub(PRIMARY_PORT):
            return PRIMARY_PORT, True
        # Port 5000 is held by an older server without /referrals -> launch on dedicated port 5050+
        for p in range(FALLBACK_PORT, FALLBACK_PORT + 20):
            if _is_port_open(p):
                if _has_referral_hub(p):
                    return p, True
            else:
                return p, False
    return PRIMARY_PORT, False


def _open_browser_when_ready(port: int):
    url = f"http://localhost:{port}/referrals"
    for _ in range(25):
        if _is_port_open(port):
            break
        time.sleep(0.2)
    try:
        webbrowser.open(url)
    except Exception:
        print(f"Open in browser: {url}")


if __name__ == "__main__":
    if sys.platform == "win32":
        try:
            sys.stdout.reconfigure(encoding="utf-8")
            sys.stderr.reconfigure(encoding="utf-8")
        except Exception:
            pass

    port, already_running = _pick_port()
    url = f"http://localhost:{port}/referrals"

    if already_running:
        print(f"Referral Hub already active! Opening: {url}")
        webbrowser.open(url)
        sys.exit(0)

    if port != PRIMARY_PORT:
        print(f"[INFO] Older server detected on port {PRIMARY_PORT}. Starting Referral Hub on dedicated port {port}...")

    print("=" * 68)
    print("🤝 RAUSHONIX REFERRAL HUB — LinkedIn 1st-Degree Referral Engine")
    print("=" * 68)
    print(f"👉 Opening dedicated Referral Hub website at: {url}")
    print("👉 Keep this terminal open while running referral campaigns.")
    print("=" * 68)

    threading.Thread(target=_open_browser_when_ready, args=(port,), daemon=True).start()
    app = create_app()
    web.run_app(app, host="127.0.0.1", port=port, print=False)
