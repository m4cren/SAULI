# SAULI ESP32-S3 weight controller

One ESP32-S3 reads the 12 HX711 DOUT pins with a **single shared GPIO47 clock**. `src/main.cpp` lists every DOUT pin and slot. The Arduino/PlatformIO target is an ESP32-S3 N16R8 (16 MB flash, 8 MB octal PSRAM); confirm the board markings and USB port before flashing.

```bash
python3 -m pip install --user platformio
cd firmware/esp32-weight
python3 -m platformio run
python3 -m platformio device list
python3 -m platformio run -t upload --upload-port /dev/ttyACM0
python3 -m platformio device monitor --port /dev/ttyACM0 --baud 115200
```

Change the port to the one actually listed. Native USB CDC is for human debug. `Serial1` is the Pi protocol at 115200 8N1: ESP RX GPIO44 receives Pi BCM14 TX; ESP TX GPIO43 sends to Pi BCM15 RX. Share ground and use 3.3 V TTL.

UART frames are newline-delimited JSON, version `v:1`, max 4096 bytes. The ESP sends `hello` and 350 ms `telemetry`; it answers `ping` with `pong` and `status` with telemetry. Pi-to-ESP `command` accepts `tare`, `calibrate`, lighting guidance, and `set_door_states`. The Pi refreshes both pocket and medium reed states every three seconds. Missing, unknown, or older-than-seven-second door state turns the affected compartment LEDs off. Calibration also needs `reference_grams` from a known test weight. A duplicate ID is acknowledged without reapplying it. All sensor channels publish signed 24-bit raw readings, readiness/fault, and calibrated grams when available, otherwise bench estimates; raw occupancy is always null. Missing sensors report `not_ready`; a fault does not count as a removal. The last eight command IDs are retained in RAM only, so **do not replay commands after reboot**. The Pi does not currently forward remote calibration commands.

Compartment LEDs are driven only through the SN74HC595 chain (DATA GPIO1, CLOCK GPIO2, LATCH GPIO21) and AO3400A low-side MOSFETs, with LED positive connected directly to 5 V. The fixed mapping is bits 0-7 for P-01..P-08 and bits 9-12 for M-01..M-04; bits 8 and 13-15 are always zero. A closed pocket reed masks bits 0-7, a closed medium reed masks bits 9-12, and each bank is independent. Closing or losing a reed state also discards that bank's cached modes, so reopening cannot resurrect an old command. The removed AO4407A + 2N2222 bank gates were Raspberry Pi BCM16/20 outputs, not ESP32 pins; the Pi service no longer claims them and leaves them high-impedance. No physical polarity or installed hardware behavior has been verified by repository tests.

Each newly enabled `NORMAL_BLINK` compartment begins with an immediate ON
pulse and then alternates 650 ms ON / 650 ms OFF. Repeated `set_all_lights`
watchdog refreshes with the same mode retain the original phase. This firmware
change requires reflashing the ESP32; Pi-only updates cannot change the old
global blink timing.

The HX711 reader waits for **all enabled channels** to signal ready before one shared 25-pulse train (24 data bits plus channel A gain 128). It keeps clock LOW between reads. If any enabled module is absent or unready, the group pauses and eventually reports `not_ready`. Inspect all raw/ready values during bench bring-up; validate load cells and shared clock before enabling a live door workflow. Do not trust item-change thresholds until each load cell has been mechanically tested and calibrated with a known weight.

## HX711-only firmware

The default build is `esp32-s3-n16r8-hx711-bench` (eight sensors).
`esp32-s3-n16r8-hx711` is the explicit full twelve-sensor build for after repairs.
There is no alternate item sensor firmware. Door reed switches remain on the Pi.

Wiring is unchanged: all 12 HX711 `PD_SCK/CLK` share ESP GPIO47. Each HX711
`DOUT/DT` uses its assigned HX711 input GPIO in this exact order:

| Slot | ESP DT GPIO | Slot | ESP DT GPIO |
| --- | ---: | --- | ---: |
| P-01 | 40 | P-07 | 5 |
| P-02 | 18 | P-08 | 9 |
| P-03 | 17 | M-01 | 14 |
| P-04 | 15 | M-02 | 13 |
| P-05 | 7 | M-03 | 12 |
| P-06 | 6 | M-04 | 11 |

### Hardware acquisition and boot tare

All enabled HX711 chips are clocked together in one 25-pulse cycle. The
firmware **waits until every enabled DOUT is LOW** before clocking, to avoid
corrupting an unready chip on the shared CLK net. If one chip is absent or
stuck unready, the group stops acquiring and reports `not_ready` (fail-closed).
**Do not enable single-channel acquisition against the connected 12-module
cabinet without isolating other modules on that shared CLK net.** To test just
one HX711 on a *separate bench setup*, temporarily override
`SAULI_HX711_ENABLED_MASK=0x0001` in an additional local build configuration;
this must not be used for a complete live cabinet.

On every HX711 boot, the ESP collects six readings with a sufficiently small
raw spread as the startup tare, including any item already present. It does
not save this tare in flash. Saved per-slot **counts per gram** calibration
factors survive reboot. The ESP then reports raw counts and **signed relative
grams**, not boolean occupancy. Zero after boot does **not** mean empty.

### Bench calibration (do not use during an authorized workflow)

Run `pio run -e esp32-s3-n16r8-hx711-bench -t upload --upload-port COM6`
(or your actual port) to flash the bench firmware. Later, use
`pio run -e esp32-s3-n16r8-hx711 -t upload --upload-port COM6` only after
bench calibration and complete testing. An ordinary `pio run` or upload with
no environment selection uses the current eight-sensor HX711 build.

All enabled sensors must be connected and ready. **Temporary installation:
P-06, P-08, M-02 and M-04 are disabled, so the bench build enables the other 8 channels
(`SAULI_HX711_ENABLED_MASK=0x055F`).** The normal HX711 production build
continues to require all 12 sensors (`0x0FFF`). Apply the eight-sensor migration and physically block the four disabled positions before a supervised workflow. Unexpected sensor failures cannot prove completion.

For one-sensor bench bring-up, explicitly configure a one-channel
mask on an isolated breadboard, not on the complete shared-clock PCB. Open USB CDC
Serial Monitor at 115200 baud. After stable boot tare, send a line (newline
termination) containing one of the following:

```
STATUS
TARE P-01
CALIBRATE P-01 100
STATUS
```

Run `TARE P-01` with the unloaded platform stationary; then place a known
**100 g test mass** on that compartment and run `CALIBRATE P-01 100`.
The factor is stored in ESP Preferences `sauli-hx711` as `s0`..`s11`.
Repeat for every slot with a known mass; test lightweight items at the front,
center, and back **after** calibration. An unstable signal is a mechanical,
wiring or shared-clock problem—not something to fix by silently reducing the
threshold. To leave bench mode, flash the `-hx711` build (without `-bench`).

### Authorized-workflow change detection on the Pi

The Pi uses the 12 expected boolean occupancies from its existing authenticated
unlock grant; these are *not* derived from zero grams. After GPIO activation and before door opening, it attaches a new baseline for every calibrated, ready HX711 channel.
Only during that workflow, positive changes in an initially empty slot
indicate placement; negative changes in an initially occupied slot indicate
removal. Consecutive fresh, stable telemetry readings are required. A stable reverse-direction change restores the initial state without requiring the original baseline. Existing warning, SOS lighting,
buzzer, reed and completion checks remain on the Pi. If the ESP reboots during
the workflow, the session invalidates instead of automatically retaring and
calling the transaction successful. An idle reboot is supported.

Hardware config keys (Pi's `/etc/sauli/hardware.json`):

```json
"hx711_pocket_change_threshold_g": 4.0,
"hx711_medium_change_threshold_g": 15.0,
"hx711_restore_threshold_g": 2.0,
"hx711_stable_telemetry_samples": 2,
"hx711_slot_thresholds_g": {}
```

These are **initial testing defaults**, not proven thresholds for the actual
platform. Measure the worst-case light-item signal and idle noise and tune
per installation before real use. Pocket thresholds must remain within 3–5 g
and medium thresholds within 3–15 g (including per-slot overrides). The 15 g
medium value is provisional pending physical tests with lightweight items;
the existing reverse-edge requirement is approximately 14.75 g.
The read-only `/hardware-debug` display uses the same 4 g / 4 g
category thresholds; Pi workflow checks use the configured values.
The legacy `hx711_change_threshold_g` single threshold is ignored by the Pi;
use the separate pocket and medium keys above. These settings apply to the single HX711 detector.
Disable `sensor_simulation_enabled` for real sensor testing.

`/hardware-debug` shows only the 12 compartment cards with signed grams
relative to startup tare and simple increased/decreased weight indications.
P-06, P-08, M-02 and M-04 are displayed as temporarily disabled based on firmware telemetry. Direction indicators come from the same Pi movement detector as the kiosk. Sensor calibration with a known mass is still
required before meaningful gram readings appear. The public page cannot tare
sensors or command doors.

**Known constraints:** An unexpected failed/missing sensor prevents verified completion, not authorized door opening.
One HX711 supporting one leg only may produce unreliable readings for objects
far from that leg. Sensor differences across positions and cross-compartment
mechanical forces need physical tests. Warning response time depends on UART
telemetry rate and required stable samples. New database records use HX711 provenance; historical records are retained unchanged.

When mechanical tests establish different sensitivities, use
`hx711_slot_thresholds_g` for individual overrides, for example
`{"P-01": 3.0}`. Each threshold must be greater than the restore threshold.
Do not lower thresholds until stationary noise and worst-case placement are
measured with the installed platform and fans running.
