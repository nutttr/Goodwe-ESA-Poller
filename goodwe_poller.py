import asyncio
import time
import yaml
import logging
from logging.handlers import RotatingFileHandler
from datetime import datetime
import urllib.request
import urllib.parse
import urllib.error
from dataclasses import dataclass
from pymodbus.client import AsyncModbusTcpClient
# Note: influxdb_client is imported lazily inside InfluxExporter so the script
# runs without it installed when InfluxDB export is disabled.

# ==========================================
# LOGGING SETUP
# ==========================================
logger = logging.getLogger("GoodWe")
logger.setLevel(logging.INFO)

# Console outputs everything
console_fmt = logging.Formatter('[%(asctime)s] %(message)s', datefmt='%H:%M:%S')
console_handler = logging.StreamHandler()
console_handler.setLevel(logging.INFO)
console_handler.setFormatter(console_fmt)
logger.addHandler(console_handler)

# File strictly logs Warnings and Errors
file_fmt = logging.Formatter('[%(asctime)s] %(levelname)s: %(message)s', datefmt='%Y-%m-%d %H:%M:%S')
file_handler = RotatingFileHandler("goodwe_errors.log", maxBytes=2*1024*1024, backupCount=2)
file_handler.setLevel(logging.WARNING)
file_handler.setFormatter(file_fmt)
logger.addHandler(file_handler)

# Suppress pymodbus internal spam
logging.getLogger("pymodbus").setLevel(logging.CRITICAL)


@dataclass
class Averages:
    solar: float
    battery: float
    load: float

class PowerAccumulator:
    """Encapsulates the integration of power over time to calculate averages."""
    def __init__(self):
        self._reset()

    def add_sample(self, solar_w: float, batt_w: float, load_w: float, dt: float):
        if 0 < dt < 60:  
            self.solar_joules += solar_w * dt
            self.batt_joules += batt_w * dt
            self.load_joules += load_w * dt
            self.time_seconds += dt

    def get_averages_and_reset(self, min_seconds: float = 0.0):
        """Returns None (instead of fake zeros) if the window had too little coverage."""
        if self.time_seconds <= min_seconds:
            self._reset()
            return None

        avg = Averages(
            solar=self.solar_joules / self.time_seconds,
            battery=self.batt_joules / self.time_seconds,
            load=self.load_joules / self.time_seconds
        )
        self._reset()
        return avg

    def _reset(self):
        self.solar_joules = 0.0
        self.batt_joules = 0.0
        self.load_joules = 0.0
        self.time_seconds = 0.0

class InfluxExporter:
    """Handles all interactions with InfluxDB.

    Optional: controlled by the 'enabled' flag in the influxdb config block.
    When disabled (or the config block is missing) this is a no-op, so the
    script can run PVOutput-only without the influxdb-client package installed.
    """
    def __init__(self, config: dict):
        self.enabled = config.get('enabled', False)
        if not self.enabled:
            logger.info("ℹ️  InfluxDB export is DISABLED (set influxdb.enabled: true to turn it on).")
            return

        try:
            from influxdb_client import InfluxDBClient, Point
            from influxdb_client.client.write_api import SYNCHRONOUS
        except ImportError:
            logger.error("InfluxDB is enabled in config but the 'influxdb-client' package is not "
                         "installed. Run 'pip install influxdb-client' or set influxdb.enabled: false.")
            self.enabled = False
            return

        self._Point = Point
        self.bucket = config['bucket']
        self.org = config['org']
        self.client = InfluxDBClient(url=config['url'], token=config['token'], org=self.org)
        self.write_api = self.client.write_api(write_options=SYNCHRONOUS)

    def write(self, measurement: str, tags: dict, fields: dict):
        if not self.enabled:
            return

        point = self._Point(measurement)
        for k, v in tags.items(): point.tag(k, v)
        for k, v in fields.items(): point.field(k, v)

        try:
            self.write_api.write(bucket=self.bucket, org=self.org, record=point)
        except Exception as e:
            logger.error(f"InfluxDB Write Error: {e}")

class PVOutputExporter:
    """Handles formatting and uploading to the PVOutput REST API."""
    URL = "https://pvoutput.org/service/r2/addstatus.jsp"

    def __init__(self, config: dict, mode: str):
        self.enabled = config.get('enabled', False)
        self.api_key = config.get('api_key')
        self.system_id = config.get('system_id')
        self.mode = mode

    def upload(self, averages: Averages, soc: float, window_start: float):
        if not self.enabled: return

        # Exact start-of-window epoch passed in by the scheduler, so the
        # reported interval stays correct even if the loop fires late
        ts = datetime.fromtimestamp(window_start)

        payload = {
            'd': ts.strftime('%Y%m%d'),
            't': ts.strftime('%H:%M'),
        }

        if self.mode == "battery":
            payload['b1'] = -int(averages.battery)
            if soc is not None:  # Ensure we don't upload 0 if Modbus read failed
                payload['b2'] = soc
            payload['b3'] = 48000
        elif self.mode == "solar":
            payload['v2'] = int(averages.solar)
            payload['v4'] = int(averages.load)

        headers = {"X-Pvoutput-Apikey": self.api_key, "X-Pvoutput-SystemId": self.system_id}
        data_encoded = urllib.parse.urlencode(payload).encode()
        
        max_retries = 3
        timeout_seconds = 10
        
        for attempt in range(max_retries):
            try:
                req = urllib.request.Request(self.URL, data=data_encoded, headers=headers)
                with urllib.request.urlopen(req, timeout=timeout_seconds) as response:
                    logger.info(f"☁️ PVOutput ({self.mode}) Uploaded for interval {payload['t']}: {payload}")
                    return 
                    
            except urllib.error.HTTPError as e:
                logger.error(f"PVOutput ({self.mode}) Rejected: {e.code} - {e.read().decode()}")
                return 
                
            except (urllib.error.URLError, TimeoutError) as e:
                logger.warning(f"PVOutput ({self.mode}) Network Error (Attempt {attempt + 1}/{max_retries}): {e}")
                if attempt < max_retries - 1:
                    time.sleep(5) 
                    
            except Exception as e:
                logger.error(f"PVOutput ({self.mode}) Unexpected Error: {e}")
                return 

class GoodWePoller:
    """Manages Modbus communication and block translation."""
    def __init__(self, ip: str, port: int, sensors_config: list):
        self.client = AsyncModbusTcpClient(ip, port=port, timeout=5.0, retries=0)
        self.blocks = self._build_blocks(sensors_config)

    def _build_blocks(self, sensors, max_block_size=120, max_gap=0) -> list:
        enabled_sensors = sorted([s for s in sensors if s.get('enabled', True)], key=lambda x: x['address'])
        if not enabled_sensors: return []

        blocks, current_sensors = [], [enabled_sensors[0]]
        current_start = enabled_sensors[0]['address']
        current_end = current_start + (2 if enabled_sensors[0].get('is_32bit') else 1)

        for s in enabled_sensors[1:]:
            addr = s['address']
            count = 2 if s.get('is_32bit') else 1
            gap = addr - current_end
            
            if (addr + count - current_start) <= max_block_size and gap <= max_gap:
                current_end = max(current_end, addr + count)
                current_sensors.append(s)
            else:
                blocks.append({'start': current_start, 'count': current_end - current_start, 'sensors': current_sensors})
                current_start, current_end = addr, addr + count
                current_sensors = [s]
                
        blocks.append({'start': current_start, 'count': current_end - current_start, 'sensors': current_sensors})
        return blocks

    async def poll(self) -> dict:
        if not self.client.connected:
            await self.client.connect()
            if not self.client.connected: 
                logger.warning("Failed to connect to inverter Modbus.")
                return {}

        data = {}
        for block in self.blocks:
            try:
                result = await self.client.read_holding_registers(block['start'], count=block['count'], device_id=247)
                if result.isError(): 
                    logger.warning(f"Modbus returned error for block starting at {block['start']}")
                    continue
                
                for s in block['sensors']:
                    offset = s['address'] - block['start']
                    count = 2 if s.get('is_32bit') else 1
                    slice_regs = result.registers[offset : offset + count]
                    
                    val = self._process_value(slice_regs, s.get('scale', 1), s.get('signed'), s.get('is_32bit'))
                    if val is not None: data[s['id']] = val
            except Exception as e:
                logger.warning(f"Modbus read timeout/exception for block {block['start']}: {e}")
                
            # THE FIX: Throttle the loop to prevent overflowing the GoodWe dongle buffer
            await asyncio.sleep(0.05)
            
        return data

    def _process_value(self, registers: list, scale: float, is_signed: bool, is_32bit: bool):
        if not registers: return None

        if is_32bit:
            # A truncated response must not be misread as a 16-bit value
            if len(registers) < 2: return None
            val = (registers[0] << 16) + registers[1]
        else:
            val = registers[0]

        # GoodWe Hardware Null Filter: 0xFFFF (16-bit) or 0xFFFFFFFF (32-bit).
        # Only for unsigned sensors — for signed ones this pattern is a legitimate -1.
        if not is_signed:
            if is_32bit and val == 0xFFFFFFFF: return None
            if not is_32bit and val == 0xFFFF: return None

        # Apply signed math if required
        bit_depth = 32 if is_32bit else 16
        if is_signed and val >= (1 << (bit_depth - 1)): 
            val -= (1 << bit_depth)
            
        return round(val * scale, 2) if scale != 1 else val

def run_in_background(loop, func, *args):
    """Run a blocking call in the executor without losing its exceptions."""
    future = loop.run_in_executor(None, func, *args)

    def _report(fut):
        if not fut.cancelled() and fut.exception() is not None:
            logger.error(f"Background task {func.__qualname__} failed: {fut.exception()}")

    future.add_done_callback(_report)


async def main():
    with open("config.yaml", "r") as f:
        config = yaml.safe_load(f)

    inv_cfg = config['inverter']
    poller = GoodWePoller(inv_cfg['ip'], inv_cfg['port'], config['sensors'])
    influx = InfluxExporter(config.get('influxdb', {}))
    pvo_batt = PVOutputExporter(config.get('pvoutput', {}), "battery")
    pvo_solar = PVOutputExporter(config.get('pvoutput_solar', {}), "solar")
    accumulator = PowerAccumulator()

    logger.info(f"Connecting to {inv_cfg['ip']}... Orchestrating {len(poller.blocks)} Modbus blocks.")

    poll_interval = inv_cfg.get('poll_interval', 5)
    pv_interval = 300
    
    current_time = time.time()
    next_pv_upload = current_time + (pv_interval - (current_time % pv_interval))
    last_loop_time = current_time

    while True:
        current_time = time.time()
        sleep_duration = (current_time + (poll_interval - (current_time % poll_interval))) - current_time
        await asyncio.sleep(sleep_duration)
        
        loop_start = time.time()
        
        # 1. Fetch Data
        data = await poller.poll()
        if not data: continue

        # 2. Dynamic Business Logic
        solar_keys = [k for k in data.keys() if k.startswith('ppv') and k != 'ppv_total']
        inst_solar_w = float(sum(data.get(k, 0) for k in solar_keys))
        inst_batt_w = float(data.get('battery_power', 0))
        #inst_load_w = float(data.get('load_ptotal', data.get('total_load_power', 0)))
        #check if this helps avoid failures in calcs
        inst_load_w = max(0.0, float(data.get('load_ptotal', data.get('total_load_power', 0))))
        data['calc_solar_watts'] = inst_solar_w

        # 3. Export to InfluxDB (no-op when disabled)
        loop = asyncio.get_running_loop()
        if influx.enabled:
            run_in_background(loop, influx.write, "inverter_status", {"source": "goodwe_esa"}, data)

        # 4. Console Logging
        logger.info(f"✅ Poll | Solar: {inst_solar_w}W | Total: {data.get('e_total_pv', 'N/A')}kWh | Batt: {inst_batt_w}W | SOC: {data.get('battery_soc', 'N/A')}%")

        # 5. Accumulate Averages
        accumulator.add_sample(inst_solar_w, inst_batt_w, inst_load_w, loop_start - last_loop_time)
        last_loop_time = loop_start

        # 6. Export to PVOutput
        if loop_start >= next_pv_upload:
            window_start = next_pv_upload - pv_interval
            # Require at least 60s of samples; otherwise skip the upload
            # and let PVOutput show a gap instead of fake zeros
            averages = accumulator.get_averages_and_reset(min_seconds=60)

            if averages is not None:
                soc = data.get('battery_soc')  # Will be None if read failed

                run_in_background(loop, pvo_batt.upload, averages, soc, window_start)
                run_in_background(loop, pvo_solar.upload, averages, soc, window_start)
            else:
                logger.warning("PVOutput upload skipped: insufficient samples in window.")

            while next_pv_upload <= loop_start:
                next_pv_upload += pv_interval

if __name__ == "__main__":
    asyncio.run(main())