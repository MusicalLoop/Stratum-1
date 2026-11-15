import time, board, subprocess, datetime, pytz, sys, threading
from gps import gps, WATCH_ENABLE
from adafruit_ht16k33 import segments

# --- CONFIG ---
ROTATION_TIME = 10 
I2C_ADDR_L = 0x70
I2C_ADDR_R = 0x71

# --- INIT ---
i2c = board.I2C()
disp_l = segments.Seg7x4(i2c, address=I2C_ADDR_L)
disp_r = segments.Seg7x4(i2c, address=I2C_ADDR_R)
session = gps(mode=WATCH_ENABLE)
london_tz = pytz.timezone("Europe/London")

# Shared State
state = {
    "page": 0, 
    "last_switch": time.time(), 
    "rotating": ROTATION_TIME > 0,
    "running": True,
    "brightness": 7,      # Default mid-range (0-15)
    "display_on": True    # Toggle for LED hardware
}

PAGES = ["TIME", "SYNC", "GPS_STATS", "ALTITUDE"]

def input_thread():
    """Background thread to catch keys instantly without Enter."""
    import tty, termios
    fd = sys.stdin.fileno()
    old_settings = termios.tcgetattr(fd)
    try:
        tty.setraw(sys.stdin.fileno())
        while state["running"]:
            char = sys.stdin.read(1)
            # Navigation & Logic
            if char == 'q': state["running"] = False
            elif char in ('>', '.'): 
                state["page"] = (state["page"] + 1) % len(PAGES)
                state["last_switch"] = time.time()
            elif char in ('<', ','):
                state["page"] = (state["page"] - 1) % len(PAGES)
                state["last_switch"] = time.time()
            elif char == 's': state["rotating"] = True
            elif char == 'h': state["rotating"] = False
            
            # Brightness & Power
            elif char == 'o': 
                state["display_on"] = not state["display_on"]
                if not state["display_on"]:
                    disp_l.fill(0); disp_r.fill(0)
            elif char == ']':
                state["brightness"] = min(15, state["brightness"] + 1)
                disp_l.brightness = state["brightness"] / 15
                disp_r.brightness = state["brightness"] / 15
            elif char == '[':
                state["brightness"] = max(0, state["brightness"] - 1)
                disp_l.brightness = state["brightness"] / 15
                disp_r.brightness = state["brightness"] / 15
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)

def get_data():
    metrics = {"st": 0, "off": 0.0, "sats": (0,0), "alt": 0.0, "fix": 0, "pdop": 0.0}
    try:
        # Chrony fetch
        res = subprocess.check_output(["chronyc", "-c", "tracking"], timeout=0.5).decode().split(',')
        metrics["st"] = int(res[2])
        metrics["off"] = float(res[4])
        
        # GPSD non-blocking fetch
        if session.waiting(0.1):
            report = session.next()
            if report['class'] == 'TPV':
                metrics["alt"] = report.get('alt', 0.0)
                metrics["fix"] = report.get('mode', 0)
            if report['class'] == 'SKY':
                sats = report.get('satellites', [])
                metrics["sats"] = (len([s for s in sats if s.get('used')]), len(sats))
                metrics["pdop"] = report.get('pdop', 0.0)
    except: pass
    return metrics

def format_offset(offset_sec):
    sign = "+" if offset_sec >= 0 else "-"
    abs_off = abs(offset_sec)
    if abs_off < 1e-6: # Nano
        return f"{sign}n{int(abs_off * 1e9):02}"
    elif abs_off < 1e-3: # Micro
        return f"{sign}u{int(abs_off * 1e6):02}"
    else: # Milli
        return f"{sign}m{int(abs_off * 1e3):02}"

def update_display():
    data = get_data()
    now = datetime.datetime.now(london_tz)
    p = PAGES[state["page"]]
    status_msg = ""

    # Prepare strings based on page
    if p == "TIME":
        l_text, r_text = now.strftime("%H%M"), now.strftime("%S%f")[:4]
        l_col, r_col = True, True
        status_msg = f"Clock | {now.strftime('%H:%M:%S')}"
    elif p == "SYNC":
        l_text, r_text = f"St {data['st']}", format_offset(data['off'])
        l_col, r_col = False, False
        status_msg = f"Sync | St: {data['st']} | Off: {data['off']:.9f}"
    elif p == "GPS_STATS":
        l_text, r_text = f"F{data['fix']}P{int(data['pdop'])}", f"{data['sats'][0]:02}{data['sats'][1]:02}"
        l_col, r_col = False, False
        status_msg = f"GPS | Fix: {data['fix']} | Sats: {data['sats'][0]}/{data['sats'][1]}"
    elif p == "ALTITUDE":
        l_text, r_text = "ALt ", f"{int(data['alt']):4}"
        l_col, r_col = False, False
        status_msg = f"Pos | Alt: {data['alt']}m"

    # Update Hardware if ON
    if state["display_on"]:
        disp_l.fill(0); disp_r.fill(0)
        disp_l.print(l_text); disp_l.colon = l_col
        disp_r.print(r_text); disp_r.colon = r_col
    
    # Terminal Feedback (always active)
    rot_flag = "[ROT]" if state["rotating"] else "[HLT]"
    pwr_flag = "[ON]" if state["display_on"] else "[OFF]"
    sys.stdout.write(f"\r{rot_flag}{pwr_flag} Brt:{state['brightness']} | {status_msg}          ")
    sys.stdout.flush()

# Set initial brightness
disp_l.brightness = state["brightness"] / 15
disp_r.brightness = state["brightness"] / 15

# Start keyboard thread
threading.Thread(target=input_thread, daemon=True).start()

print("GPS/Chrony Console v2.0 - Keyboard Responsive")
print("Nav: [<][>]  Rotate: [s]tart/[h]alt  Brightness: [[][]]  Power: [o]n/off  Quit: [q]\n")

try:
    while state["running"]:
        update_display()
        
        if state["rotating"] and (time.time() - state["last_switch"] > ROTATION_TIME):
            state["page"] = (state["page"] + 1) % len(PAGES)
            state["last_switch"] = time.time()
        
        time.sleep(0.05) 

except KeyboardInterrupt:
    pass
finally:
    state["running"] = False
    disp_l.fill(0); disp_r.fill(0)
    print("\n\nSession ended.")

