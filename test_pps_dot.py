"""
test_pps_dot.py — Test the PPS decimal point indicator on the left HT16K33 display.

Shows a known pattern, then cycles the rightmost decimal point on/off
so you can see exactly where it appears on the physical hardware.

Usage:
    cd /opt/stratum1-dashboard
    source venv/bin/activate
    python3 test_pps_dot.py
"""

import time
import board
from adafruit_ht16k33 import segments

# I2C addresses — match your hardware
I2C_ADDR_L = 0x71   # Left display
I2C_ADDR_R = 0x70   # Right display

i2c   = board.I2C()
disp_l = segments.Seg7x4(i2c, address=I2C_ADDR_L)
disp_r = segments.Seg7x4(i2c, address=I2C_ADDR_R)

print("Blanking both displays...")
disp_l.fill(0)
disp_r.fill(0)
disp_l.colon      = False
disp_r.colon      = False
disp_l.fixed_point = 0
disp_r.fixed_point = 0
time.sleep(1)

# Show a known pattern so we can see the display positions clearly
print("Showing test pattern: left=PPS  right=----")
disp_l.print("PPS ")
disp_r.print("----")
time.sleep(2)

# Try all four decimal point positions so you can see which is which
print()
print("Testing all 4 decimal point positions on LEFT display:")
for pos in range(1, 6):  # Test positions 1-5
    print(f"  Position {pos} (fixed_point={pos}) ...")
    disp_l.fixed_point = pos
    time.sleep(2)
    disp_l.fixed_point = 0
    time.sleep(0.5)

print()
print("Now cycling position 3 (rightmost) ON/OFF every 5 seconds.")
print("This is what the PPS indicator uses.")
print("Press Ctrl+C to stop.")
print()

try:
    cycle = 0
    while True:
        cycle += 1

        # ON
        disp_l.print("PPS ")
        disp_l.fixed_point = 4
        disp_r.print("LOCk")
        print(f"Cycle {cycle}: DOT ON  (fixed_point=4) — should see dot after 4th digit")
        time.sleep(5)

        # OFF
        disp_l.print("PPS ")
        disp_l.fixed_point = 0
        disp_r.print("----")
        print(f"Cycle {cycle}: DOT OFF (fixed_point=0)")
        time.sleep(5)

except KeyboardInterrupt:
    print("\nBlanking displays and exiting.")
    disp_l.fill(0)
    disp_r.fill(0)
    disp_l.fixed_point = 0
    disp_r.fixed_point = 0
