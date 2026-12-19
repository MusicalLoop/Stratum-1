"""
display_ctrl.py — Keyboard control client for the LED display.

Run this in an SSH session (or KVM terminal) to control the display
using the same key bindings as TimeController2. Sends commands via
HTTP to the running Flask app.

Usage:
    cd /opt/stratum1-dashboard
    python3 app/display_ctrl.py

    # Or specify a different host/port:
    python3 app/display_ctrl.py --host 192.168.1.100 --port 8080

Keys:
    < or ,    previous page
    > or .    next page
    s         start rotation
    h         halt rotation (lock on current page)
    ]         brightness up
    [         brightness down
    o         toggle display on/off
    i         show current status
    q         quit this control script (display keeps running)
    Ctrl+C    quit

The display thread in the Flask app continues running independently.
This script just sends HTTP commands to it.
"""

import sys
import os
import argparse
import time

# Attempt to import requests; fall back to urllib
try:
    import requests as _requests
    def _put(url, json):
        r = _requests.put(url, json=json, timeout=3)
        return r.json()
    def _get(url):
        r = _requests.get(url, timeout=3)
        return r.json()
except ImportError:
    import urllib.request
    import json as _json
    def _put(url, data_dict):
        body = _json.dumps(data_dict).encode()
        req = urllib.request.Request(url, data=body, method='PUT',
                                     headers={'Content-Type': 'application/json'})
        with urllib.request.urlopen(req, timeout=3) as r:
            return _json.loads(r.read())
    def _get(url):
        with urllib.request.urlopen(url, timeout=3) as r:
            return _json.loads(r.read())


def _send(base_url, cmd, **kwargs):
    """Send a display command and return the response."""
    try:
        payload = {"cmd": cmd, **kwargs}
        return _put(f"{base_url}/api/display", payload)
    except Exception as e:
        return {"error": str(e)}


def _status(base_url):
    """Fetch and print current display status."""
    try:
        s = _get(f"{base_url}/api/display")
        rot   = "[ROT]" if s.get("rotating") else "[HLT]"
        pwr   = "[ON] " if s.get("display_on") else "[OFF]"
        dot   = "●PPS" if s.get("pps_locked") else "○pps"
        brt   = s.get("brightness", "?")
        page  = s.get("page_name", "?")
        left  = s.get("left_txt", "")
        right = s.get("right_txt", "")
        dim   = " [DIM]" if s.get("dim_active") else ""
        hw    = "HW:OK" if s.get("hardware_ok") else "HW:MISSING"
        print(f"\r{rot}{pwr} Brt:{brt:2} {dot}{dim} | {page:4s} | L:{left} R:{right} | {hw}          ",
              end="", flush=True)
    except Exception as e:
        print(f"\rStatus error: {e}          ", end="", flush=True)


def run(base_url):
    """Main keyboard control loop."""
    import tty
    import termios

    print(f"Display control — connected to {base_url}")
    print("Keys: < > navigate  s start  h halt  [ ] brightness  o on/off  i info  q quit")
    print()

    # Show initial status
    _status(base_url)

    fd = sys.stdin.fileno()
    old_settings = termios.tcgetattr(fd)

    try:
        tty.setraw(fd)
        while True:
            char = sys.stdin.read(1)

            if char in ('q', '\x03'):   # q or Ctrl+C
                break
            elif char in ('>', '.'):
                _send(base_url, "next")
            elif char in ('<', ','):
                _send(base_url, "prev")
            elif char == 's':
                _send(base_url, "start")
            elif char == 'h':
                _send(base_url, "stop")
            elif char == ']':
                _send(base_url, "brightness_up", source="keyboard")
            elif char == '[':
                _send(base_url, "brightness_down", source="keyboard")
            elif char == 'o':
                _send(base_url, "toggle_on")
            elif char == 'i':
                pass  # status shown below

            time.sleep(0.05)
            _status(base_url)

    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)
        print("\n\nDisplay control exited. Display continues running.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Keyboard control for the Stratum-1 LED display"
    )
    parser.add_argument("--host", default="localhost",
                        help="Flask app host (default: localhost)")
    parser.add_argument("--port", default=8080, type=int,
                        help="Flask app port (default: 8080)")
    args = parser.parse_args()

    base_url = f"http://{args.host}:{args.port}"

    # Test connectivity first
    try:
        state = _get(f"{base_url}/api/display")
        if not state.get("hardware_ok"):
            print(f"Warning: display hardware not detected on {args.host}")
            print("Commands will be accepted but nothing will show on the display.")
            print()
    except Exception as e:
        print(f"Cannot connect to dashboard at {base_url}: {e}")
        print("Is the Flask app running? Try: sudo systemctl status stratum1-dashboard")
        sys.exit(1)

    run(base_url)
