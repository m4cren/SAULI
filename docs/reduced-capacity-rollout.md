# SAULI reduced-capacity HX711 rollout — December 2026

## Scope
Temporary supervised testing configuration for SAULI-LSPUSPCC-001 ahead of the February 2027 deployment. Four slots are out of service: P-06, P-08, M-02, M-04. The eight remaining mapped slots are P-01, P-02, P-03, P-04, P-05, P-07, M-01 and M-03. This is a maximum nominal capacity, not a claim that every listed sensor is healthy. The reduced-capacity HX711 build is now the default; the full twelve-channel HX711 build remains explicit. No GPIO assignments were changed.

The medium workflow change threshold is now 4.0 g (previously 8.0); pocket remains 4.0 g; restore floor remains 2.0 g, with existing reverse-edge hysteresis and two fresh telemetry samples. Medium per-slot settings may be 3–10 g; tune only after noise measurements. Uncalibrated bench grams are approximate. An unexpected live-sensor failure is not a permitted exclusion. The system cannot detect a placement on a physically unmonitored position: securely block all four positions from user access before operation. Never operate this bench configuration unattended without safety validation.

## Apply in order
1. Take the kiosk out of service, close both doors, verify no active workflow, empty the four positions physically and reconcile their records. Export/backup the database and preserve the existing configuration and credentials. The earlier Cloudflare 526/Supabase Unhealthy problem must be resolved before applying SQL. Do not reset the database.
2. Review the database migration history. Apply only unapplied migrations in chronological order; the new `supabase/migrations/202612120001_sauli_eight_sensor_bench_completion.sql` requires the prior migrations. It will abort if a slot is reserved/occupied, missing/inactive, or the unit has an unfinished hardware transaction. In Supabase SQL Editor run the new file only if previous migrations were applied. Inspect the status afterward:

```sql
select s.code, s.status, s.current_found_item_id
from public.storage_slots s
join public.sauli_units u on u.id=s.unit_id
where u.unit_code='SAULI-LSPUSPCC-001' and s.is_active
order by s.code;
```

All four disabled codes must be `out_of_service` with no assigned item. They remain visible on the admin map. Existing allocation logic only reserves `available` slots.

3. On the workstation, copy the reviewed changes into the existing checkout (do not overwrite private `.env` files). In `firmware/esp32-weight`, flash the reduced-capacity bench environment using your actual COM port:

```powershell
pio run -e esp32-s3-n16r8-hx711-bench -t upload --upload-port COM6
```

4. Update the existing Pi checkout at `/home/sauli/sauli` using your normal Git deployment or secure file transfer. Preserve the installed configuration; edit only the following keys in `/etc/sauli/hardware.json` (make a protected backup first):

```json
"hx711_pocket_change_threshold_g": 4.0,
"hx711_medium_change_threshold_g": 4.0,
"hx711_restore_threshold_g": 2.0,
"hx711_stable_telemetry_samples": 2
```

If `hx711_slot_thresholds_g` contains medium overrides greater than 4.0, remove or adjust those overrides for M-01 and M-03 if you want the 4 g global setting to take effect. Keep other settings and credentials unchanged. Confirm `sensor_simulation_enabled` is false. Do not copy the example configuration over the installed configuration.

```bash
sudo nano /etc/sauli/hardware.json
/home/sauli/.venvs/sauli-pi-hardware/bin/python -m pip install -e /home/sauli/sauli/services/pi-controller
sudo systemctl restart sauli-pi-hardware.service
curl -fsS http://127.0.0.1:8765/state
journalctl -u sauli-pi-hardware.service -n 100 --no-pager
```

5. Rebuild/redeploy the existing Next.js frontend (hardware-debug now reads the disabled status from ESP telemetry, and uses a 4 g medium display threshold). No FastAPI application source change is needed; the SQL function handles the changed completion policy.
6. Keep the unit unavailable to general users while doing physical acceptance tests. Confirm all eight enabled channels are ready and all four masked channels report `ready:false`, `fault:"disabled"`, and no presence observation. Check P-02 particularly if its GPIO18 has been unreliable. Any unexpected fault must be repaired or handled by a separately reviewed exclusion, not ignored.

## Acceptance tests before February deployment
- On each active slot, test stationary noise, 3/4/5/7/10 g measured changes, representative items and front/center/back placement. Record measured deltas and false detections; 4 g threshold is not a promise to detect a 4 g physical object without calibration. Test idle drift, simultaneous movement and vibration.
- Verify correct deposits and retrievals; wrong placement/lift warning, buzzer and reverse-change restoration; removal after provisional success; closed-reed finalization; one retrieval log and correct matching job. Run repeated and multi-slot tests. No user can access disabled compartments; their LEDs remain off and no allocation targets them.
- Disconnect an enabled sensor or reboot ESP during a workflow: no unverified transaction may finalize. Confirm recovery, pending completion queue behavior and safe output handling. Test Supabase disconnect and recovery independently, and verify the next legitimate transaction succeeds.
- Before unattended release, validate driver and solenoid duty-cycle ratings, emergency/manual access, thermal behavior, power-loss recovery, authorization, privacy, and data backup. Log actual pass/fail evidence with the assembled cabinet.

## Re-enabling repaired slots
Do not merely change the firmware mask or mark a slot available while it is physically disconnected. For the full twelve-channel build, first repair and test all sensors with the kiosk offline. Then flash `esp32-s3-n16r8-hx711`, confirm all 12 channels healthy and reconcile database occupancy. In a separately reviewed maintenance transaction, mark only empty, verified `out_of_service` positions available. The new finalization function still accepts normal full-sensor evidence; if returning only a subset to service, revise and test the exact allowlist in both Pi and SQL before opening the unit. Never run a reset to re-enable slots.
