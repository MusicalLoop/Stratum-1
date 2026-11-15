"""
GPS & CHRONY STRATUM-1 MONITOR (DUAL HT16K33) - HEMISPHERE VERSION
===================================================================

COORDINATE REPRESENTATION:
- North: 'n' | South: 'S' | East: 'E' | West: 'U'
- Note: 'U' is used for West as 'W' cannot be formed on 7-segment LEDs.
- Precision is adjusted to 7 numerical digits to accommodate hemisphere letters.

CONTROLS:
  [>] / [<] : Change Page        [o] : Toggle Display On/Off
  [[] / []] : Brightness -/+     [s] : Start Rotation
  [h]       : Halt Rotation      [q] : Quit
"""

import time, board, subprocess, datetime, pytz, sys, threading
from gps import gps, WATCH_ENABLE
from adafruit_ht16k33 import segments

# --- CONFIGURATION ---
I2C_ADDR_L, I2C_ADDR_R = 0x71, 0x70
ROTATION_TIME = 10
TIMEZONE = "Europe/London"

class Smoother:
    def __init__(self, alpha=0.3):
        self.alpha, self.value = alpha, None
    def update(self, new_val):
        if new_val is None: return self.value
        self.value = (self.alpha * new_val) + (1 - self.alpha) * (self.value if self.value is not None else new_val)
        return self.value

# --- INITIALISATION ---
i2c = board.I2C()
disp_l = segments.Seg7x4(i2c, address=I2C_ADDR_L)
disp_r = segments.Seg7x4(i2c, address=I2C_ADDR_R)
session = gps(mode=WATCH_ENABLE)
london_tz = pytz.timezone(TIMEZONE)

# Smoothers
alt_smooth = Smoother(alpha=0.05)
pdop_smooth = Smoother(alpha=0.1)
off_smooth = Smoother(alpha=0.4)

# Hardware Tracking (Flicker Prevention)
hw_state = {"l_txt": "", "r_txt": "", "l_col": False, "r_col": False, "l_fp": 0, "r_fp": 0}

state = {
    "page": 0, "last_switch": time.time(), "rotating": True, "running": True,
    "brightness": 7, "display_on": True,
    "cached_data": {"st": 0, "off": 0.0, "sats": (0,0), "alt": 0, "fix": 0, "pdop": 0, "lat": 0.0, "lon": 0.0},
    "last_fetch": 0
}

PAGES = ["TIME", "SYNC", "GPS_STATS", "ALTITUDE", "LAT_FULL", "LON_FULL", "LL_COMB"]

def input_thread():
    import tty, termios
    fd = sys.stdin.fileno()
    old_settings = termios.tcgetattr(fd)
    try:
        tty.setraw(sys.stdin.fileno())
        while state["running"]:
            char = sys.stdin.read(1)
            if char == 'q': state["running"] = False
            elif char in ('>', '.'): 
                state["page"] = (state["page"] + 1) % len(PAGES)
                state["last_switch"] = time.time()
            elif char in ('<', ','):
                state["page"] = (state["page"] - 1) % len(PAGES)
                state["last_switch"] = time.time()
            elif char == 's': state["rotating"] = True
            elif char == 'h': state["rotating"] = False
            elif char == 'o': 
                state["display_on"] = not state["display_on"]
                if not state["display_on"]:
                    disp_l.fill(0); disp_r.fill(0)
                    hw_state["l_txt"] = hw_state["r_txt"] = ""
            elif char == ']':
                state["brightness"] = min(15, state["brightness"] + 1)
                disp_l.brightness = disp_r.brightness = state["brightness"] / 15
            elif char == '[':
                state["brightness"] = max(0, state["brightness"] - 1)
                disp_l.brightness = disp_r.brightness = state["brightness"] / 15
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)

def get_data():
    if time.time() - state["last_fetch"] < 1.0:
        return state["cached_data"]
    
    metrics = state["cached_data"]
    try:
        res = subprocess.check_output(["chronyc", "-c", "tracking"], timeout=0.2).decode().split(',')
        metrics["st"] = int(res[2])
        metrics["off"] = off_smooth.update(float(res[4]))
        
        if session.waiting(0.05):
            report = session.next()
            if report['class'] == 'TPV':
                metrics["alt"] = alt_smooth.update(report.get('alt', 0.0))
                metrics["fix"] = report.get('mode', 0)
                metrics["lat"] = report.get('lat', 0.0)
                metrics["lon"] = report.get('lon', 0.0)
            if report['class'] == 'SKY':
                sats = report.get('satellites', [])
                metrics["sats"] = (len([s for s in sats if s.get('used')]), len(sats))
                metrics["pdop"] = pdop_smooth.update(report.get('pdop', 0.0))
    except Exception: pass
    state["cached_data"] = metrics
    state["last_fetch"] = time.time()
    return metrics

def format_offset(off_sec):
    abs_off = abs(off_sec)
    sign = "+" if off_sec >= 0 else "-"
    if abs_off < 1e-6: return f"{sign}n{int(abs_off*1e9):02}"
    if abs_off < 1e-3: return f"{sign}u{int(abs_off*1e6):02}"
    return f"{sign}m{int(abs_off*1e3):02}"

def update_display():
    data = get_data()
    now = datetime.datetime.now(london_tz)
    p = PAGES[state["page"]]
    
    l_txt, r_txt, l_col, r_col, l_fp, r_fp = "", "", False, False, 0, 0
    log_msg = ""

    if p == "TIME":
        l_txt, r_txt = now.strftime("%H%M"), now.strftime("%S%f")[:4]
        l_col, r_col = True, True
        log_msg = f"Clock | {now.strftime('%H:%M:%S')}"

    elif p == "SYNC":
        l_txt, r_txt = f"St {data['st']}", format_offset(data['off'])
        log_msg = f"Sync | St: {data['st']} | Off: {data['off']:.9f}s"

    elif p == "GPS_STATS":
        l_txt, r_txt = f"F{data['fix']}P{int(data['pdop'])}", f"{data['sats'][0]:02}{data['sats'][1]:02}"
        log_msg = f"GPS | Fix: {data['fix']} | PDOP: {data['pdop']:.2f}"

    elif p == "ALTITUDE":
        l_txt, r_txt = "ALt ", f"{int(data['alt']):4}"
        log_msg = f"Pos | Alt: {data['alt']:.1f}m"

    elif p == "LAT_FULL":
        val = data['lat']
        hemi = "n" if val >= 0 else "S"
        full_str = f"{abs(val):07.4f}".replace(".", "")
        l_txt, r_txt = hemi + full_str[:3], full_str[3:7]
        l_fp, log_msg = 3, f"Lat: {val:.7f}"

    elif p == "LON_FULL":
        val = data['lon']
        hemi = "E" if val >= 0 else "U" # 'U' for West
        full_str = f"{abs(val):08.4f}".replace(".", "")
        l_txt, r_txt = hemi + full_str[:3], full_str[3:7]
        l_fp, log_msg = 4 if abs(val) >= 100 else 3, f"Lon: {val:.7f}"

    elif p == "LL_COMB":
        l_h = "n" if data['lat'] >= 0 else "S"
        r_h = "E" if data['lon'] >= 0 else "U"
        l_txt = l_h + f"{abs(data['lat']):04.1f}".replace(".","")[:3]
        r_txt = r_h + f"{abs(data['lon']):04.1f}".replace(".","")[:3]
        l_fp, r_fp, log_msg = 3, 3, f"L/L: {data['lat']:.2f}, {data['lon']:.2f}"

    # DIFFERENTIAL HARDWARE UPDATE
    if state["display_on"]:
        if l_txt != hw_state["l_txt"] or l_col != hw_state["l_col"] or l_fp != hw_state["l_fp"]:
            disp_l.print(l_txt); disp_l.colon = l_col; disp_l.fixed_point = l_fp
            hw_state.update({"l_txt": l_txt, "l_col": l_col, "l_fp": l_fp})
        if r_txt != hw_state["r_txt"] or r_col != hw_state["r_col"] or r_fp != hw_state["r_fp"]:
            disp_r.print(r_txt); disp_r.colon = r_col; disp_r.fixed_point = r_fp
            hw_state.update({"r_txt": r_txt, "r_col": r_col, "r_fp": r_fp})
    
    rot_st = "[ROT]" if state["rotating"] else "[HLT]"
    pwr_st = "[ON]" if state["display_on"] else "[OFF]"
    sys.stdout.write(f"\r{rot_st}{pwr_st} Brt:{state['brightness']} | {log_msg}          ")
    sys.stdout.flush()

# Execution
disp_l.brightness = disp_r.brightness = state["brightness"] / 15
threading.Thread(target=input_thread, daemon=True).start()

try:
    while state["running"]:
        update_display()
        if state["rotating"] and (time.time() - state["last_switch"] > ROTATION_TIME):
            state["page"] = (state["page"] + 1) % len(PAGES)
            state["last_switch"] = time.time()
        time.sleep(0.01) 
except KeyboardInterrupt: pass
finally:
    state["running"] = False
    disp_l.fill(0); disp_r.fill(0)
    print("\n\nSession Terminated.")

