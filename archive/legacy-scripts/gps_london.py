import time
import board
import datetime
import pytz  # You might need to pip install pytz
from gps import gps, WATCH_ENABLE
from adafruit_ht16k33 import segments

# --- PARAMETERS ---
ROTATION_TIME = 10 
I2C_ADDRESS = 0x70

# --- INITIALIZATION ---
i2c = board.I2C()
display = segments.Seg7x4(i2c, address=I2C_ADDRESS)
session = gps(mode=WATCH_ENABLE)
london_tz = pytz.timezone("Europe/London")

def update_display(value, colon=False, decimal=None):
    display.fill(0)
    display.print(value)
    display.colon = colon
    display.fixed_point = decimal if decimal is not None else 0

try:
    print("Starting London GPS Monitor...")
    sats_used = 0
    sats_view = 0
    local_time_str = "0000"
    local_date_str = "0000"

    while True:
        report = session.next()
        
        # 1. Handle Time/Date and Convert to London Local Time
        if report['class'] == 'TPV' and hasattr(report, 'time'):
            # Parse UTC string from GPS
            utc_dt = datetime.datetime.strptime(report.time, "%Y-%m-%dT%H:%M:%S.%fZ")
            utc_dt = pytz.utc.localize(utc_dt)
            
            # Convert to London (Handles GMT/BST automatically)
            london_dt = utc_dt.astimezone(london_tz)
            
            local_date_str = london_dt.strftime("%d%m") # DDMM for UK format
            local_time_str = london_dt.strftime("%H%M") # HHMM

        # 2. Handle Satellites
        if report['class'] == 'SKY':
            sat_list = report.get('satellites', [])
            sats_view = len(sat_list)
            sats_used = len([s for s in sat_list if s.get('used')])

        # 3. Rotate Display
        if local_time_str != "0000":
            # Show Date (DD.MM)
            update_display(local_date_str, decimal=2)
            time.sleep(ROTATION_TIME)

            # Show Time (HH:MM)
            update_display(local_time_str, colon=True)
            time.sleep(ROTATION_TIME)

            # Show Sats Used
            update_display(sats_used)
            time.sleep(ROTATION_TIME)

            # Show Sats View
            update_display(sats_view)
            time.sleep(ROTATION_TIME)

except KeyboardInterrupt:
    display.fill(0)
    print("\nShutting down.")

