# Smart Home Environment Monitor

Nine-sensor indoor environment monitor on a Raspberry Pi 5. Readings are
collected in Python, stored in PostgreSQL, visualised in Grafana, and
screened for anomalies by an unsupervised model.

**Status:** nine of ten devices tested and confirmed working on hardware.
KY-026 flame sensor awaiting replacement — its threshold potentiometer
failed mechanically, spinning without end stops so the comparator threshold
could not be set.

![Circuit diagram](docs/circuit-diagram.png)

---

## Verification status

Each device was confirmed against real hardware before the collector was written.

| Device | Test | Result |
|---|---|---|
| BME280 | Chip ID + live readings | Chip ID `0x60`, temperature and pressure tracking |
| BH1750 | Cover and uncover the dome | Lux collapsed to near zero and recovered |
| DHT22 | 10 consecutive reads | 10 good, 0 retries — 22.7 °C, 70 % RH |
| MCP3008 | CH0 tied to 3.3 V | Steady `1023` across 5 passes, all 8 channels respond |
| MQ135 | Breathe on the sensor | 119 → 508 with a clean exponential decay |
| MQ2 | Breathe on the sensor | 112 → 427, digital output steady at `clear` |
| MAX9814 | Clap test | Baseline 389, quiet spread 19, level 81 on noise |
| HC-SR501 | Walk in and out of frame | Motion detected, returns to idle |
| Buzzer | PWM tone patterns | Six patterns audible — passive type confirmed |
| KY-026 | Full potentiometer sweep | **Faulty** — output stuck low, AO pinned at 1023 |

## Sensors

| Parameter | Sensor | Interface | BCM | Physical |
|---|---|---|---|---|
| Pressure, temperature | BME280 | I²C `0x76` | GPIO 2 / 3 | Pin 3 / 5 |
| Light | BH1750 | I²C `0x23` | GPIO 2 / 3 | Pin 3 / 5 |
| Temperature, humidity | DHT22 | 1-wire | `GPIO 17` | Pin 11 |
| Air quality | MQ135 | Analog | ADC CH0 | — |
| Smoke, gas | MQ2 | Analog + digital | CH1 / `GPIO 24` | Pin 18 |
| Sound level | MAX9814 | Analog | ADC CH3 | — |
| Flame | KY-026 | Digital | `GPIO 25` | Pin 22 |
| Motion | HC-SR501 | Digital | `GPIO 23` | Pin 16 |
| Alarm | Passive buzzer | PWM | `GPIO 18` | Pin 12 |

`GPIO.setmode(GPIO.BCM)` equivalents throughout — every number in the code
is a BCM number, never a physical pin.

The Pi has no analog inputs, so an **MCP3008** 10-bit ADC bridges the three
analog sensors over SPI.

---

## Library choices

This project deliberately avoids `RPi.GPIO`, `gpiozero` and the Adafruit
CircuitPython stack. All three failed during bring-up on the Pi 5:

| Library | Result |
|---|---|
| `RPi.GPIO` | `Cannot determine SOC peripheral base address` — addresses the BCM2835 base, which the Pi 5's RP1 controller does not have |
| `gpiozero` | Imports and runs, but the default pin factory did not apply the requested pull-up. A floating input then reads noise, indistinguishable from a dead sensor |
| `lgpio` | Talks to the kernel GPIO character device, the same layer `pinctrl` uses. Readings agree with `pinctrl get`. **Used here** |

Also using `smbus2` for I²C and `spidev` for SPI — both direct, both
predictable on this platform.

---

## Architecture

```
Sensors ──I²C / SPI / GPIO──> Raspberry Pi 5 (host)
                                    │
                                 main.py
                                    │
                                    ▼
                        PostgreSQL 16  (Docker)
                                    │
                    ┌───────────────┼───────────────┐
                    ▼               ▼               ▼
                 pgAdmin        Grafana        anomaly.py
```

**The collector runs on the host, not in Docker.** It needs direct access to
`/dev/i2c-1`, `/dev/spidev0.0` and `/dev/gpiochip0`. Passing those into a
container requires `--privileged`, which is poor practice for GPIO work.
The database and dashboard are containerised and reached over `localhost`.

---

## Deploy

```bash
git clone https://github.com/USERNAME/smart-home-monitor.git
cd smart-home-monitor
./scripts/deploy.sh
```

That checks the interfaces, installs dependencies, starts the containers,
applies the schema and runs a sensor check.

Then:

```bash
python3 main.py                    # run in the foreground
./scripts/install-service.sh       # or install as a systemd service
```

| Service | URL |
|---|---|
| pgAdmin | `http://<pi>:5050` |
| Grafana | `http://<pi>:3000` |

---

## Verify the hardware

```bash
i2cdetect -y 1            # expect 23 and 76
ls /dev/spidev*           # expect spidev0.0 and spidev0.1
pinctrl get 2,3           # both must read hi
python3 tests/test_sensors.py
```

---

## On the MQ sensors

`air_quality_ppm` stores the **raw ADC value 0–1023, not a calibrated
concentration.** Honest ppm conversion needs R₀ — the sensor's resistance in
clean air — measured over 24–48 hours, plus a per-gas curve from the
datasheet, plus temperature and humidity compensation.

```bash
python3 scripts/calibrate.py --hours 24
```

The MQ135 and MQ2 are **relative gas indicators**. They report that the air
changed and roughly how much, not what changed or in what concentration.
Neither can measure PM2.5 or PM10 — particulates require optical scattering,
a different sensing principle entirely.

---

## Pi 5 notes

**I²C is on bus 1.** Buses 13 and 14 exist but are internal; they respond at
every address and will look like a working sensor. Verify with `i2cdetect -y 1`.

**Connect sensors directly to the GPIO header.** Routing I²C through an M.2
HAT extension ribbon produced a bus on which no device would enumerate.

**`pinctrl get 2,3` is the fastest diagnostic.** Both lines should read `hi`.
A `lo` on GPIO 3 means SCL is shorted to ground.

---

## Debugging log

Faults encountered during the build, kept because the diagnosis is more
instructive than the fix.

| Symptom | Cause | How it was found |
|---|---|---|
| `i2cdetect` empty | Wired through M.2 HAT extension | Bypassed it — device appeared immediately |
| Address on bus 13 | Internal system bus | Bus 13 showed *every* address, including with no sensor attached |
| GPIO 3 reads `lo` | SCL wire in a ground pin | Removed it; the line returned to `hi` |
| Sensor appears then vanishes | Header pins friction-fit, not soldered | Reseating changed behaviour |
| Buzzer, flame sensor both "dead" | Dead breadboard columns | Both worked when wired direct to the header |
| Flame sensor never responds | Potentiometer wiper detached — spins with no end stop | Full pot sweep produced no change on either DO or AO |
| All ADC channels decay together | Floating inputs discharging | CH0 tied to 3.3 V read a steady 1023 — reference was fine |

Two distinct failure classes emerged: **dead connections** and **dead
components**. They look identical from the terminal. What separated them was
checking the module's own LED and wiring direct to the header before trusting
any Pi-side reading.

---

## Layout

```
├── main.py                     collection loop
├── collector/
│   ├── sensors.py              SensorHub — all hardware access
│   └── db.py                   PostgreSQL writes, alert thresholds
├── db/schema.sql               tables and indexes
├── infra/docker-compose.yml    Postgres, pgAdmin, Grafana
├── ml/anomaly.py               Isolation Forest
├── scripts/
│   ├── deploy.sh               one-command setup
│   ├── install-service.sh      systemd unit
│   └── calibrate.py            MQ baseline capture
├── tests/test_sensors.py       standalone verification
└── docs/                       build guide, dashboard reference, video guide
```
