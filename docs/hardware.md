# SAULI cabinet hardware map

The cabinet has 12 mapped positions: P-01–P-08 for pocket-size items and M-01–M-04 for medium-size items. P-09, P-10, and M-05 remain for history or unresolved items and are not assigned to new deposits.

The ESP32-S3 reads HX711 load cells with a shared GPIO47 clock. HX711 DT GPIOs: P-01=40, P-02=18, P-03=17, P-04=15, P-05=7, P-06=6, P-07=5, P-08=9, M-01=14, M-02=13, M-03=12, M-04=11. The 74HC595 DATA/CLOCK/LATCH GPIOs are 1/2/21. IC1 B1–B8 map to P-01–P-08 (bits 0–7); IC2 B2–B5 map to M-01–M-04 (bits 9–12). IC2 B1/bit 8 is unused. HX711 is the only item sensor mode; the magnetic door reeds remain on the Pi.

The Pi BCM map is main light 24, buzzer 17, medium solenoid 23, pocket solenoid 27, medium door reed 8, pocket door reed 7, pocket light bank gate 16, medium light bank gate 20, and UART TX/RX 14/15. GPIO3 is reserved for the OS power-button shutdown overlay. Earlier wiring plans used BCM24 for the medium solenoid and BCM17 for the main light; check and correct real wiring before enabling outputs. No two consumers may own one GPIO. The default `hardware.example.json` disables all output actuation.

See [the installation guide](../instruction.md) for wiring checks, migration order, Pi installation, ESP flashing, and supervised tests. The Pi detects signed weight changes relative to each resting baseline. A boot tare cannot establish occupancy. Only verified local HX711 completion can finalize the database transaction.

Hardware Debug, placement, and retrieval use the same Pi `HX711PresenceSession` detector. Diagnostic logging observes its decisions without changing them. The 12-position map stays intact. P-06, P-08, M-02, and M-04 are intentionally disabled on the reduced bench; they cannot emit weight-change evidence. The other eight positions are monitored, and an unavailable active channel is labeled separately. Logging is off by default. `events` keeps a bounded 30-second in-memory history and writes it to journald when the shared detector accepts an expected or unexpected change, followed by roughly 30 seconds of samples. `trace` additionally writes every live sample and should be used only for short supervised captures. The journal includes calibrated or bench-estimated readings where available; bench estimates are approximate, not per-cell calibrated grams. Existing door, solenoid, and serial events remain in the same journal. Diagnostic records contain no credentials, QR tokens, or personal information.

During an authorized workflow, only sensors behind its selected pocket or medium door can change workflow occupancy or raise item-movement warnings. The other connected sensors remain visible in Hardware Debug and diagnostics; their stable resting references continue to update for a later transaction. Opening the other door is logged as a separate security fault and prevents completion. The authorized slot and its door still require stable post-close sensor verification.

On the Pi, deploy the reviewed commit using the existing repository remote and restart the installed service:

```bash
cd /home/sauli/sauli
git pull --ff-only
/home/sauli/.venvs/sauli-pi-hardware/bin/python -m pip install -e /home/sauli/sauli/services/pi-controller
sudo install -m 0644 services/pi-controller/sauli-pi-hardware.service /etc/systemd/system/sauli-pi-hardware.service
sudo systemctl daemon-reload
sudo systemctl restart sauli-pi-hardware.service
sudo systemctl status sauli-pi-hardware.service --no-pager
```

Activate bounded event capture, monitor, and export the journal:

```bash
sudo install -d -m 0755 /etc/systemd/system/sauli-pi-hardware.service.d
printf '[Service]\nEnvironment=SAULI_HX711_DIAGNOSTICS=events\n' | sudo tee /etc/systemd/system/sauli-pi-hardware.service.d/weight-diagnostics.conf
sudo systemctl daemon-reload
sudo systemctl restart sauli-pi-hardware.service
sudo journalctl -u sauli-pi-hardware.service -f -o short-iso
sudo journalctl -u sauli-pi-hardware.service --since '1 hour ago' -o short-iso --no-pager > /home/sauli/sauli-weight-diagnostics.log
```

For a brief per-frame trace, replace `events` with `trace` in the drop-in and restart. After capture, deactivate verbose logging:

```bash
sudo rm -f /etc/systemd/system/sauli-pi-hardware.service.d/weight-diagnostics.conf
sudo systemctl daemon-reload
sudo systemctl restart sauli-pi-hardware.service
sudo systemctl show sauli-pi-hardware.service -p Environment
```

The last command should show `SAULI_HX711_DIAGNOSTICS=off` from the installed unit. A restart resets the in-memory history; reproduce only after the service is running again. Share the exported log around the event for analysis.

For the temporary December 2026 reduced-capacity HX711 build, see [the eight-sensor rollout](reduced-capacity-rollout.md). Four slots are physically isolated and marked out of service; all 12 remain mapped.
