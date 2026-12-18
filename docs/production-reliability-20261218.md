# December 18 cabinet reliability update

## Evidence and changes

- At 14:46:35, M-03 removal crossed the configured 15 g threshold and the shared HX711 detector marked the slot empty. A short closing vibration at 14:46:39 reduced the instantaneous difference to 13.930 g without a stable return edge. The provisional retrieval gate previously rechecked the full threshold on every frame, so it revoked success and started the buzzer/SOS. Provisional success now follows the detector's stable occupancy transition. The final gate still requires a fresh, stable post-close reading that clears the configured threshold against both session and occupied references. A stable return cancels provisional success. The captured sequence is replayed in the Pi tests.
- The 14:44 M-03 placement produced a sustained change near 14 g, below the configured 15 g medium threshold, until it reached 15.657 g and was accepted. The earlier stationary M-03 replay spans 16.056 g in bench estimates, so the threshold was not lowered. Before considering a per-slot override, check tray contact, cable strain, object position, and sensor noise with known masses at center and corners. Compare raw counts, calibrated response, idle noise, and the lightest intended item with the door open and closed. Bench estimates are not calibrated grams.
- The latest capture contains 880 LED transmissions, 863 matched acknowledgments, and 17 recorded timeouts. Typical acknowledgments were below roughly 0.5 s. A timeout can also represent an acknowledgment processed late by the Pi's serial loop. The Pi now records late acknowledgments without first misclassifying them, replaces stale pending commands, checks short UART writes, serializes door-state and guidance policy transmissions, and retries an unacknowledged current command at most twice (0.8 s apart) with the same ID. Superseded commands are never retried. Firmware duplicate-ID handling keeps the existing immediate-ON blink phase intact. The ESP door-state watchdog still receives its 3 s refresh; guidance keeps its 5 s refresh.
- Previously, direct mode could energize a solenoid before a stable session monitor existed. Unlock requires fresh ESP telemetry and settled samples from every enabled sensor behind the authorized door. The monitor is attached before GPIO activation. A subsequent reliability fix waits up to five seconds for an unstable reference and offers safe retry after timeout; see [pre-unlock baseline recovery](pre-unlock-baseline-recovery-20261218.md). Detaching a transaction clears settled-sample credit, so the next transaction needs a new quiet reference. The pre-unlock stability gate checks the selected door's sensors; other-door telemetry remains visible in Hardware Debug. Database occupancy remains authoritative, and no absolute item weight is stored.
- Sensitive document results now use a physical description assembled from allowed type, colors, material, and condition. The claimant API downloads the private original server-side and returns only a 12-by-8-color-block JPEG preview with metadata removed. It never issues a signed original URL for sensitive results. At most 128 redacted previews are cached for five minutes per API process; originals are never cached. Search comparison evidence and returned match explanations exclude identifying fields. Originals remain private for authorized staff; claimant ownership verification is unchanged. A preview is omitted if private storage is unavailable or the image cannot be decoded.

These changes apply to all enabled pockets and medium compartments. P-06, P-08, M-02, and M-04 remain disabled. Thresholds, calibration, GPIO mapping, and firmware are unchanged. The image preview intentionally obscures text and faces; its coarse silhouette may be insufficient for some claimants. Physical testing is still needed to confirm the M-03 lightweight response and LED timing on the cabinet.

## Deploy

First commit and push the reviewed revision through the normal Git remote. No database migration or ESP32 reflash is required for this update. If the earlier immediate-ON blink firmware is not yet on the ESP32, flash that previously reviewed firmware separately before testing its blink behavior.

On the Raspberry Pi:

```bash
cd /home/sauli/sauli
git pull --ff-only
/home/sauli/.venvs/sauli-pi-hardware/bin/python -m pip install -e /home/sauli/sauli/services/pi-controller
sudo systemctl restart sauli-pi-hardware.service
sudo systemctl status sauli-pi-hardware.service --no-pager
sudo journalctl -u sauli-pi-hardware.service -n 100 --no-pager
```

On the existing FastAPI host, set the three values to its current checkout, virtualenv Python, and service name (the repository does not define a production API systemd unit):

```bash
export SAULI_API_REPO=/absolute/path/to/sauli
export SAULI_API_PYTHON=/absolute/path/to/existing/api-venv/bin/python
export SAULI_API_SERVICE=your-existing-fastapi.service
git -C "$SAULI_API_REPO" pull --ff-only
"$SAULI_API_PYTHON" -m pip install -r "$SAULI_API_REPO/services/requirements.txt"
PYTHONPATH="$SAULI_API_REPO/services/api" "$SAULI_API_PYTHON" -m pytest -q "$SAULI_API_REPO/services/api/tests"
sudo systemctl restart "$SAULI_API_SERVICE"
sudo systemctl status "$SAULI_API_SERVICE" --no-pager
```

Deploy the linked Vercel project from the updated checkout:

```bash
cd frontend
npm ci
npm test
npm run build
npx vercel --prod
```

For a supervised capture of LED timing and weight decisions on the Pi:

```bash
sudo install -d -m 0755 /etc/systemd/system/sauli-pi-hardware.service.d
printf '[Service]\nEnvironment=SAULI_LED_DIAGNOSTICS=events\nEnvironment=SAULI_HX711_DIAGNOSTICS=events\n' | sudo tee /etc/systemd/system/sauli-pi-hardware.service.d/reliability-diagnostics.conf
sudo systemctl daemon-reload
sudo systemctl restart sauli-pi-hardware.service
sudo journalctl -u sauli-pi-hardware.service -f -o short-iso
sudo journalctl -u sauli-pi-hardware.service --since '1 hour ago' -o short-iso --no-pager > /home/sauli/sauli-reliability-diagnostics.log
sudo rm /etc/systemd/system/sauli-pi-hardware.service.d/reliability-diagnostics.conf
sudo systemctl daemon-reload
sudo systemctl restart sauli-pi-hardware.service
```

Keep the cabinet supervised for the first placement and retrieval in each door group. The controller now waits for a temporarily unstable reference before unlocking; persistent faults remain locked and can be retried through the normal workflow after inspection.
