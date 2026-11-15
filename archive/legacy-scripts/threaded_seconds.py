import time
import board
import datetime
import threading
from adafruit_ht16k33 import segments

# --- CONFIG ---
I2C_ADDRESS = 0x70
# We will display SS:hh (Seconds : hundredths)
refresh_rate = 0.02 # 50 times per second

i2c = board.I2C()
display = segments.Seg7x4(i2c, address=I2C_ADDRESS)

def led_worker():
    """Dedicated thread to keep the display ticking smoothly."""
    while True:
        now = datetime.datetime.now()
        
        # Get Seconds and Hundredths of a second
        ss = now.strftime("%S")
        hundredths = f"{now.microsecond // 10000:02d}"
        
        # Combine to 4 digits: [SS][hh]
        to_display = ss + hundredths
        
        display.fill(0)
        display.print(to_display)
        display.colon = True
        
        time.sleep(refresh_rate)

# Start the display thread in the background
t = threading.Thread(target=led_worker, daemon=True)
t.start()

# Main loop is now free to do heavy lifting without freezing the clock
try:
    while True:
        # Put your slow GPS / Chrony code here
        # The clock above will keep ticking even while this loop waits
        time.sleep(1) 
except KeyboardInterrupt:
    display.fill(0)

