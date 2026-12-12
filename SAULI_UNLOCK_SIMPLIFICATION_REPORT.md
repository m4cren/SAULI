# SAULI unlock simplification implementation report

Date: 12 December 2026. This report describes changes in the repository. No migration was applied to a live Supabase project, no Pi or frontend was deployed, and no physical cabinet was tested.

## What changed

Deposit now uses one Supabase RPC to reserve the item and authorize the matching door in the same database transaction. Retrieval uses one RPC to validate the QR and authorize the matching door. FastAPI signs and sends the existing authenticated direct command to the Pi before responding to the kiosk. The kiosk no longer makes a second HTTP request for the first unlock. An authorization failure rolls back the new reservation or QR validation; a later hardware transport failure leaves the committed item/session recoverable through the guarded retry endpoint.

The Pi validates command identity, signature, selected slot and bank, closed reed, real/verified outputs, replay ID, and solenoid mutual exclusion. It does not use `iat`, `exp`, or `expires_at` for direct door commands, so Windows and Pi clocks need not match. It activates BCM27 for a pocket slot or BCM23 for a medium slot and starts the buzzer chime. Sensor monitoring is initialized after GPIO activation. Missing ESP32 telemetry, unavailable HX711, incomplete monitoring baseline, and unrelated compartment occupancy do not veto actuation. An incomplete baseline cannot produce local completion evidence. Existing directional movement, wrong-item warnings, restoration, LEDs, local completion queue, and safe hold timeout remain.

## Modified files

| Area | Files |
|---|---|
| Additive SQL migration | `supabase/migrations/202612120003_sauli_atomic_unlock_dispatch.sql` |
| FastAPI transport and repositories | `services/api/app/integrations/direct_hardware.py`; `services/api/app/repositories/supabase_found_items.py`; `services/api/app/repositories/supabase_kiosks.py` |
| FastAPI routes, services and schemas | `services/api/app/routes/found_items.py`; `services/api/app/routes/retrieval_sessions.py`; `services/api/app/services/found_items.py`; `services/api/app/services/retrieval_sessions.py`; `services/api/app/schemas/found_items.py`; `services/api/app/schemas/retrieval_sessions.py` |
| Pi | `services/pi-controller/src/sauli_pi/hardware_service.py` |
| Kiosk | `frontend/libs/api/sauli.ts`; `frontend/app/kiosk/_hooks/useKioskFlow.tsx`; `frontend/app/kiosk/_hooks/kioskUnlockStatus.ts`; `frontend/app/kiosk/_components/DoorUnlockNotice.tsx`; `frontend/app/kiosk/_components/PlacementScreen.tsx`; `frontend/app/kiosk/_components/ItemLocationScreen.tsx` |
| Regression tests | `services/api/tests/test_direct_hardware.py`; `services/api/tests/test_integration.py`; `services/api/tests/test_multi_unit.py`; `services/api/tests/test_retrieval_sessions.py`; `services/api/tests/test_storage_slots.py`; `services/pi-controller/tests/test_direct_commands.py`; `services/pi-controller/tests/test_hx711_presence.py` |

`SAULI_SYSTEM_ANALYSIS.md` was already present as an untracked report from the prior investigation and was not changed in this implementation. No tables, foreign keys, storage slots, or bucket definitions were changed, so `supabase/reset_sauli_data.sql` did not need an update under `AGENTS.md`.

## Updated execution paths and removed dependencies

**Deposit:** kiosk confirm → FastAPI authenticates kiosk → uploads two images → `sauli_reserve_and_authorize_unlock` atomically reserves slot and creates authorization → FastAPI signs the existing grant → FastAPI POSTs `/v1/commands` to the private Pi → Pi activates selected solenoid → FastAPI returns accepted/unavailable status and rejection code → kiosk polls physical and transaction state. A transport error after the atomic RPC does not release the reserved item or cause a second pulse.

**Retrieval:** kiosk QR validation → FastAPI authenticates kiosk → `sauli_validate_and_authorize_retrieval` atomically validates QR and creates authorization → FastAPI signs and dispatches → Pi activates selected solenoid → kiosk polls movement, closure, and finalization. QR authorization failures roll back validation, so the QR is not consumed by a failed authorization attempt.

The ordinary path has **no second browser unlock POST**, **no Supabase RPC after the combined reservation/validation and authorization RPC**, and **no Pi `/v1/state` preflight**. The database RPC still performs legitimate device/unit/assignment checks and constructs an expected-state snapshot for later monitoring. The former requirement that exactly 12 active slot records exist was removed from pre-unlock authorization. Pi actuation no longer validates the 12-row occupancy baseline or any ESP32/HX711 live state. The four disabled codes remain prohibited as unlock targets; slot assignment still excludes their `out_of_service` records. The existing private bearer and signed command remain; FastAPI alone creates and dispatches the grant, and no grant is returned to or accepted from the browser.

**Guarded retry:** the existing `request-unlock` endpoints remain for an acknowledged pre-activation rejection. They re-authorize through Supabase and use narrow existing recovery functions if a prior transaction is in review. A previously consumed/uncertain command ID is not blindly pulsed again. Proven old HX711 pre-activation rejections can use the existing `sauli_recover_direct_preactivation_hx711` function; real or uncertain physical access still requires supervised review. The new migration expands definitive no-activation result codes that clear a command ID, while ambiguous hardware/replay failures continue to require review.

## Remaining conditions that prevent GPIO activation

- Missing/invalid kiosk session, inactive or nonprimary device/unit, invalid item assignment or retrieval session, busy transaction owned by another workflow, active hardware incident, or review state that cannot be safely recovered.
- Missing private Pi endpoint, failed private bearer authentication, invalid/replayed grant, uncertain previous delivery, Pi not ready or in simulation mode.
- Disabled actuator or unverified output polarity, forbidden test channel, assigned disabled slot, wrong door bank, selected reed open/unknown, concurrent solenoid or door workflow, unwritable replay reservation, or GPIO failure.
- An already activated command may still yield a later failure. Inspect the Pi's `last_unlock.activated_at` and the command ID before any retry. Do not infer “no physical access” from a 409 alone.

ESP32 disconnection, missing/stale telemetry, HX711 readiness/calibration, weight values, and unrelated slot occupancy are no longer pre-activation gates. They can leave **sensor verification pending** after physical access. Missing database synchronization after valid actuation does not re-trigger GPIO and does not prevent Pi hold timeout or local deactivation.

## Kiosk behavior

Initial confirmation and QR validation wait for FastAPI's dispatch result. Rejection codes appear as `Door unlock failed (CODE)`; authorization errors also retain their codes when the initial RPC is rolled back. Review state says staff review is required and no longer says final verification failed before a door opens. HX711 screens use weight movement wording instead of switch/HIGH/LOW labels. Door open, movement, wrong-item warning, closure, sensor verification, and synchronization continue to use their existing distinct phase data. The guarded retry button remains hidden during review.

## Supabase migration requirement

Apply `202612120003_sauli_atomic_unlock_dispatch.sql` **before deploying the new FastAPI backend**. It depends on all prior migrations, particularly `202612120001` and `202612120002`. It redefines `sauli_authorize_workflow_unlock` without the exact-12 pre-unlock check, redefines `sauli_record_direct_unlock_result` with more definitive pre-activation codes, and adds two service-role-only combined RPCs. It does not alter tables, item records, occupied slots, or incident rows. It does not run the reset script. A live migration must be reviewed against the current function definitions and applied migration history first. If the earlier eight-sensor migration was not applied, resolve its preflight conditions with the cabinet offline; do not force it or reset data.

## Automated verification

| Check | Result |
|---|---|
| Python API and Pi tests: `pytest api/tests pi-controller/tests -q --import-mode=importlib` with service paths on `PYTHONPATH` | **295 passed**, 61 warnings (mainly dependency deprecations) |
| Frontend full Node test command from `frontend/package.json` | **58 passed** |
| Focused kiosk tests after final wording changes | **25 passed** |
| TypeScript `tsc --noEmit` | Passed |
| `git diff --check` | Passed; only Git line-ending notices |

New regression coverage asserts atomic authorization can dispatch without another Supabase RPC or Pi state read, an incomplete monitoring baseline still allows a signed Pi command to activate GPIO, and direct door activation succeeds with the Pi clock one year behind or ahead for both banks and both workflows. Existing tests cover offline/missing/stale/faulted/HX711 telemetry, disabled targets, signed grant rejection, replay behavior, wrong movement/restoration, closure, and persistence paths. These are simulated GPIO tests. No live SQL execution or physical solenoid test was performed.

The Pi replay file now retains every direct command ID instead of evicting entries after 256 commands. If an existing replay file is corrupt or unreadable, the hardware service fails startup. Keep the replay file at its configured persistent path across deployments and do not clear it: a deleted history cannot prove that an old signed command was already used. Monitor its storage use as command volume grows.

## Exact deployment commands

**Sequence:** take the cabinet out of public service and physically verify both doors/slots; review and apply the migration; deploy/restart the Pi hardware service first, because it accepts both old and new signed commands; deploy/restart Windows FastAPI; build/deploy frontend; perform supervised physical acceptance tests. Preserve private configuration and credentials. The commands below do not copy example configs or print tokens.

### Supabase migration from the Windows repository root

```powershell
Set-Location 'C:\Users\renre\webDev\sauli'
supabase migration list
supabase db push --dry-run --remote
supabase db push --remote
```

Use the linked production project only after confirming its identity and migration history. If `supabase` CLI is unavailable or history was maintained manually, apply only unapplied SQL files in order via Supabase SQL Editor. Do not run `supabase db reset --linked` or either SAULI reset script. Verify `202612120003` appears in migration history before starting the new API.

### Windows FastAPI backend

```powershell
Set-Location 'C:\Users\renre\webDev\sauli'
git rev-parse HEAD
.\services\.venv\Scripts\python.exe -m pip install -r services\requirements.txt
Set-Location '.\services\api'
..\.venv\Scripts\python.exe -m uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Stop the existing backend process under its actual service manager first and restart that same manager using this checkout/venv. The command shown launches a foreground backend; it is not a substitute for the deployed service definition. Confirm the running interpreter imports `app.main`, `app.repositories.supabase_kiosks`, and `app.integrations.direct_hardware` from the updated checkout. Do not print `.env` or `HARDWARE_DIRECT_DEVICES` tokens.

### Raspberry Pi hardware service

```bash
git -C /home/sauli/sauli fetch
git -C /home/sauli/sauli pull --ff-only
git -C /home/sauli/sauli rev-parse HEAD
/home/sauli/.venvs/sauli-pi-hardware/bin/python -m pip install -e /home/sauli/sauli/services/pi-controller
sudo systemctl daemon-reload
sudo systemctl restart sauli-pi-hardware.service
systemctl show sauli-pi-hardware.service -p ExecStart -p WorkingDirectory -p MainPID
/home/sauli/.venvs/sauli-pi-hardware/bin/python -c 'import sauli_pi.hardware_service as h; print(h.__file__)'
curl -fsS http://127.0.0.1:8765/health
curl -fsS http://127.0.0.1:8765/state | jq '{pi,door_workflow,last_unlock,hx711_monitor_error,esp:{connection:.esp.connection,sensor_mode:.esp.telemetry.sensor_mode}}'
```

Confirm the service's effective `/etc/sauli/hardware.json` still has direct transport, real mode, verified active-HIGH outputs, correct device ID, enabled actuators, and the existing threshold settings. Inspect selected keys only; do not print `direct_api_token`. No ESP32 firmware change or upload is required by this patch.

### Next.js frontend

```powershell
Set-Location 'C:\Users\renre\webDev\sauli\frontend'
npm.cmd ci
npm.cmd run build
npx.cmd vercel --prod
```

Use the already-linked Vercel project and its existing environment settings; verify production deployment Git SHA and API URLs afterward. `NEXT_PUBLIC_*` variables are embedded at build time, so a backend-only restart will not update kiosk wording. Do not display private deployment environment values.

## Remaining runtime uncertainties

The original 409 body was not supplied, so this implementation cannot prove which deployed gate caused it. A successful Git pull does not prove the running Pi virtualenv, Windows backend process, Supabase migration, Vercel build, or ESP32 firmware matches this checkout. The current eight-channel bench migration has strict preflight checks and may not have applied if an earlier transaction remained active. The actual solenoid driver, lock mechanics, reed polarity, buzzer, thermal duty cycle, and safe hold/release behavior require supervised physical tests before campus release. A persistent review state tied to actual or uncertain access still requires the existing operator recovery process; it must not be silently cleared.
