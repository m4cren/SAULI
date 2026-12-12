# SAULI hardware installation and verification

This guide uses the existing Raspberry Pi 4 checkout at `/home/sauli/sauli`, one ESP32-S3 N16R8, and the 12-position cabinet (P-01–P-08, M-01–M-04). Next.js stays on Vercel, FastAPI stays on its configured HTTPS host, and the Pi runs the kiosk browser and hardware controller. This guide does not reset a database.

## 1. Deploy the compatible application and schema

Commit and push the tested revision on the development PC. Apply pending migrations in filename order; for an existing eight-sensor deployment apply `202612120007_sauli_hx711_only_completion.sql` after reviewing the migration history. It retires legacy presence RPCs and makes verified Pi HX711 completion authoritative. Keep the cabinet offline, finish pending transactions and preserve durable Pi queues before upgrading. Do not rerun applied migrations or reset data. Keep the existing device authentication, direct hardware configuration and `HARDWARE_TEST_ENABLED=false`.

On the Pi, preserve any local edits shown by `git status` before pulling. Do not clone over the existing checkout.

```bash
ssh sauli@sauli-lspuspcc
cd /home/sauli/sauli
git status --short
git pull --ff-only origin main
ls firmware/esp32-weight services/pi-controller
```

## 2. Audit wiring before enabling outputs

These are **Pi BCM** assignments in the current controller. BCM24 main light and BCM17 buzzer are the requested targets. An older plan used BCM24 for the medium solenoid and BCM17 for the main light. The current map uses BCM23 for the medium solenoid and BCM27 for the pocket solenoid. Check the actual installed wires against this table; if a solenoid is still wired to BCM24, leave outputs disabled until the physical wiring or configuration is corrected. Never put two outputs on one GPIO.

| Pi function | BCM | Physical pin |
| --- | ---: | ---: |
| Main capture light MOSFET | 24 | 18 |
| Warning buzzer MOSFET | 17 | 11 |
| Medium solenoid MOSFET | 23 | 16 |
| Pocket solenoid MOSFET | 27 | 13 |
| Medium door reed input | 8 | 24 |
| Pocket door reed input | 7 | 26 |
| Pocket light bank gate | 16 | 36 |
| Medium light bank gate | 20 | 38 |
| UART TX / RX | 14 / 15 | 8 / 10 |
| OS power button | 3 | 5 |

Check BCM8/7 against SPI0 CE0/CE1 ownership. Reeds connect only to Pi GND and their respective inputs, never 5 V or 12 V. GPIO3 shutdown is already working on this unit; preserve its existing overlay and wiring. Pi shutdown does not disconnect the external 12 V supply.

Wire the HX711 data lines to the listed ESP32 GPIOs and the shared clock to GPIO47. Keep the existing load-cell wiring and power configuration.

| Slot | ESP GPIO | Shift output | Bit |
| --- | ---: | --- | ---: |
| P-01 | 40 | IC1 B1 | 0 |
| P-02 | 18 | IC1 B2 | 1 |
| P-03 | 17 | IC1 B3 | 2 |
| P-04 | 15 | IC1 B4 | 3 |
| P-05 | 7 | IC1 B5 | 4 |
| P-06 | 6 | IC1 B6 | 5 |
| P-07 | 5 | IC1 B7 | 6 |
| P-08 | 9 | IC1 B8 | 7 |
| M-01 | 14 | IC2 B2 | 9 |
| M-02 | 13 | IC2 B3 | 10 |
| M-03 | 12 | IC2 B4 | 11 |
| M-04 | 11 | IC2 B5 | 12 |

Shift-register DATA=GPIO1, CLOCK=GPIO2, LATCH=GPIO21. IC1 QH' feeds IC2 SER; both share CLOCK and LATCH, run at 3.3 V, OE LOW, SRCLR HIGH. IC2 B1/bit 8 is unused. Check transistor polarity and output wiring with a meter before attaching lights. The main light, buzzer, solenoids, and fans require external power/driver circuits, not a direct GPIO load. The Pi/ESP UART is 3.3 V TTL, 115200 8N1: Pi TX BCM14 to ESP RX GPIO44, Pi RX BCM15 to ESP TX GPIO43, plus common GND.

## 3. Install and configure the Pi controller

Keep the existing `/etc/sauli/controller.json`, registered device, `/var/lib/sauli/credential`, and Chromium kiosk user service. Do not re-enroll a working kiosk. Use its registered device UUID in `/etc/sauli/hardware.json`.

```bash
sudo apt update
sudo apt install -y git python3-venv python3-pip python3-gpiozero python3-lgpio python3-serial
mkdir -p /home/sauli/.venvs
python3 -m venv --system-site-packages /home/sauli/.venvs/sauli-pi-hardware
/home/sauli/.venvs/sauli-pi-hardware/bin/python -m pip install -e /home/sauli/sauli/services/pi-controller
sudo usermod -aG dialout,gpio sauli
sudo install -d -m 755 /etc/sauli
sudo cp /home/sauli/sauli/services/pi-controller/hardware.example.json /etc/sauli/hardware.json
sudo nano /etc/sauli/hardware.json
```

Log out and back in after changing groups. If the OS needs a different GPIO package, install its compatible package and verify `python3 -c 'import gpiozero, lgpio'`. Run `services/pi-controller/scripts/check_reeds.py` with the hardware service stopped to find each reed's actual closed level. Set `mode` to `real`, the registered `device_id`, both `reed_closed_level` values, and the ESP serial port. Keep `enable_actuators=false` and `output_polarity_verified=false` until every output pin, polarity, coil driver, emergency button, and door has been tested. Those defaults prevent GPIO output actuation. `controller.json` must reference the deployed frontend and backend HTTPS origins and the existing credential file.

In `sudo raspi-config`, disable the serial login shell and enable serial hardware, then reboot. Avoid another UART owner. Install and start one hardware controller:

```bash
sudo cp /home/sauli/sauli/services/pi-controller/sauli-pi-hardware.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now sauli-pi-hardware.service
sudo systemctl status sauli-pi-hardware.service --no-pager
curl -fsS http://127.0.0.1:8765/health
curl -fsS http://127.0.0.1:8765/state
journalctl -u sauli-pi-hardware.service -n 100 --no-pager
```

The public frontend cannot connect to Pi loopback. The controller sends authenticated HX711 workflow evidence to FastAPI. `/hardware-debug` is read-only. Do not run a second controller or use `uvicorn --reload` on the Pi.

## 4. Build and flash the ESP32-S3

Use PlatformIO on the development PC. Replace `COM5` with the detected port and confirm the board is N16R8 before flashing.

```powershell
cd firmware/esp32-weight
python -m platformio run
python -m platformio device list
python -m platformio run -t upload --upload-port COM5
python -m platformio device monitor --port COM5 --baud 115200
```

Firmware defaults to `esp32-s3-n16r8-hx711-bench` (eight enabled channels). Use the full `esp32-s3-n16r8-hx711` environment only after restoring all 12 sensors and database availability. The ESP transmits HX711 readings, never item occupancy. The Pi derives movement from per-slot adaptive baselines. After reboot, a resting value is not proof of occupancy or a new movement. The existing LED guidance and 15-second timeout remain.

The USB Serial Monitor prints boot, HX711 and lighting diagnostics. The Pi UART remains separate from USB Serial Monitor.

## 5. Verify the workflow

Check Pi `/state` and `/hardware-debug` for fresh HX711 telemetry, correct disabled slots, stable baselines and no GPIO faults. With actuators disabled, check each enabled sensor using controlled weight changes. Confirm that stale/offline readings do not become item events or completion evidence. Verify sensor reboot requires a new valid monitoring session.

If a transaction remains in `requires_review`, inspect its command, reed, presence, and incident history before taking action. An authorized administrator may call `POST /api/units/admin/{unit_id}/hardware-review/rearm` with a 20-500 character `reason` only when the door never opened and all guards pass: a fresh Pi and ESP snapshot, all 12 slots matching the database, both reeds closed, no active incident or pending command, and all outputs inactive. The route records the decision and returns the transaction to the pre-unlock state; it does not pulse a solenoid. If a guard fails, leave the transaction blocked and investigate. Do not edit transaction state directly in SQL. A historical Pi output fault remains a blocker until its cause is resolved and a fresh, fault-free controller heartbeat is available.

For attended actuator testing, verify each output pin and polarity with a meter, emergency buttons, driver circuitry, and actual cabinet wiring. Only then set `output_polarity_verified=true` and `enable_actuators=true`, restart the controller, and test bounded door pulses and reed open/close feedback. Keep the separate `HARDWARE_TEST_ENABLED` admin gate false except during authorized manual pulse tests. The command ending does not prove a door opened or locked.

With a test item and empty assigned slot, capture and confirm two photos in `/kiosk`: main light should stay on throughout front and back capture and turn off during QR scanning or idle. Check backend command timestamps and Pi acknowledgments if illumination is delayed. The assigned slot should blink normally. Place the item in that slot while the correct group door is open: the kiosk should show a provisional result, and the slot and item must remain reserved. Remove it again while the door is open: the warning should return. Put it back, close the group door, and wait for a fresh ESP reading; only then should the slot become occupied and the matching job start. On another run, put an item in a wrong available slot: the wrong slot and assigned slot should show SOS and the Pi buzzer should sound. Remove that item, confirm both warnings clear, then place it correctly. Test two wrong slots to ensure clearing one does not clear the other. Also lift an existing item from an occupied slot during a deposit; confirm the wrong slot and assigned slot show SOS until the item is returned.

For retrieval, use an authorized one-time QR pass. Verify the correct slot blinks, wrong-item movement warns, restoration clears the warning, and the intended item removal remains provisional until reed closure and verified post-close evidence. Verify exactly one retrieval record and released slot. Missing HX711 data, a reboot during monitoring or a contradictory occupancy state must not fabricate completion. Supervise these tests.

After a tested software update on the Pi:

```bash
cd /home/sauli/sauli
git status --short
git pull --ff-only origin main
/home/sauli/.venvs/sauli-pi-hardware/bin/python -m pip install -e /home/sauli/sauli/services/pi-controller
sudo systemctl restart sauli-pi-hardware.service
curl -fsS http://127.0.0.1:8765/state
journalctl -u sauli-pi-hardware.service -n 100 --no-pager
```

## Current hardware limits

The backend verifies group-door closure, not individual compartment doors. Weight-change detection cannot identify an object or reconstruct movements that occurred while offline. Verify the actual cabinet, calibration, output safety and physical isolation of disabled slots before unattended use.

## Diagnose a black screen or unexpected kiosk reload

Record the exact time of the event, then compare Chromium and compositor logs with hardware-controller logs. An API error alone does not prove that the hardware service restarted the browser.

```bash
systemctl status sauli-pi-hardware.service --no-pager
journalctl -u sauli-pi-hardware.service -b --no-pager
journalctl --user -b --no-pager
journalctl -b -p warning..alert --no-pager
dmesg -T
vcgencmd get_throttled
free -h
```

Check the kiosk browser's user service and labwc autostart configuration for restarts at the same time. Preserve the logs before rebooting. These checks have not yet been run against the physical Pi in this session.

## One-channel GPIO23/GPIO27 LED test

The optional `solenoid_led_test_channel` in `/etc/sauli/hardware.json` accepts `pocket` or `medium` and rejects pulses to the other channel. It does not make an unverified output safe. With both physical solenoids disconnected, attach a correctly current-limited test LED to the chosen driver output, verify the circuit and polarity with a meter, and use the existing attended admin test command with `HARDWARE_TEST_ENABLED=true` only for the test period. Set `output_polarity_verified=true` and `enable_actuators=true` only after those checks, restart the Pi service, pulse one channel, observe the LED and log, then restore the normal configuration. Never connect an LED directly to a GPIO without a resistor. Do not test GPIO3; its shutdown function is working.
