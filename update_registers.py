import asyncio
import yaml
from pymodbus.client import AsyncModbusTcpClient

# Define register metadata based on GoodWe spec
REGISTERS = {
    47510: {
        "name": "Feed Power Parameter (Max Export Limit)",
        "description": "Max allowed export power to grid (Standard).",
        "unit": "W",
        "range": (-30000, 30000),
        "type": "S16",
        "count": 1
    },
    47120: {
        "name": "Meter Target Power Offset",
        "description": "Positive = Bias to selling, Negative = Bias to buying.",
        "unit": "W",
        "range": (-500, 500),
        "type": "S16",
        "count": 1
    },
    42003: {
        "name": "Feed Power Enable (BTC/ETC)",
        "description": "0 = Disable, 1 = Enable anti-counter-current.",
        "unit": "",
        "range": (0, 1),
        "type": "U16",
        "count": 1
    },
    42004: {
        "name": "Feed Power Allowable On Grid Power (>30kW / BTC / ETC)",
        "description": "Max export power allowed when 42003 is enabled.",
        "unit": "W",
        "range": (-50000, 50000),
        "type": "S32",
        "count": 2
    }
}

def decode_value(registers, type_str):
    """Decodes raw registers into U16, S16, or S32 integers."""
    if not registers:
        return None
        
    if type_str == "U16":
        return registers[0]
    elif type_str == "S16":
        val = registers[0]
        return val - 65536 if val > 32767 else val
    elif type_str == "S32":
        if len(registers) < 2:
            return None
        val = (registers[0] << 16) + registers[1]
        return val - 4294967296 if val > 2147483647 else val
    return None

def encode_value(value, type_str):
    """Encodes integers into raw U16, S16, or S32 registers for modbus."""
    if type_str == "U16":
        return [value]
    elif type_str == "S16":
        val = value + 65536 if value < 0 else value
        return [val]
    elif type_str == "S32":
        val = value + 4294967296 if value < 0 else value
        high_word = (val >> 16) & 0xFFFF
        low_word = val & 0xFFFF
        return [high_word, low_word]
    return []

async def read_register(client, address, meta, slave_id):
    try:
        result = await client.read_holding_registers(address, count=meta['count'], device_id=slave_id)
        if not result.isError():
            return decode_value(result.registers, meta['type'])
        else:
            print(f"Error reading register {address}: Device returned an error ({result})")
            return None
    except Exception as e:
        print(f"Exception reading register {address}: {e}")
        return None

async def write_register(client, address, value, meta, slave_id):
    raw_values = encode_value(value, meta['type'])
    try:
        result = await client.write_registers(address, raw_values, device_id=slave_id)
        if not result.isError():
            return True
        else:
            print(f"Error writing to register {address}: Device returned an error ({result})")
            return False
    except Exception as e:
        print(f"Exception writing to register {address}: {e}")
        return False

async def main():
    try:
        with open("config.yaml", "r") as f:
            config = yaml.safe_load(f)
        ip = config['inverter']['ip']
        port = config['inverter']['port']
    except Exception as e:
        print(f"Failed to load config.yaml: {e}")
        return

    slave_id = 247

    print(f"Connecting to inverter at {ip}:{port} (ID: {slave_id})...")
    client = AsyncModbusTcpClient(ip, port=port)
    await client.connect()

    if not client.connected:
        print("Failed to connect to inverter.")
        return

    print("\n--- Available Registers ---")
    for addr, meta in REGISTERS.items():
        print(f"[{addr}] {meta['name']} ({meta['type']}, {meta['count']} Word(s))")
        print(f"       Desc:  {meta['description']}")
        print(f"       Range: {meta['range'][0]} to {meta['range'][1]} {meta['unit']}")
    
    print("\n--- Current Values ---")
    for addr, meta in REGISTERS.items():
        val = await read_register(client, addr, meta, slave_id)
        if val is not None:
            print(f"[{addr}] Current Value: {val} {meta['unit']}")
        else:
            print(f"[{addr}] FAILED TO READ")

    while True:
        print("\nOptions:")
        valid_keys = "/".join(map(str, REGISTERS.keys()))
        print(f" - Enter a register number to update ({valid_keys})")
        print(" - Press Enter to exit")
        
        choice = input("Select register: ").strip()
        if not choice:
            print("Exiting.")
            break
            
        if not choice.isdigit() or int(choice) not in REGISTERS:
            print("Invalid input. Please enter a valid register.")
            continue
            
        addr = int(choice)
        meta = REGISTERS[addr]
        
        val_input = input(f"Enter new value for {meta['name']} (Range {meta['range'][0]} to {meta['range'][1]}): ").strip()
        try:
            new_val = int(val_input)
        except ValueError:
            print("Invalid input. Must be an integer.")
            continue
            
        if not (meta['range'][0] <= new_val <= meta['range'][1]):
            print(f"Value out of bounds! Must be between {meta['range'][0]} and {meta['range'][1]}.")
            continue
            
        print(f"Writing {new_val} to register {addr}...")
        success = await write_register(client, addr, new_val, meta, slave_id)
        
        if success:
            print("Write command sent.")
            await asyncio.sleep(1) 
            confirm_val = await read_register(client, addr, meta, slave_id)
            if confirm_val == new_val:
                print(f"SUCCESS: Read-back confirmed value is now {confirm_val} {meta['unit']}")
            else:
                print(f"WARNING: Read-back value ({confirm_val}) does not match requested update ({new_val}).")
        else:
            print("FAILED to send write command.")

    client.close()

if __name__ == "__main__":
    asyncio.run(main())