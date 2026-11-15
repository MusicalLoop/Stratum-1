import time
import board
from adafruit_ht16k33 import segments

# Initialize I2C and both displays
i2c = board.I2C()
left_disp = segments.Seg7x4(i2c, address=0x70)
right_disp = segments.Seg7x4(i2c, address=0x71)

def scroll_message(message, delay=0.3):
    # Add 8 spaces to the start and end so it scrolls in and out cleanly
    padded_msg = "        " + message + "        "
    
    # Loop through the message character by character
    for i in range(len(padded_msg) - 7):
        # Grab an 8-character "window" from the message
        window = padded_msg[i:i+8]
        
        # Split the window: first 4 to left, last 4 to right
        left_disp.print(window[0:4])
        right_disp.print(window[4:8])
        
        time.sleep(delay)

try:
    while True:
        scroll_message("PI 5 ACTIVE")
except KeyboardInterrupt:
    left_disp.fill(0)
    right_disp.fill(0)

