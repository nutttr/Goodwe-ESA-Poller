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

## Helper script

- **`update_registers.py`** — ⚠️ **writes** settings to the inverter (export limits,
  feed-in power, etc.). It reads the inverter IP from `config.yaml`. This
  *changes live inverter configuration* — use with care and only if you
  understand the registers involved.

## Notes / disclaimer

This is a personal project shared as-is. Register addresses, scaling, and
behaviour vary between GoodWe models and firmware versions — double-check against
your own hardware. No warranty; use at your own risk, especially for the
write helper.
