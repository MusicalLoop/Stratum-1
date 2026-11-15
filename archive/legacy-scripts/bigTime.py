import time
import board
import datetime
from adafruit_ht16k33 import segments

# --- INITIALIZATION ---
i2c = board.I2C()
# Left display (0x70) shows HH:MM
disp_time = segments.Seg7x4(i2c, address=0x71)
# Right display (0x71) shows SS:nn
disp_secs = segments.Seg7x4(i2c, address=0x70)

print("Displaying HH:MM:SS:nn... Press Ctrl+C to stop.")

try:
    while True:
        # Get current time with microsecond precision
        now = datetime.datetime.now()
        
        # Format strings
        hhmm = now.strftime("%H%M")
        ssnn = now.strftime("%S%f")[:4] # Takes SS and first 2 digits of microseconds
        
        # Update Left Display (HH:MM)
        disp_time.print(hhmm)
        disp_time.colon = True
        
        # Update Right Display (SS:nn)
        disp_secs.print(ssnn)
        disp_secs.colon = True
        
        # Small sleep to prevent CPU pegging while keeping hundredths fluid
        time.sleep(0.01)

except KeyboardInterrupt:
    disp_time.fill(0)
    disp_secs.fill(0)
    print("\nDisplay Off.")

