# GoodWe Inverter Poller

Polls a GoodWe ET/EH-series hybrid inverter over **Modbus TCP** and exports the
data to [PVOutput](https://pvoutput.org) and/or [InfluxDB](https://www.influxdata.com/).

It reads power, battery, grid, smart-meter and energy-total registers on a fixed
interval, accumulates time-weighted averages, and uploads a status point to
PVOutput every 5 minutes. InfluxDB export is optional.

## Features

- Reads holding registers in efficient batched blocks (fewer round-trips to the dongle)
- Time-weighted 5-minute averaging so PVOutput intervals stay accurate even if a poll is late
- Handles 16-bit and 32-bit registers, signed values, and GoodWe's `0xFFFF` "null" sentinel
- **PVOutput** export for battery/hybrid and solar-only systems (each optional)
- **InfluxDB** export is fully optional — toggle with one flag, no package needed if off
- Rotating error log, automatic Modbus reconnect, and retry-with-backoff on PVOutput uploads

## Requirements

- Python 3.9+
- A GoodWe inverter with Modbus TCP reachable on your LAN (typically port `502`)

Install dependencies:

```bash
pip install -r requirements.txt
```

`influxdb-client` is only needed if you enable InfluxDB. For a PVOutput-only
setup you can get away with just `pip install pymodbus PyYAML`.

## Setup

1. Copy the example config and edit it with your own values:

   ```bash
   cp config.example.yaml config.yaml      # Linux/macOS
   copy config.example.yaml config.yaml    # Windows
   ```

2. Set your inverter `ip`. Then enable whichever exporters you want:
   - **PVOutput:** set `enabled: true` and fill in `api_key` + `system_id`
     (from PVOutput → Settings). Use `pvoutput` for battery/hybrid data and
     `pvoutput_solar` for a solar-only system; either or both can be enabled.
   - **InfluxDB:** set `influxdb.enabled: true` and fill in `url`, `token`,
     `org`, `bucket`. Leave it `false` to skip InfluxDB entirely.

3. Verify your register addresses match your inverter (see below), then run:

   ```bash
   python goodwe_poller.py
   ```

> `config.yaml` is git-ignored so your credentials never get committed. Keep your
> real keys out of any file you push.

## Register map / sensors

The register addresses in `config.example.yaml` are for a GoodWe ET/EH-series
hybrid inverter (ARM firmware) and **may not match your model**. Each sensor
supports:

| Field | Meaning |
|-------|---------|
| `address` | Modbus holding-register address |
| `is_32bit` | `true` to read two registers (needed for power/energy totals) |
| `signed` | `true` for values that can go negative (battery, export, current) |
| `scale` | Multiplier applied to the raw value (e.g. `0.1`, `-1`) |
| `enabled` | `false` to skip the sensor |

## Helper script: `update_registers.py`

> ⚠️ **This script *writes* to your inverter and changes its live configuration.**
> Unlike the poller (which only reads), this modifies control registers such as
> the maximum grid-export limit and feed-in behaviour. A wrong value can stop
> your system exporting, trip protection, or violate your grid-connection rules.
> Only use it if you understand each register, and note the values you change so
> you can put them back.

### What it does

It's a small interactive command-line tool for reading and changing a few GoodWe
**control** registers. On startup it:

1. Reads the inverter `ip`/`port` from `config.yaml` (the same file the poller uses).
2. Connects over Modbus TCP (unit/slave ID `247`).
3. Prints each known register with its description, type, and allowed range.
4. Reads and shows the **current value** of each.
5. Drops into a prompt where you can pick a register and write a new value.

Every write is **range-checked** before it's sent, and after writing the script
**reads the value back** and tells you whether the change actually stuck.

### Registers it manages

| Address | Name | Type | Range | Purpose |
|---------|------|------|-------|---------|
| `47510` | Feed Power Parameter (Max Export Limit) | S16 | −30000 … 30000 W | Maximum power the inverter is allowed to export to the grid |
| `47120` | Meter Target Power Offset | S16 | −500 … 500 W | Bias the grid set-point (+ = lean toward selling, − = lean toward buying) |
| `42003` | Feed Power Enable (BTC/ETC) | U16 | 0 … 1 | Enable (1) / disable (0) anti-reverse-current / export limiting |
| `42004` | Feed Power Allowable On-Grid Power | S32 | −50000 … 50000 W | Max export power used when `42003` is enabled (for larger systems) |

These addresses are for a GoodWe ET/EH-series hybrid inverter (ARM firmware) and
**may differ on your model** — verify before trusting them.

### How to use it

```bash
python update_registers.py
```

Then:

1. Review the **current values** it prints so you have a record of the originals.
2. At the `Select register:` prompt, type the register's address (e.g. `47510`)
   to change it, or just press **Enter** to quit without touching anything.
3. Enter the new integer value when asked. If it's outside the listed range the
   script rejects it and returns to the menu.
4. The script writes the value, waits a moment, reads it back, and prints either
   `SUCCESS: Read-back confirmed …` or a `WARNING` if the inverter didn't accept it.
5. Repeat for other registers, or press **Enter** to exit.

### Tips & gotchas

- **Write down the original values first.** There's no automatic backup or undo.
- A `WARNING: Read-back value does not match` usually means the inverter rejected
  the value (out of its own internal limits, wrong operating mode, or the register
  is read-only on your firmware) — not necessarily a connection problem.
- Some registers only take effect in certain inverter operating modes.
- If a read shows `FAILED TO READ`, check the IP/port in `config.yaml` and that
  nothing else (e.g. the poller) is hammering the dongle at the same time.

## Notes / disclaimer

This is a personal project shared as-is. Register addresses, scaling, and
behaviour vary between GoodWe models and firmware versions — double-check against
your own hardware. No warranty; use at your own risk, especially for the
write helper.
