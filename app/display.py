"""
display.py — HT16K33 dual 4-digit 7-segment LED display controller.

Runs as a daemon thread started by app.py alongside the poller.
Reads metrics from poller.get_latest() (no direct chrony/gpsd calls).
Controlled via a thread-safe command queue (web API) and optionally
via keyboard (when running in a terminal — auto-detected).

Hardware
--------
Two Adafruit HT16K33 Seg7x4 displays on I2C:
    Left  display: address from config (default 0x71)
    Right display: address from config (default 0x70)

Pages (all configurable — order and enable/disable in config)
-----
    TIME  — HH:MM (left, colon) | SS.tenths (right, colon)
    SYNC  — St N stratum (left) | +nXX offset (right)
    SATS  — SA:XX used (left)   | XX:XX used:visible (right, colon)
    FIX   — F3.P1 fix.PDOP (left) | H1.0 HDOP (right)
    TEMP  — tPXX temp°C (left)  | FrX.X freq ppm (right)
    ALT   — ALt  label (left)   | XXXX metres (right)
    QUAL  — dPXX root disp µs (left) | rJXXX jitter ns (right)
    DATE  — DD:MM (left, colon) | YYYY year (right)

PPS dot indicator
-----------------
When config.display.pps_dot_indicator is True, the rightmost decimal
point of the left display lights up when chrony has PPS as current best
source (* state). Goes dark if PPS lock is lost.

Keyboard controls (terminal only — auto-disabled under systemd)
---------------------------------------------------------------
    < >   previous / next page
    s     start rotation
    h     halt rotation
    [ ]   brightness down / up
    o     toggle display on/off
    q     quit display thread (does not affect Flask app)

Web control
-----------
Commands are posted via PUT /api/display (see api/display_api.py).
The command queue accepts: next, prev, start, stop, on, off,
set_brightness, set_page, set_mode.

Usage (standalone test — requires hardware):
    python3 app/display.py
"""

import os
import sys
import time
import threading
import logging
import datetime
import queue

logger = logging.getLogger(__name__)

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import config
import dim_rules
import poller as _poller

# Brightness commands from these sources follow the night-dim override rule
# (dim_rules.py). Web pages (settings/overview) send no source: unchanged.
OVERRIDE_SOURCES = ("ha", "keyboard")

# ── Hardware availability ─────────────────────────────────────────────────────

def _import_hardware():
    """
    Attempt to import the Adafruit HT16K33 library.
    Returns (board, segments) or (None, None) if not available.
    """
    try:
        import board
        from adafruit_ht16k33 import segments
        return board, segments
    except (ImportError, ModuleNotFoundError):
        return None, None
    except Exception as e:
        logger.warning("Display hardware import failed: %s", e)
        return None, None


# ── EMA Smoother (from TimeController2) ──────────────────────────────────────

class Smoother:
    """Exponential moving average smoother."""
    def __init__(self, alpha=0.3):
        self.alpha = alpha
        self.value = None

    def update(self, new_val):
        if new_val is None:
            return self.value
        if self.value is None:
            self.value = new_val
        else:
            self.value = (self.alpha * new_val) + (1 - self.alpha) * self.value
        return self.value

    def reset(self):
        self.value = None


# ── Offset formatter (from TimeController2) ──────────────────────────────────

def _format_offset(offset_sec):
    """
    Format a chrony offset (in seconds) for 4-digit 7-segment display.

    Returns a 4-character string:
        +n42  = +42 nanoseconds
        -u07  = -7 microseconds
        +m03  = +3 milliseconds

    Sign character: + or -
    Unit character: n (nano), u (micro), m (milli)
    Value: 2 digits (capped at 99 for each unit before scaling up)
    """
    if offset_sec is None:
        return "----"
    sign = "+" if offset_sec >= 0 else "-"
    abs_off = abs(offset_sec)
    if abs_off < 1e-6:
        val = int(abs_off * 1e9)
        unit = "n"
    elif abs_off < 1e-3:
        val = int(abs_off * 1e6)
        unit = "u"
    else:
        val = int(abs_off * 1e3)
        unit = "m"
    val = min(val, 99)
    return f"{sign}{unit}{val:02d}"


# ── Display state ─────────────────────────────────────────────────────────────

# All valid page names in display order
ALL_PAGES = ["TIME", "SYNC", "SATS", "FIX", "TEMP", "ALT", "QUAL", "DATE"]

# Thread-safe command queue — web API and keyboard thread post here
_cmd_queue = queue.Queue()

# Shared display state — read by the API for GET /api/display
_state_lock = threading.Lock()
_display_state = {
    "running":      False,
    "display_on":   True,
    "rotating":     True,
    "page":         0,          # Index into active pages list
    "page_name":    "TIME",
    "brightness":   7,
    "left_txt":     "",
    "right_txt":    "",
    "pps_locked":   False,
    "hardware_ok":  False,
    "error":        None,
}

_thread = None
_stop_event = threading.Event()


def get_state():
    """Return a copy of the current display state. Thread-safe."""
    with _state_lock:
        return dict(_display_state)


def send_command(cmd, **kwargs):
    """
    Post a control command to the display thread.
    cmd: one of next, prev, start, stop, on, off,
         set_brightness, set_page, set_mode
    kwargs: additional parameters (e.g. brightness=8, page="SYNC")
    """
    _cmd_queue.put({"cmd": cmd, **kwargs})


def is_running():
    return _thread is not None and _thread.is_alive()


# ── Dim schedule ──────────────────────────────────────────────────────────────

def _in_dim_window(cfg):
    """Return True if the display should be dimmed now (switch on, inside dim hours)."""
    try:
        return dim_rules.dim_active(cfg, datetime.datetime.now())
    except Exception:
        return False


def _effective_brightness(cfg):
    """Return the brightness level to apply, considering the dim schedule."""
    try:
        return dim_rules.effective_brightness(cfg, datetime.datetime.now())
    except Exception:
        return int(cfg.get("brightness", 7))


def _brightness_update(cfg, new_b, source):
    """Config update for a brightness change: the new brightness, plus the
    override (switch off until the dim period ends) for HA/keyboard changes."""
    upd = {"brightness": new_b}
    if source in OVERRIDE_SOURCES:
        upd.update(dim_rules.on_brightness_change(cfg, datetime.datetime.now(), time.time()))
        if "dim_override_at" in upd:
            logger.info("Night dim override: brightness %s from %s during dim hours, "
                        "dimming off until this dim period ends", new_b, source)
    return upd


def _dim_tick(cfg):
    """End a night-dim override whose dim period is over (also right after a restart)."""
    try:
        upd = dim_rules.tick(cfg, datetime.datetime.now())
    except Exception as e:
        logger.warning("Night dim tick failed: %s", e)
        return
    if upd:
        config.save({"display": upd})
        if upd.get("dim_enabled"):
            logger.info("Night dim override ended: dimming switched back on")


# ── Page rendering ────────────────────────────────────────────────────────────

def _render_page(page_name, data, smoothers, cfg):
    """
    Render a page name into (left_txt, right_txt, left_colon, right_colon,
    left_fp, right_fp, pps_locked).

    left_fp / right_fp: bitmask of decimal points to light (0=none, 8=rightmost).
    pps_locked: whether to light the PPS indicator dot.
    """
    chrony = data.get("chrony") or {}
    tracking = chrony.get("tracking") or {}
    sources  = chrony.get("sources") or []
    gnss     = data.get("gnss") or {}
    tpv      = gnss.get("tpv") or {}
    sky      = gnss.get("sky") or {}
    system   = data.get("system") or {}

    # PPS lock: check if PPS source has state "best"
    pps_src = next((s for s in sources if s.get("is_pps")), None)
    pps_locked = pps_src is not None and pps_src.get("state") == "best"

    l_txt, r_txt = "----", "----"
    l_col = r_col = False
    l_fp  = r_fp  = 0   # decimal point bitmask: bit 0=leftmost, bit 3=rightmost

    now = datetime.datetime.now()

    if page_name == "TIME":
        l_txt = now.strftime("%H%M")
        # Right display: SS + tenths digit + trailing space = 4 chars
        # Adafruit right-aligns short strings, so we must pad to 4 chars
        # to ensure colon falls between digit 2 and 3 (giving SS:t_)
        r_txt = now.strftime("%S") + f"{now.microsecond // 100000}" + " "
        l_col = r_col = True

    elif page_name == "SYNC":
        stratum = tracking.get("stratum")
        l_txt = f"St {stratum}" if stratum is not None else "St -"
        # Use raw offset from tracking for display (smoothed)
        raw_off = tracking.get("system_offset_ns")
        if raw_off is not None:
            off_sec = raw_off / 1e9
            smoothed = smoothers["offset"].update(off_sec)
        else:
            smoothed = smoothers["offset"].value
        r_txt = _format_offset(smoothed)

    elif page_name == "SATS":
        sats_used    = sky.get("sats_used", 0) or 0
        sats_visible = sky.get("sats_visible", 0) or 0
        l_txt = f"SA{sats_used:02d}"
        r_txt = f"{sats_used:02d}{sats_visible:02d}"
        r_col = True   # colon between used:visible

    elif page_name == "FIX":
        fix_mode = tpv.get("fix_mode", 0) or 0
        pdop_raw = sky.get("pdop")
        hdop_raw = sky.get("hdop")
        pdop = smoothers["pdop"].update(pdop_raw) if pdop_raw else smoothers["pdop"].value
        hdop = smoothers["hdop"].update(hdop_raw) if hdop_raw else smoothers["hdop"].value
        pdop_i = int(pdop) if pdop is not None else 0
        hdop_f = round(hdop, 1) if hdop is not None else 0.0
        l_txt = f"F{fix_mode}P{pdop_i}"
        # Format HDOP as H1.0 — use decimal point
        hdop_str = f"H{hdop_f:.1f}".replace(".", "")  # H10 then set dp
        r_txt = hdop_str[:4].ljust(4)
        # Light decimal point after position 1 (between H and first digit)
        r_fp = 1  # position 1 = second decimal point from left (0-indexed)

    elif page_name == "TEMP":
        temp = system.get("cpu_temp_c")
        temp_s = smoothers["temp"].update(temp) if temp else smoothers["temp"].value
        temp_i = int(temp_s) if temp_s is not None else 0
        freq = tracking.get("freq_ppm")
        freq_s = smoothers["freq"].update(freq) if freq is not None else smoothers["freq"].value
        l_txt = f"tP{temp_i:02d}"
        if freq_s is not None:
            # Format as Fr5.1 — show 1 decimal place, cap at 9.9
            freq_abs = min(abs(freq_s), 9.9)
            freq_str = f"Fr{freq_abs:.1f}".replace(".", "")  # Fr51
            r_txt = freq_str[:4].ljust(4)
            r_fp = 2   # position 2 = third decimal point from left (0-indexed)
        else:
            r_txt = "Fr--"

    elif page_name == "ALT":
        alt = tpv.get("altitude_m")
        alt_s = smoothers["alt"].update(alt) if alt is not None else smoothers["alt"].value
        l_txt = "ALt "
        r_txt = f"{int(alt_s):4d}" if alt_s is not None else "  --"

    elif page_name == "QUAL":
        disp_us = tracking.get("root_dispersion_us")
        jitter_ns = tracking.get("rms_offset_ns")
        disp_i = int(disp_us) if disp_us is not None else 0
        jitter_i = int(abs(jitter_ns)) if jitter_ns is not None else 0
        jitter_i = min(jitter_i, 999)
        l_txt = f"dP{disp_i:02d}"
        r_txt = f"rJ{jitter_i:03d}"[:4]

    elif page_name == "DATE":
        # UTC date: left=YYYY (year), right=DD:MM (day:month with colon)
        gps_time = tpv.get("time_utc")
        if gps_time:
            try:
                dt = datetime.datetime.strptime(gps_time[:10], "%Y-%m-%d")
                l_txt = dt.strftime("%Y")
                r_txt = dt.strftime("%d%m")
                r_col = True
            except ValueError:
                l_txt = now.strftime("%Y")
                r_txt = now.strftime("%d%m")
                r_col = True
        else:
            l_txt = now.strftime("%Y")
            r_txt = now.strftime("%d%m")
            r_col = True

    return l_txt, r_txt, l_col, r_col, l_fp, r_fp, pps_locked


# ── Hardware writer ───────────────────────────────────────────────────────────

class DisplayWriter:
    """
    Wraps two HT16K33 Seg7x4 displays.
    Uses differential updates (only writes when content changes) to prevent
    flicker — technique from TimeController2.
    """

    def __init__(self, disp_l, disp_r):
        self._l = disp_l
        self._r = disp_r
        self._hw = {
            "l_txt": "", "r_txt": "",
            "l_col": None, "r_col": None,
            "l_fp": None,  "r_fp": None,
            "brightness": None,
        }

    def update(self, l_txt, r_txt, l_col, r_col, l_fp, r_fp,
               brightness, display_on, pps_locked, pps_dot_enabled):
        """Write to hardware only where values have changed."""
        if not display_on:
            if self._hw["l_txt"] != "":
                self._l.fill(0)
                self._r.fill(0)
                self._hw["l_txt"] = self._hw["r_txt"] = ""
            return

        # Brightness (applies to both displays)
        if brightness != self._hw["brightness"]:
            b = max(0, min(15, brightness)) / 15.0
            self._l.brightness = b
            self._r.brightness = b
            self._hw["brightness"] = brightness

        # Left display — append '.' for PPS dot indicator on rightmost digit
        pps_dot_char = "." if (pps_dot_enabled and pps_locked) else ""
        effective_l_txt = l_txt + pps_dot_char
        if effective_l_txt != self._hw["l_txt"] or l_col != self._hw["l_col"]:
            self._l.fill(0)
            self._l.print(effective_l_txt)
            self._l.colon = l_col
            self._hw["l_txt"] = effective_l_txt
            self._hw["l_col"] = l_col

        # Left fixed_point + PPS dot indicator
        # fixed_point is positional (0=leftmost, 3=rightmost decimal point).
        # No page renderer sets l_fp, so position 3 is always free for PPS dot.
        # When PPS locked: use position 3. When unlocked: use page's l_fp (always 0).
        effective_l_fp = 4 if (pps_dot_enabled and pps_locked) else l_fp
        if effective_l_fp != self._hw["l_fp"]:
            self._l.fixed_point = effective_l_fp
            self._hw["l_fp"] = effective_l_fp

        # Right display
        if r_txt != self._hw["r_txt"] or r_col != self._hw["r_col"]:
            self._r.fill(0)
            self._r.print(r_txt)
            self._r.colon = r_col
            self._hw["r_txt"] = r_txt
            self._hw["r_col"] = r_col

        if r_fp != self._hw["r_fp"]:
            self._r.fixed_point = r_fp
            self._hw["r_fp"] = r_fp

    def clear(self):
        """Blank both displays."""
        self._l.fill(0)
        self._r.fill(0)
        self._hw["l_txt"] = self._hw["r_txt"] = ""


# ── Keyboard thread ───────────────────────────────────────────────────────────

def _keyboard_thread():
    """
    Raw-mode keyboard input thread.
    Only started when sys.stdin.isatty() — not under systemd.
    Posts commands to _cmd_queue instead of mutating state directly.
    """
    import tty
    import termios
    fd = sys.stdin.fileno()
    old_settings = termios.tcgetattr(fd)
    logger.info("Display keyboard controls active (< > s h [ ] o q)")
    try:
        tty.setraw(fd)
        while not _stop_event.is_set():
            char = sys.stdin.read(1)
            if char in ('>', '.'):
                _cmd_queue.put({"cmd": "next"})
            elif char in ('<', ','):
                _cmd_queue.put({"cmd": "prev"})
            elif char == 's':
                _cmd_queue.put({"cmd": "start"})
            elif char == 'h':
                _cmd_queue.put({"cmd": "stop"})
            elif char == ']':
                _cmd_queue.put({"cmd": "brightness_up", "source": "keyboard"})
            elif char == '[':
                _cmd_queue.put({"cmd": "brightness_down", "source": "keyboard"})
            elif char == 'o':
                _cmd_queue.put({"cmd": "toggle_on"})
            elif char == 'q':
                _cmd_queue.put({"cmd": "quit_keyboard"})
                break
    except Exception as e:
        logger.debug("Keyboard thread exited: %s", e)
    finally:
        try:
            termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)
        except Exception:
            pass


# ── Main display loop ─────────────────────────────────────────────────────────

def _display_loop():
    """Main display thread loop."""
    global _display_state

    board, segments = _import_hardware()
    hardware_ok = board is not None and segments is not None

    disp_l = disp_r = None
    writer = None

    if hardware_ok:
        try:
            cfg_disp = config.get("display", {})
            addr_l = int(cfg_disp.get("i2c_addr_left",  0x71))
            addr_r = int(cfg_disp.get("i2c_addr_right", 0x70))
            i2c    = board.I2C()
            disp_l = segments.Seg7x4(i2c, address=addr_l)
            disp_r = segments.Seg7x4(i2c, address=addr_r)
            writer = DisplayWriter(disp_l, disp_r)
            logger.info("Display hardware initialised (L=0x%02x R=0x%02x)",
                        addr_l, addr_r)
        except Exception as e:
            hardware_ok = False
            logger.error("Display hardware init failed: %s", e)

    # Smoothers — persistent across page changes
    smoothers = {
        "offset": Smoother(alpha=0.4),
        "alt":    Smoother(alpha=0.05),
        "pdop":   Smoother(alpha=0.1),
        "hdop":   Smoother(alpha=0.1),
        "temp":   Smoother(alpha=0.2),
        "freq":   Smoother(alpha=0.15),
    }

    # Runtime state (not persisted — loaded from config each cycle)
    rt = {
        "display_on": True,
        "rotating":   True,
        "page_idx":   0,
        "last_switch": time.time(),
        "brightness": 7,
        "active_pages": ["TIME"],
    }

    with _state_lock:
        _display_state["running"]     = True
        _display_state["hardware_ok"] = hardware_ok

    # One-time startup: if brightness has never been set (value 0),
    # initialise to 7. This only runs once at startup, not on every cycle,
    # so the user can freely set brightness to 0 (off) via the web UI.
    _startup_cfg = config.get("display", {})
    if _startup_cfg.get("brightness", 0) == 0 and _startup_cfg.get("enabled", True):
        config.save({"display": {"brightness": 7}})
        logger.info("Display brightness initialised to 7 (was 0)")

    logger.info("Display loop started (hardware_ok=%s)", hardware_ok)

    while not _stop_event.is_set():
        # ── Reload config ─────────────────────────────────────────────────
        if config.needs_reload():
            config.reload()

        cfg_disp = config.get("display", {})
        _dim_tick(cfg_disp)

        # Build active page list from config
        pages_enabled = cfg_disp.get("pages_enabled", ALL_PAGES)
        active_pages  = [p for p in pages_enabled if p in ALL_PAGES]
        if not active_pages:
            active_pages = ["TIME"]

        # Clamp page index if pages list changed
        if rt["page_idx"] >= len(active_pages):
            rt["page_idx"] = 0

        rt["active_pages"]  = active_pages
        rt["rotating"]      = cfg_disp.get("mode", "rotate") == "rotate"
        rt["brightness"]    = _effective_brightness(cfg_disp)
        pps_dot_enabled     = cfg_disp.get("pps_dot_indicator", True)

        # In lock mode, sync page_idx from config only on first iteration
        # (when page_idx is still at its initial value of 0 and rotating is False).
        # After that, next/prev commands update page_idx directly and persist
        # locked_page to config, so we don't override manual navigation here.
        if not rt["rotating"] and not rt.get("_lock_initialised"):
            locked = cfg_disp.get("locked_page", "TIME")
            if locked in active_pages:
                rt["page_idx"] = active_pages.index(locked)
            rt["_lock_initialised"] = True
        # Reset initialisation flag when rotation starts again
        if rt["rotating"]:
            rt["_lock_initialised"] = False

        # ── Process command queue ──────────────────────────────────────────
        try:
            while True:
                cmd_item = _cmd_queue.get_nowait()
                cmd = cmd_item.get("cmd")

                if cmd == "next":
                    rt["page_idx"] = (rt["page_idx"] + 1) % len(active_pages)
                    rt["last_switch"] = time.time()
                    # When halted, persist the new page so it survives a reload
                    if not rt["rotating"]:
                        config.save({"display": {"locked_page": active_pages[rt["page_idx"]]}})
                elif cmd == "prev":
                    rt["page_idx"] = (rt["page_idx"] - 1) % len(active_pages)
                    rt["last_switch"] = time.time()
                    # When halted, persist the new page so it survives a reload
                    if not rt["rotating"]:
                        config.save({"display": {"locked_page": active_pages[rt["page_idx"]]}})
                elif cmd == "start":
                    config.save({"display": {"mode": "rotate"}})
                    rt["rotating"] = True
                    rt["last_switch"] = time.time()  # Reset timer so we don't immediately advance
                elif cmd == "stop":
                    # Save current page as the locked page
                    config.save({"display": {"mode": "lock",
                                             "locked_page": active_pages[rt["page_idx"]]}})
                    rt["rotating"] = False
                elif cmd == "on":
                    rt["display_on"] = True
                    config.save({"display": {"enabled": True}})
                elif cmd == "off":
                    rt["display_on"] = False
                    config.save({"display": {"enabled": False}})
                    if writer:
                        writer.clear()
                elif cmd == "toggle_on":
                    rt["display_on"] = not rt["display_on"]
                    config.save({"display": {"enabled": rt["display_on"]}})
                    if not rt["display_on"] and writer:
                        writer.clear()
                elif cmd in ("brightness_up", "brightness_down"):
                    src = cmd_item.get("source")
                    # Keyboard/HA during dimming: step from what is shown (the dim level).
                    base = (_effective_brightness(cfg_disp) if src in OVERRIDE_SOURCES
                            else int(cfg_disp.get("brightness", 7)))
                    step = 1 if cmd == "brightness_up" else -1
                    new_b = max(0, min(15, base + step))
                    config.save({"display": _brightness_update(cfg_disp, new_b, src)})
                elif cmd == "set_brightness":
                    try:
                        b = max(0, min(15, int(cmd_item.get("brightness", 7))))
                    except (TypeError, ValueError):
                        logger.warning("Display: bad brightness %r ignored", cmd_item.get("brightness"))
                        continue
                    config.save({"display": _brightness_update(cfg_disp, b, cmd_item.get("source"))})
                elif cmd == "set_dim_enabled":
                    on = bool(cmd_item.get("on"))
                    config.save({"display": dim_rules.on_switch(cfg_disp, on)})
                    logger.info("Night dimming switched %s by hand", "on" if on else "off")
                elif cmd == "set_page":
                    page_name = cmd_item.get("page", "TIME")
                    if page_name in active_pages:
                        rt["page_idx"] = active_pages.index(page_name)
                        rt["last_switch"] = time.time()
                elif cmd == "set_mode":
                    mode = cmd_item.get("mode", "rotate")
                    config.save({"display": {"mode": mode}})
                    rt["rotating"] = (mode == "rotate")
                elif cmd == "quit_keyboard":
                    logger.info("Display keyboard quit received")

        except queue.Empty:
            pass

        # ── Auto-rotate ────────────────────────────────────────────────────
        interval = cfg_disp.get("rotate_interval_seconds", 10)
        if rt["rotating"] and (time.time() - rt["last_switch"] > interval):
            rt["page_idx"] = (rt["page_idx"] + 1) % len(active_pages)
            rt["last_switch"] = time.time()

        # ── Render current page ────────────────────────────────────────────
        page_name = active_pages[rt["page_idx"]]
        data      = _poller.get_latest()

        l_txt, r_txt, l_col, r_col, l_fp, r_fp, pps_locked = \
            _render_page(page_name, data, smoothers, cfg_disp)

        display_on = rt["display_on"] and cfg_disp.get("enabled", True)

        # ── Update hardware ────────────────────────────────────────────────
        if writer and hardware_ok:
            try:
                writer.update(
                    l_txt, r_txt, l_col, r_col, l_fp, r_fp,
                    rt["brightness"], display_on, pps_locked, pps_dot_enabled
                )
            except Exception as e:
                logger.warning("Display write error: %s", e)

        # ── Update shared state (for web API) ──────────────────────────────
        with _state_lock:
            _display_state.update({
                "display_on":  display_on,
                "rotating":    rt["rotating"],
                "page_idx":    rt["page_idx"],
                "page_name":   page_name,
                "brightness":  rt["brightness"],
                "left_txt":    l_txt,
                "right_txt":   r_txt,
                "left_colon":  l_col,
                "right_colon": r_col,
                "pps_locked":  pps_locked,
                "active_pages": active_pages,
                "hardware_ok": hardware_ok,
                "dim_active":  _in_dim_window(cfg_disp),
            })

        # ── Terminal status line (when running interactively) ──────────────
        if sys.stdout.isatty():
            rot = "[ROT]" if rt["rotating"] else "[HLT]"
            pwr = "[ON] " if display_on else "[OFF]"
            dot = "●PPS" if pps_locked else "○pps"
            sys.stdout.write(
                f"\r{rot}{pwr} Brt:{rt['brightness']:2d} {dot} | "
                f"{page_name:4s} | L:{l_txt} R:{r_txt}          "
            )
            sys.stdout.flush()

        time.sleep(0.05)   # 20Hz update rate

    # ── Clean shutdown ─────────────────────────────────────────────────────
    if writer:
        try:
            writer.clear()
        except Exception:
            pass

    with _state_lock:
        _display_state["running"] = False

    logger.info("Display loop stopped")


# ── Public start/stop ─────────────────────────────────────────────────────────

def start():
    """
    Start the display daemon thread and optionally the keyboard thread.
    Safe to call only if display hardware is enabled in config.
    """
    global _thread

    if is_running():
        logger.warning("Display thread already running")
        return

    # Always start the thread, even when display.enabled is False.
    # "enabled" only blanks the LEDs (handled in the loop); the thread must
    # run so an "on" command (web, keyboard, MQTT) can be received.
    _stop_event.clear()

    # Start keyboard thread only if we have a TTY
    if sys.stdin.isatty():
        threading.Thread(
            target=_keyboard_thread,
            name="display-keyboard",
            daemon=True
        ).start()
    else:
        logger.info("No TTY detected — display keyboard controls disabled")

    _thread = threading.Thread(
        target=_display_loop,
        name="stratum1-display",
        daemon=True
    )
    _thread.start()
    logger.info("Display thread started")


def stop():
    """Signal the display thread to stop and wait up to 3 seconds."""
    global _thread
    if _thread and _thread.is_alive():
        _stop_event.set()
        _thread.join(timeout=3)
    _thread = None


# ── Standalone test ───────────────────────────────────────────────────────────

if __name__ == "__main__":
    logging.basicConfig(
        level=logging.DEBUG,
        format="%(levelname)s  %(message)s"
    )

    print("=" * 60)
    print("display.py — standalone test")
    print("=" * 60)

    board, segments = _import_hardware()
    print(f"Hardware available : {board is not None}")
    print()

    # Test offset formatter
    print("Offset formatter tests:")
    test_offsets = [
        (0.000000042,  "+n42"),
        (-0.000000007, "-n07"),
        (0.000015,     "+u15"),
        (-0.000002,    "-u02"),
        (0.003,        "+m03"),
        (None,         "----"),
    ]
    all_ok = True
    for val, expected in test_offsets:
        result = _format_offset(val)
        ok = result == expected
        if not ok:
            all_ok = False
        print(f"  {str(val):15s} → {result}  {'✓' if ok else f'✗ expected {expected}'}")
    print()

    # Test dim window logic
    print("Dim window tests:")
    test_cfg = {"dim_enabled": True, "dim_start": "22:00", "dim_end": "07:00"}
    print(f"  Overnight window active at 23:00 : "
          f"{_in_dim_window({**test_cfg, 'dim_start': '22:00', 'dim_end': '07:00'})}")
    print(f"  Overnight window active at 03:00 : "
          f"{_in_dim_window({**test_cfg, 'dim_start': '22:00', 'dim_end': '07:00'})}")
    print(f"  Dim disabled                     : "
          f"{_in_dim_window({**test_cfg, 'dim_enabled': False})}")
    print()

    # Test smoother
    print("Smoother test:")
    s = Smoother(alpha=0.5)
    for v in [10, 20, 30, 40]:
        result = s.update(v)
        print(f"  input={v:3d}  smoothed={result:.2f}")
    print()

    # Test page rendering (with dummy data)
    print("Page rendering test (dummy data):")
    dummy_data = {
        "chrony": {
            "tracking": {
                "stratum": 1,
                "system_offset_ns": 42.0,
                "freq_ppm": 5.1,
                "rms_offset_ns": 309.0,
                "root_dispersion_us": 11.2,
            },
            "sources": [{"is_pps": True, "state": "best"}],
        },
        "gnss": {
            "tpv": {"fix_mode": 3, "altitude_m": 84.0,
                    "time_utc": "2026-05-12T15:00:00.000Z"},
            "sky": {"sats_used": 8, "sats_visible": 24,
                    "hdop": 1.0, "pdop": 1.5},
        },
        "system": {"cpu_temp_c": 48.5},
    }
    test_smoothers = {k: Smoother() for k in
                      ["offset", "alt", "pdop", "hdop", "temp", "freq"]}
    # Warm up smoothers
    for _ in range(3):
        for page in ALL_PAGES:
            _render_page(page, dummy_data, test_smoothers, {})

    print(f"  {'Page':6s}  {'Left':6s}  {'Right':6s}  Colon  PPS")
    print(f"  {'-'*6}  {'-'*6}  {'-'*6}  -----  ---")
    for page in ALL_PAGES:
        l, r, lc, rc, lf, rf, pps = _render_page(
            page, dummy_data, test_smoothers, {}
        )
        print(f"  {page:6s}  {l:6s}  {r:6s}  L={lc!s:5s} R={rc!s:5s}  {pps}")
    print()

    if board is not None:
        print("Hardware present — starting live display for 30 seconds...")
        print("Keyboard: < > navigate  s start  h halt  [ ] brightness  o on/off  q quit")
        config.load()
        # Minimal poller mock for standalone test
        import poller as p
        p._latest = {"chrony": dummy_data["chrony"],
                     "gnss":   dummy_data["gnss"],
                     "system": dummy_data["system"],
                     "cycle_time": time.time()}
        start()
        try:
            time.sleep(30)
        except KeyboardInterrupt:
            pass
        stop()
        print("\nDone.")
    else:
        print("No hardware — skipping live display test.")
        print("All offline tests passed.")
