import time
import board
from gps import gps, WATCH_ENABLE
from adafruit_ht16k33 import segments

# --- PARAMETERS ---
ROTATION_TIME = 10 
I2C_ADDRESS = 0x70

# --- INITIALIZATION ---
i2c = board.I2C()
display = segments.Seg7x4(i2c, address=I2C_ADDRESS)
session = gps(mode=WATCH_ENABLE)

def update_display(value, colon=False, decimal=None):
    display.fill(0)
    display.print(value)
    display.colon = colon
    display.fixed_point = decimal if decimal is not None else 0

try:
    sats_used = 0
    sats_view = 0
    gps_time = "0000"
    gps_date = "0000"

    print("Waiting for data from gpsd...")

    while True:
        # Check for new data
        report = session.next()
        
        # 1. Capture Time and Date (from TPV class)
        if report['class'] == 'TPV':
            if hasattr(report, 'time'):
                t_str = report.time # Format: 2026-05-06T21:40:01.000Z
                gps_date = t_str[5:7] + t_str[8:10]   # MMDD
                gps_time = t_str[11:13] + t_str[14:16] # HHMM

        # 2. Capture Satellites (from SKY class)
        if report['class'] == 'SKY':
            sat_list = report.get('satellites', [])
            sats_view = len(sat_list)
            sats_used = len([s for s in sat_list if s.get('used')])

        # 3. Rotation Logic (Only starts once we have at least one valid report)
        if gps_date != "0000":
            print(f"--- Updating Display (Date: {gps_date}, Time: {gps_time}, Used: {sats_used}, View: {sats_view}) ---")
            
            update_display(gps_date, decimal=2)
            time.sleep(ROTATION_TIME)

            update_display(gps_time, colon=True)
            time.sleep(ROTATION_TIME)

            update_display(sats_used)
            time.sleep(ROTATION_TIME)

            update_display(sats_view)
            time.sleep(ROTATION_TIME)

except KeyboardInterrupt:
    display.fill(0)
    print("\nScript stopped by user.")
except Exception as e:
    print(f"Error: {e}")

