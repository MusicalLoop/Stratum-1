import board
from adafruit_ht16k33 import segments

# Initialize I2C and the display
i2c = board.I2C()
display = segments.Seg7x4(i2c, address=0x70)

# 1. Clear everything
display.fill(0)

# 2. Show a number
print("Showing 1234...")
display.print(1234)

# 3. Toggle the colon (useful for clocks)
import time
for _ in range(4):
    display.colon = True
    time.sleep(0.5)
    display.colon = False
    time.sleep(0.5)

# 4. Test brightness (0.0 to 1.0)
print("Testing brightness...")
for b in [0.1, 0.5, 1.0]:
    display.brightness = b
    time.sleep(1)

# 5. Show a message
display.print("DONE")

