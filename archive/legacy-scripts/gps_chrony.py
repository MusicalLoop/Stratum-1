import subprocess
import time
import board
import datetime
import pytz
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

def get_chrony_metrics():
    """Parses chronyc -c tracking for machine-readable stats."""
    try:
        # Output format: ref_id,ref_ip,stratum,ref_time,system_offset,last_offset,rms_offset...
        res = subprocess.check_output(["chronyc", "-c", "tracking"]).decode().split(',')
        return {
            "stratum": int(res[2]),
            "offset_us": float(res[4]) * 1000000, # Convert seconds to microseconds
            "rms_us": float(res[9]) * 1000000     # Convert seconds to microseconds
        }
    except Exception as e:
        print(f"Chrony Error: {e}")
        return {"stratum": 0, "offset_us": 0, "rms_us": 0}

def update_display(value, label, colon=False, decimal=None):
    #print(f"{label}: {value}") # Print to screen as requested
    print(f"{label}: {value}", end="\r") # Print to screen as requested
    display.fill(0)
    display.print(value)
    display.colon = colon
    display.fixed_point = decimal if decimal is not None else 0

try:
    print("Starting London GPS & Chrony Monitor...")
    local_time_str, local_date_str = "0000", "0000"
    sats_used, sats_view = 0, 0

    while True:
        # 1. Update Data from GPSD
        report = session.next()
        if report['class'] == 'TPV' and hasattr(report, 'time'):
            utc_dt = datetime.datetime.strptime(report.time, "%Y-%m-%dT%H:%M:%S.%fZ")
            london_dt = pytz.utc.localize(utc_dt).astimezone(london_tz)
            local_date_str, local_time_str = london_dt.strftime("%d%m"), london_dt.strftime("%H%M")
        if report['class'] == 'SKY':
            sats = report.get('satellites', [])
            sats_view, sats_used = len(sats), len([s for s in sats if s.get('used')])

        # 2. Update Data from Chrony
        stats = get_chrony_metrics()

        # 3. Rotate Display (Includes Printing to Screen)
        if local_time_str != "0000":
            update_display(local_date_str, "Date", decimal=2)
            time.sleep(ROTATION_TIME)

            update_display(local_time_str, "Time", colon=True)
            time.sleep(ROTATION_TIME)

            update_display(sats_used, "Sats Used")
            time.sleep(ROTATION_TIME)

            update_display(stats['stratum'], "Stratum")
            time.sleep(ROTATION_TIME)

            # Displaying Offset in Microseconds (label it 'OFF' on screen)
            update_display(int(stats['offset_us']), "Offset (us)")
            time.sleep(ROTATION_TIME)

except KeyboardInterrupt:
    display.fill(0)
    print("\nMonitor Stopped.")

