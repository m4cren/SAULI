# Pre-unlock HX711 baseline recovery

The `sauli-reliability-test.log` capture shows P-07 retrieval command
`a413dc0e-8976-45b8-95f8-dba349a5ef94` received at 19:21:35.489 and
rejected as `hx711_baseline_unstable` at 19:21:35.490. The old pre-unlock gate
checked the shared monitor once. The capture does not include slot-level
readings at that instant, so it cannot identify the unstable channel.

Direct placement and retrieval now wait up to five seconds, without blocking
the ESP telemetry loop, for fresh stable references from every enabled sensor
behind the authorized door. The door remains locked while waiting. Each new
sample rechecks the group; a temporarily unready sensor can rejoin the idle
monitor and settle. The Pi logs `hx711_baseline_wait`,
`hx711_baseline_ready`, and `hx711_baseline_timeout` with the slot, reason,
telemetry age/sequence, settled and required sample counts, and sensor fault.
It also rechecks the signed grant and physical interlocks before activating
the solenoid. A timeout records a definitive pre-activation failure, leaves the
transaction safe for a new authorization, and offers the kiosk Retry action.
The API allows eight seconds for a command containing this wait. Database
authorization, signed grant matching, and persisted Pi command replay checks
prevent a timed-out command from becoming a later duplicate unlock. The Pi
does not depend on wall-clock agreement with the API.

The kiosk displays **Preparing compartment...** during stabilization and
keeps the door closed. It suppresses polling results started during a Retry so
an older response cannot replace the retry state. The unchanged shared HX711
detector supplies session-relative references and retains post-close sensor
verification. No thresholds, calibration, slot mappings, firmware, or database
schema changed. P-06, P-08, M-02, and M-04 remain disabled. No ESP32 reflash
or Supabase migration is required. A sensor that stays unstable for five
seconds still cannot unlock; inspect its new diagnostic reason and retry only
after it settles.

## Deployment

Commit and push the reviewed revision through the existing Git remote. Deploy
the FastAPI backend first so it recognizes a baseline timeout as a safe
pre-activation rejection. Set these variables to the existing checkout,
virtualenv Python, and systemd service on the API host:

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

If the existing API environment explicitly sets
`HARDWARE_DIRECT_TIMEOUT_SECONDS`, set it to `8` and restart the service. The
command request uses a minimum eight-second timeout even if that environment
value is still `4`; shorter state-read timeouts remain configurable.

On the Raspberry Pi:

```bash
cd /home/sauli/sauli
git pull --ff-only
/home/sauli/.venvs/sauli-pi-hardware/bin/python -m pip install -e /home/sauli/sauli/services/pi-controller
sudo systemctl restart sauli-pi-hardware.service
sudo systemctl status sauli-pi-hardware.service --no-pager
sudo journalctl -u sauli-pi-hardware.service -f -o short-iso
```

The Pi uses the five-second default without editing `/etc/sauli/hardware.json`.
To set it explicitly, add `"hx711_baseline_wait_seconds": 5.0` to that
JSON file and restart the service. Accepted values are 1 through 5 seconds.
Keep the existing active and disabled compartment configuration unchanged.

Deploy the linked Vercel frontend from the updated checkout:

```bash
cd frontend
npm ci
npm test
npm run build
npx vercel --prod
```
