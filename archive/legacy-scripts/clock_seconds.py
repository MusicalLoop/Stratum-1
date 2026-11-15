import time
import board
import datetime
import pytz
from adafruit_ht16k33 import segments

# --- CONFIGURATION ---
I2C_ADDRESS = 0x70
london_tz = pytz.timezone("Europe/London")

# --- INITIALISATION ---
i2c = board.I2C()
display = segments.Seg7x4(i2c, address=I2C_ADDRESS)

print("Starting Seconds:Minutes clock (Press Ctrl+C to stop)")

try:
    while True:
        # 1. Get current time in London
        now = datetime.datetime.now(london_tz)
        
        # 2. Format as SSMM (Seconds in first two digits, Minutes in last two)
        ss_mm = now.strftime("%S%M")
        
        # 3. Update Display
        display.fill(0)
        display.print(ss_mm)
        display.colon = True  # Keep the colon on
        
        # 4. Console Output for verification
        print(f"Current Display: {ss_mm[0:2]}:{ss_mm[2:4]}", end="\r")
        
        # Short sleep for smooth updates
        time.sleep(0.1)

except KeyboardInterrupt:
    display.fill(0)
    print("\nClock stopped.")

