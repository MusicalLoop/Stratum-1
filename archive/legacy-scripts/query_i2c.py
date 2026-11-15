import smbus2

def scan_i2c_bus(bus_number=1):
    bus = smbus2.SMBus(bus_number)
    found_devices = []
    
    print(f"Scanning I2C bus {bus_number}...")
    
    # Standard I2C addresses are 0x03 through 0x77
    for address in range(0x03, 0x78):
        try:
            # Try to write a quick byte to see if anything responds
            bus.write_quick(address)
            found_devices.append(hex(address))
        except OSError:
            # No device at this address
            pass
            
    bus.close()
    return found_devices

devices = scan_i2c_bus()
if devices:
    print(f"Found devices at: {', '.join(devices)}")
else:
    print("No I2C devices found.")

