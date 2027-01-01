"""
Hardware abstraction for the Smart Home Environment Monitor.

Library choices, and why
------------------------
This module deliberately avoids RPi.GPIO and the Adafruit CircuitPython
stack. Both failed on the Raspberry Pi 5 during bring-up:

  RPi.GPIO   raises "Cannot determine SOC peripheral base address".
             It addresses the BCM2835 peripheral base directly, which no
             longer exists on the Pi 5's RP1 I/O controller.

  gpiozero   imports and runs, but its default pin factory did not apply
             the requested pull-up. A floating input then reads noise,
             which looked exactly like a dead sensor.

  lgpio      talks to the kernel GPIO character device — the same layer
             `pinctrl` uses. Readings agree with `pinctrl get`. Used here.

  smbus2     direct I2C access. More predictable than CircuitPython on
             this platform.

  spidev     direct SPI access for the MCP3008.

Pin map
-------
    I2C bus 1        BME280 0x76, BH1750 0x23
      SDA  GPIO 2    pin 3
      SCL  GPIO 3    pin 5

    GPIO 17  pin 11  DHT22 data
    GPIO 18  pin 12  Buzzer I/O   (passive — needs PWM, not a level)
    GPIO 23  pin 16  PIR output          HIGH on motion
    GPIO 24  pin 18  MQ2 digital         LOW when gas detected
    GPIO 25  pin 22  KY-026 flame        LOW when flame detected

    SPI0 CE0         MCP3008
      CH0            MQ135 analog
      CH1            MQ2 analog
      CH3            MAX9814 analog
"""

import time
import logging

import lgpio
import spidev
import smbus2

log = logging.getLogger(__name__)

# ── GPIO assignments (BCM) ────────────────────────────────────────
PIN_DHT22  = 17
PIN_BUZZER = 18
PIN_PIR    = 23
PIN_SMOKE  = 24      # MQ2 digital, active low
PIN_FLAME  = 25      # KY-026,      active low

# ── I2C ───────────────────────────────────────────────────────────
I2C_BUS        = 1
BME280_ADDR    = 0x76
BH1750_ADDR    = 0x23
BME280_CHIP_ID = 0x60

# ── MCP3008 channels ──────────────────────────────────────────────
CH_AIR   = 0         # MQ135
CH_SMOKE = 1         # MQ2 analog
CH_SOUND = 3         # MAX9814

ADC_MAX = 1023


class BME280:
    """Pressure and temperature over I2C, using smbus2 directly."""

    def __init__(self, bus, addr=BME280_ADDR):
        self.bus  = bus
        self.addr = addr

        chip_id = self.bus.read_byte_data(self.addr, 0xD0)
        if chip_id != BME280_CHIP_ID:
            raise RuntimeError(f"chip ID 0x{chip_id:02X}, expected 0x60")

        cal = self.bus.read_i2c_block_data(self.addr, 0x88, 24)

        def u16(lo, hi): return (cal[hi] << 8) | cal[lo]
        def s16(lo, hi):
            v = u16(lo, hi)
            return v - 65536 if v > 32767 else v

        self.T1 = u16(0, 1)
        self.T2 = s16(2, 3)
        self.T3 = s16(4, 5)
        self.P1 = u16(6, 7)
        self.P2 = s16(8, 9)
        self.P3 = s16(10, 11)
        self.P4 = s16(12, 13)
        self.P5 = s16(14, 15)
        self.P6 = s16(16, 17)
        self.P7 = s16(18, 19)
        self.P8 = s16(20, 21)
        self.P9 = s16(22, 23)

    def read(self):
        """Returns (temperature_C, pressure_hPa)."""
        self.bus.write_byte_data(self.addr, 0xF4, 0x27)   # forced mode
        time.sleep(0.05)

        d = self.bus.read_i2c_block_data(self.addr, 0xF7, 8)
        raw_p = (d[0] << 12) | (d[1] << 4) | (d[2] >> 4)
        raw_t = (d[3] << 12) | (d[4] << 4) | (d[5] >> 4)

        # temperature, per the Bosch datasheet compensation formula
        v1 = (raw_t / 16384.0 - self.T1 / 1024.0) * self.T2
        v2 = (raw_t / 131072.0 - self.T1 / 8192.0)
        v2 = v2 * v2 * self.T3
        t_fine = v1 + v2
        temperature = t_fine / 5120.0

        # pressure
        v1 = t_fine / 2.0 - 64000.0
        v2 = v1 * v1 * self.P6 / 32768.0
        v2 = v2 + v1 * self.P5 * 2.0
        v2 = v2 / 4.0 + self.P4 * 65536.0
        v1 = (self.P3 * v1 * v1 / 524288.0 + self.P2 * v1) / 524288.0
        v1 = (1.0 + v1 / 32768.0) * self.P1

        if v1 == 0:
            return round(temperature, 2), None

        p = 1048576.0 - raw_p
        p = (p - v2 / 4096.0) * 6250.0 / v1
        v1 = self.P9 * p * p / 2147483648.0
        v2 = p * self.P8 / 32768.0
        p = p + (v1 + v2 + self.P7) / 16.0

        return round(temperature, 2), round(p / 100.0, 2)


class BH1750:
    """Ambient light in lux over I2C."""

    POWER_ON  = 0x01
    RESET     = 0x07
    CONT_HIRES = 0x10        # continuous, 1 lux resolution, ~120 ms

    def __init__(self, bus, addr=BH1750_ADDR):
        self.bus  = bus
        self.addr = addr
        self.bus.write_byte(self.addr, self.POWER_ON)
        self.bus.write_byte(self.addr, self.RESET)
        self.bus.write_byte(self.addr, self.CONT_HIRES)
        time.sleep(0.2)

    def read(self):
        d = self.bus.read_i2c_block_data(self.addr, self.CONT_HIRES, 2)
        return round(((d[0] << 8) | d[1]) / 1.2, 2)


class DHT22:
    """
    Temperature and humidity over a single wire.

    The DHT22 encodes each bit as a pulse a few tens of microseconds
    long. Linux may suspend this process for longer than an entire
    pulse, so reads fail intermittently even when wiring is correct.
    Retries are expected — see the retry loop in read().
    """

    def __init__(self, handle, pin=PIN_DHT22):
        self.h   = handle
        self.pin = pin

    def _attempt(self):
        h, pin = self.h, self.pin

        # start signal: pull low ~1 ms, then release
        lgpio.gpio_claim_output(h, pin, 1)
        lgpio.gpio_write(h, pin, 0)
        time.sleep(0.001)
        lgpio.gpio_write(h, pin, 1)
        lgpio.gpio_free(h, pin)
        lgpio.gpio_claim_input(h, pin, lgpio.SET_PULL_UP)

        # collect transitions
        edges = []
        last  = lgpio.gpio_read(h, pin)
        t0    = time.perf_counter()
        while time.perf_counter() - t0 < 0.02:
            v = lgpio.gpio_read(h, pin)
            if v != last:
                edges.append((time.perf_counter(), v))
                last = v

        if len(edges) < 80:
            raise RuntimeError(f"only {len(edges)} edges — timing miss")

        # each data bit is a high pulse; long = 1, short = 0
        highs = [(edges[i + 1][0] - edges[i][0])
                 for i in range(len(edges) - 1) if edges[i][1] == 1]
        highs = highs[-40:]
        if len(highs) < 40:
            raise RuntimeError("incomplete frame")

        bits = ''.join('1' if d > 0.00005 else '0' for d in highs)
        by = [int(bits[i:i + 8], 2) for i in range(0, 40, 8)]

        if ((by[0] + by[1] + by[2] + by[3]) & 0xFF) != by[4]:
            raise RuntimeError("checksum mismatch")

        humidity = ((by[0] << 8) | by[1]) / 10.0
        raw_t    = ((by[2] & 0x7F) << 8) | by[3]
        temperature = raw_t / 10.0
        if by[2] & 0x80:
            temperature = -temperature

        return round(temperature, 2), round(humidity, 2)

    def read(self, attempts=4):
        last_err = None
        for i in range(attempts):
            try:
                return self._attempt()
            except Exception as exc:
                last_err = exc
                time.sleep(0.3)
        raise RuntimeError(f"DHT22 failed after {attempts} attempts: {last_err}")


class MCP3008:
    """10-bit ADC over SPI. Returns 0-1023 per channel."""

    def __init__(self, bus=0, device=0, speed=1350000):
        self.spi = spidev.SpiDev()
        self.spi.open(bus, device)
        self.spi.max_speed_hz = speed

    def read(self, channel):
        if not 0 <= channel <= 7:
            raise ValueError("channel must be 0-7")
        r = self.spi.xfer2([1, (8 + channel) << 4, 0])
        return ((r[1] & 3) << 8) + r[2]

    def read_avg(self, channel, samples=5):
        """Averaged read — the MQ sensors are noisy."""
        vals = [self.read(channel) for _ in range(samples)]
        return round(sum(vals) / len(vals))

    def close(self):
        try:
            self.spi.close()
        except Exception:
            pass


class Buzzer:
    """
    Passive buzzer on GPIO 18.

    A passive buzzer has no internal oscillator, so a steady HIGH
    produces one tick and nothing more. It needs an alternating
    signal. GPIO 18 supports hardware PWM, which is why it was chosen.

    Note: lgpio.tx_pwm rejects a frequency of zero. To stop the tone,
    hold the frequency and drop the duty cycle to 0.
    """

    def __init__(self, handle, pin=PIN_BUZZER):
        self.h   = handle
        self.pin = pin
        lgpio.gpio_claim_output(self.h, self.pin, 0)

    def tone(self, freq, duration):
        lgpio.tx_pwm(self.h, self.pin, freq, 50)
        time.sleep(duration)
        lgpio.tx_pwm(self.h, self.pin, freq, 0)

    def alert_warning(self):
        for _ in range(3):
            self.tone(800, 0.4)
            time.sleep(0.3)

    def alert_danger(self):
        for _ in range(6):
            self.tone(2000, 0.15)
            time.sleep(0.12)

    def alert_critical(self):
        for _ in range(5):
            self.tone(700, 0.25)
            self.tone(1100, 0.25)

    def off(self):
        try:
            lgpio.tx_pwm(self.h, self.pin, 1000, 0)
            lgpio.gpio_write(self.h, self.pin, 0)
        except Exception:
            pass


class SensorHub:
    """
    Owns every sensor. Construct once, call read() on a schedule.

    A device that fails to initialise is recorded as unavailable and
    skipped — one missing sensor must not stop the other eight.
    """

    def __init__(self):
        self.available = set()
        self.bus = None
        self.h   = None
        self.adc = None
        self.buzzer = None

        # ── I2C ──
        try:
            self.bus = smbus2.SMBus(I2C_BUS)
        except Exception as exc:
            log.error("I2C bus %s unavailable: %s", I2C_BUS, exc)

        if self.bus:
            try:
                self.bme = BME280(self.bus)
                self.available.add('bme280')
            except Exception as exc:
                log.error("BME280 unavailable: %s", exc)

            try:
                self.light = BH1750(self.bus)
                self.available.add('bh1750')
            except Exception as exc:
                log.error("BH1750 unavailable: %s", exc)

        # ── GPIO ──
        try:
            self.h = lgpio.gpiochip_open(0)
            lgpio.gpio_claim_input(self.h, PIN_PIR,   lgpio.SET_PULL_DOWN)
            lgpio.gpio_claim_input(self.h, PIN_SMOKE, lgpio.SET_PULL_UP)
            self.available.add('pir')
            self.available.add('mq2_digital')
        except Exception as exc:
            log.error("GPIO unavailable: %s", exc)

        # KY-026 is optional. The unit on hand has a failed threshold pot
        # (spins without end stops), so it is expected to be absent.
        if self.h:
            try:
                lgpio.gpio_claim_input(self.h, PIN_FLAME, lgpio.SET_PULL_UP)
                self.available.add('ky026')
            except Exception as exc:
                log.warning("KY-026 unavailable: %s", exc)

            try:
                self.dht = DHT22(self.h)
                self.dht.read()                   # prove it before trusting it
                self.available.add('dht22')
            except Exception as exc:
                log.error("DHT22 unavailable: %s", exc)

            try:
                self.buzzer = Buzzer(self.h)
                self.available.add('buzzer')
            except Exception as exc:
                log.error("Buzzer unavailable: %s", exc)

        # ── SPI ──
        try:
            self.adc = MCP3008()
            self.adc.read(0)
            self.available.update({'mcp3008', 'mq135', 'mq2_analog', 'max9814'})
        except Exception as exc:
            log.error("MCP3008 unavailable: %s", exc)

        log.info("SensorHub ready — %d device(s): %s",
                 len(self.available), ", ".join(sorted(self.available)) or "none")

    # ── sound needs peak-to-peak, not a single sample ──────────────

    def _sound_level(self, samples=120):
        """
        A microphone output swings around a midpoint, so one reading
        means nothing. Peak-to-peak across a short window represents
        loudness. Scaled to 0-100.
        """
        w = [self.adc.read(CH_SOUND) for _ in range(samples)]
        return min(100, int((max(w) - min(w)) / 400 * 100))

    # ── main read ──────────────────────────────────────────────────

    def read(self):
        """One full sweep. Missing sensors yield None or False."""
        d = {
            'temperature': None, 'humidity': None,
            'pressure': None,    'altitude': None,
            'light_lux': None,   'air_quality_ppm': None,
            'sound_level': None,
            'smoke_detected': False,
            'flame_detected': False,
            'motion_detected': False,
        }

        if 'bme280' in self.available:
            try:
                bme_t, d['pressure'] = self.bme.read()
                d['temperature'] = bme_t          # DHT22 overrides below

                # Altitude is derived from pressure, not measured. The
                # international barometric formula, referenced to standard
                # sea level pressure of 1013.25 hPa.
                if d['pressure']:
                    ratio = d['pressure'] / 1013.25
                    d['altitude'] = round(44330.0 * (1.0 - ratio ** 0.1903), 2)
            except Exception as exc:
                log.warning("BME280 read failed: %s", exc)

        if 'dht22' in self.available:
            try:
                t, hum = self.dht.read()
                d['temperature'] = t              # preferred — sits in open air
                d['humidity']    = hum
            except Exception as exc:
                log.warning("DHT22 read failed: %s", exc)

        if 'bh1750' in self.available:
            try:
                d['light_lux'] = self.light.read()
            except Exception as exc:
                log.warning("BH1750 read failed: %s", exc)

        if 'mcp3008' in self.available:
            try:
                # Raw ADC value, not a calibrated concentration. Converting
                # to ppm honestly requires R0 measured in clean air over
                # 24-48 hours plus a per-gas curve from the datasheet.
                d['air_quality_ppm'] = self.adc.read_avg(CH_AIR)
                d['sound_level']     = self._sound_level()
            except Exception as exc:
                log.warning("MCP3008 read failed: %s", exc)

        if self.h:
            try:
                if 'pir' in self.available:
                    d['motion_detected'] = lgpio.gpio_read(self.h, PIN_PIR) == 1
                if 'mq2_digital' in self.available:
                    d['smoke_detected'] = lgpio.gpio_read(self.h, PIN_SMOKE) == 0
                if 'ky026' in self.available:
                    d['flame_detected'] = lgpio.gpio_read(self.h, PIN_FLAME) == 0
            except Exception as exc:
                log.warning("GPIO read failed: %s", exc)

        return d

    def raw_analog(self):
        """All three ADC channels, for calibration and diagnostics."""
        if 'mcp3008' not in self.available:
            return {}
        return {
            'mq135': self.adc.read_avg(CH_AIR),
            'mq2':   self.adc.read_avg(CH_SMOKE),
            'mic':   self.adc.read(CH_SOUND),
        }

    def cleanup(self):
        if self.buzzer:
            self.buzzer.off()
        if self.adc:
            self.adc.close()
        if self.h:
            try:
                lgpio.gpiochip_close(self.h)
            except Exception:
                pass
        if self.bus:
            try:
                self.bus.close()
            except Exception:
                pass
        log.info("SensorHub cleaned up")
