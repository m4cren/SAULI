# SAULI system architecture and unlock investigation

Historical investigation snapshot. The direct unlock expiry findings and command examples below describe the prior implementation; see `SAULI_UNLOCK_SIMPLIFICATION_REPORT.md` for the current clock-free direct unlock path.

Repository snapshot investigated: 12 December 2026. This is a source-level investigation; no deployed Pi, API, frontend, ESP32, or Supabase instance was queried. A `200` confirmation followed by `409` unlock is an observed symptom supplied with the request, not a confirmed runtime root cause. Paths and line numbers below refer to this checkout. Older migrations describe historical behavior; the latest applicable function definition takes precedence **only if those migrations were applied successfully**.

## 1. Executive summary

The direct-mode physical path is: authenticated kiosk request → Supabase authorization RPC → signed, expiring grant → authenticated private Pi command → local grant, reed, output, and door-bank checks → BCM27 (pocket) or BCM23 (medium) active-HIGH solenoid. The checked-in Pi direct validator explicitly excludes ESP32 connection, HX711 readiness, calibration, and occupancy from pre-activation checks ([`hardware_service.py:507-537`](services/pi-controller/src/sauli_pi/hardware_service.py), [`hardware_service.py:1134-1177`](services/pi-controller/src/sauli_pi/hardware_service.py)). Thus absence of ESP32 telemetry alone does not explain a **current-code direct-mode** unlock rejection.

The `409` can originate in FastAPI **before the Pi is called**: the authorization RPC returns `WORKFLOW_NOT_READY`, `WORKFLOW_BUSY`, `WORKFLOW_REQUIRES_REVIEW`, or `HARDWARE_NOT_READY`; recovery can also return a `WORKFLOW_*` 409 ([`supabase_kiosks.py:310-426`](services/api/app/repositories/supabase_kiosks.py)). Alternatively it can come from an expired/replayed grant or from a Pi command that returns `status=failed` inside an HTTP **200** response. The private Pi `/v1/commands` route itself returns HTTP 200 for these command failures ([`hardware_service.py:1746-1751`](services/pi-controller/src/sauli_pi/hardware_service.py)); FastAPI then translates the returned code to 409. The supplied access log lacks the response body, so it cannot identify which branch occurred.

The three displayed messages are not one diagnosis. `Placement needs attention` is selected for `requires_review` **or** `warning_active`; `Final verification failed` is hardcoded for `requires_review` regardless of whether the door ever opened; `Waiting for live P-01 switch data` is hardcoded legacy wording whenever `assigned_present === null` ([`PlacementScreen.tsx:15-32`](frontend/app/kiosk/_components/PlacementScreen.tsx), [`kioskUnlockStatus.ts:5-8`](frontend/app/kiosk/_hooks/kioskUnlockStatus.ts)). The combination strongly suggests missing local Pi monitoring plus a review-state response, but the exact 409 code and live state must establish that.

**Highest-priority evidence:** capture the failed `request-unlock` JSON response; read the matching `sauli_hardware_transactions` row and active incidents; read the authenticated Pi state (`last_unlock`, `door_workflow`, `local_warning`, replay result); compare running module paths, effective configuration, firmware mode, and applied migration definitions. Do not reset data or repeatedly authorize unlocks to diagnose the issue.

## 2. Current system architecture

| Component | Role | Evidence |
|---|---|---|
| Next.js kiosk | Captures two photos, analyzes and confirms deposit; validates retrieval QR; requests grant delivery; polls workflow every 350 ms | [`useKioskFlow.tsx:106-147`](frontend/app/kiosk/_hooks/useKioskFlow.tsx), [`useKioskFlow.tsx:255-291`](frontend/app/kiosk/_hooks/useKioskFlow.tsx), [`useKioskFlow.tsx:309-343`](frontend/app/kiosk/_hooks/useKioskFlow.tsx) |
| Next.js kiosk proxy | Same-origin and cookie gate; forwards status and JSON body without changing backend `409` | [`route.ts:5-29`](frontend/app/api/kiosk/[...path]/route.ts) |
| FastAPI | Authenticates kiosk session from Supabase, stores items, validates QR, authorizes/dispatches hardware, maps service errors to JSON | [`kiosk.py:10-25`](services/api/app/auth/kiosk.py), [`main.py:63-74`](services/api/app/main.py) |
| Supabase | Stores items, slots, sessions, unit/device identities, one hardware transaction per unit, incidents, audit events; RPCs reserve/authorize/finalize | [`202611020001...sql:310-345`](supabase/migrations/202611020001_sauli_multi_unit_foundation.sql), [`202611210001...sql:7-137`](supabase/migrations/202611210001_sauli_direct_hardware_transport.sql) |
| Pi direct service | Owns GPIO, validates signed grants, persists command replay state, monitors reeds and weight changes, sends event/completion evidence | [`hardware_service.py:187-275`](services/pi-controller/src/sauli_pi/hardware_service.py), [`hardware_service.py:440-463`](services/pi-controller/src/sauli_pi/hardware_service.py), [`hardware_service.py:1660-1753`](services/pi-controller/src/sauli_pi/hardware_service.py) |
| ESP32 | Emits switch or HX711 telemetry, receives light guidance; no solenoid GPIO ownership | [`main.cpp:35-48`](firmware/esp32-weight/src/main.cpp), [`main.cpp:340-369`](firmware/esp32-weight/src/main.cpp), [`controller.py:41-53`](services/pi-controller/src/sauli_pi/hardware/controller.py) |
| Legacy transport | DB command queue, Pi heartbeat/claim/ack and sensor-first claim gating; remains available if configured | [`supabase_kiosks.py:315-325`](services/api/app/repositories/supabase_kiosks.py), [`hardware.py:200-217`](services/api/app/routes/hardware.py), [`hardware_service.py:1461-1550`](services/pi-controller/src/sauli_pi/hardware_service.py) |

`hardware_transport` defaults to `direct` in FastAPI, and Pi `command_transport` defaults to `direct`; these are independent runtime settings and must agree ([`config.py:71-80`](services/api/app/config.py), [`hardware_service.py:134-136`](services/pi-controller/src/sauli_pi/hardware_service.py)). `GET /api/hardware/public 200` only proves a sanitized status endpoint answered. `GET /api/hardware/workflow 200` only proves the status endpoint answered; its body is needed to interpret the state. Neither proves solenoid activation.

## 3. Complete unlock execution path

### Deposit, from confirmation to BCM output

| Step | File/function and inputs → result | Dependency, validation, failure, state |
|---|---|---|
| 1 | [`useKioskFlow.tsx:255-263`](frontend/app/kiosk/_hooks/useKioskFlow.tsx) `confirmFound()` sends images, analysis, size, UUID idempotency key → `ConfirmedItem` | Requires two files, analysis, storage size; client busy/in-flight guard. |
| 2 | [`sauli.ts:145-155`](frontend/libs/api/sauli.ts) `confirmAndStoreFoundItem()` via [`route.ts:5-26`](frontend/app/api/kiosk/[...path]/route.ts) → backend POST | Same-origin POST and kiosk cookie; proxy passes request/response status. |
| 3 | [`kiosk.py:10-16`](services/api/app/auth/kiosk.py) `get_kiosk_session()` → device/unit | [`supabase_kiosks.py:220-230`](services/api/app/repositories/supabase_kiosks.py) reads browser session, kiosk device, unit: up to **3 Supabase reads**; 403/503 before work. |
| 4 | [`found_items.py:68-118`](services/api/app/routes/found_items.py) `confirm_and_store()` → confirmed item or error | Checks idempotency key and existing item. New item path checks exact images and analysis; [`services/found_items.py:31-72`](services/api/app/services/found_items.py) uploads two images then calls `reserve_sauli_storage_slot`. Existing item path reads its slot. |
| 5 | [`202611020001...sql:310-345`](supabase/migrations/202611020001_sauli_multi_unit_foundation.sql) `reserve_sauli_storage_slot(item,size,unit)` → item + reserved slot | One transactional RPC inserts item, reserves first active available size-compatible slot, inserts events. `NO_AVAILABLE_STORAGE_SLOT`, unit/slot conflicts fail before authorization. Disabled `out_of_service` slots are excluded from assignment. |
| 6 | [`found_items.py:105-118`](services/api/app/routes/found_items.py) calls `enqueue_workflow_unlock(..., authorize_only=True)` → signed grant or `unlock_status=unavailable` | **Any exception is swallowed and logged without its code**. Confirmation still returns 200 with a saved, reserved item. `unlock_status=queued` actually means **authorized, not delivered** in direct mode. |
| 7 | [`supabase_kiosks.py:333-400`](services/api/app/repositories/supabase_kiosks.py) `enqueue_workflow_unlock` invokes `sauli_authorize_workflow_unlock` → authorization envelope; then **always reads Pi `/v1/state`** for a successful authorization; may invoke recovery RPC and repeat authorization | [`202611210001...sql:18-105`](supabase/migrations/202611210001_sauli_direct_hardware_transport.sql) checks active primary device/unit, reserved assignment, transaction/incident state and 12 active slots; locks unit/slot/transaction and upserts `awaiting_door_open`. Pi state read is for recovery detection, not the ordinary door safety check. A Pi state failure can make confirmation `unavailable` despite a committed authorization. |
| 8 | [`direct_hardware.py:37-55`](services/api/app/integrations/direct_hardware.py) `issue_unlock_grant(device,authorization,workflow_id,operation)` → HMAC grant with command ID, device/unit, operation, door, assigned slot, 12 expected slots, expiry | Private endpoint/token must be configured. Default grant TTL is 90 seconds ([`config.py:73-78`](services/api/app/config.py)); SQL's returned 10-second `expires_at` is **not used** for this grant ([`202611210001...sql:99-105`](supabase/migrations/202611210001_sauli_direct_hardware_transport.sql)). |
| 9 | [`useKioskFlow.tsx:269-286`](frontend/app/kiosk/_hooks/useKioskFlow.tsx) immediately POSTs `requestFoundUnlock(item_id,grant)` → `acked` or error | A second HTTP request. On failure, kiosk keeps item assignment and sets `unlockStatus=unavailable`; exact code may be displayed in `DoorUnlockNotice`. |
| 10 | [`found_items.py:121-127`](services/api/app/routes/found_items.py) `retry_placement_unlock()` → `enqueue_workflow_unlock(...grant=...)` | **Again** authenticates kiosk via 3 Supabase reads. With a supplied grant, skips authorization RPC and Pi preflight state, then dispatches. Without one, repeats step 7. |
| 11 | [`direct_hardware.py:57-171`](services/api/app/integrations/direct_hardware.py) verifies grant, reserves in-memory `jti`, POSTs private `/v1/commands`, resolves uncertain delivery via `/v1/state` | Expiry/replay/claim checks occur in FastAPI before Pi. Transport/auth/invalid response cause 503; Pi's JSON `status=failed` is returned to repository. |
| 12 | [`hardware_service.py:1718-1751`](services/pi-controller/src/sauli_pi/hardware_service.py) authenticates private bearer token; Pydantic `DirectCommand`; `execute_direct_command()` | [`hardware_service.py:440-463`](services/pi-controller/src/sauli_pi/hardware_service.py) serializes commands, replays prior result, writes a fail-closed reservation to replay file **before touching output**. If file write fails, no GPIO. |
| 13 | [`hardware_service.py:1097-1161`](services/pi-controller/src/sauli_pi/hardware_service.py) `handle_command(row)` → accepted/rejected | Checks expiry, device, real mode, actuator enable, verified polarity, signed grant, assigned bank, 12 expected rows, disabled-slot policy, closed reed, inactive solenoids, idle/completed/fault workflow, optional test channel. `_start_local_operation()` starts weight monitoring; malformed HX frame is caught and cannot veto GPIO ([`hardware_service.py:539-579`](services/pi-controller/src/sauli_pi/hardware_service.py)). |
| 14 | [`controller.py:120-134`](services/pi-controller/src/sauli_pi/hardware/controller.py) `GPIOController.activate_solenoid(door)` → `.on()` on BCM27 pocket or BCM23 medium | Only Pi owns these pins. Checks other solenoid inactive and selected solenoid not already active; active-HIGH real outputs required. [`hardware_service.py:1161-1177`](services/pi-controller/src/sauli_pi/hardware_service.py) records `activated_at`, buzzer chime, returns `acked`. |

The retrieval path begins with claimant-issued QR (`sauli_issue_retrieval` via [`retrieval_sessions.py:45-58`](services/api/app/services/retrieval_sessions.py)), kiosk `validateRetrievalQr` (`sauli_validate_unit_retrieval` → `sauli_validate_retrieval`) and `status=validated` ([`retrieval_sessions.py:57-71`](services/api/app/routes/retrieval_sessions.py), [`202611020001...sql:376-387`](supabase/migrations/202611020001_sauli_multi_unit_foundation.sql), [`202610110002...sql:173-226`](supabase/migrations/202610110002_sauli_retrieval_sessions.sql)). It then uses the same grant/dispatch/Pi path with `session_id`, `operation=retrieval`, occupied slot, and expected assigned presence `true` ([`retrieval_sessions.py:74-83`](services/api/app/routes/retrieval_sessions.py), [`useKioskFlow.tsx:309-339`](frontend/app/kiosk/_hooks/useKioskFlow.tsx)). QR validation failures occur before a valid unlock grant.

```mermaid
sequenceDiagram
    participant K as Kiosk / Next.js
    participant A as FastAPI
    participant D as Supabase
    participant P as Raspberry Pi
    participant E as ESP32
    participant S as Solenoid
    K->>A: confirm-and-store (images, size, idempotency key)
    A->>D: kiosk session/device/unit reads
    A->>D: reserve_sauli_storage_slot RPC
    D-->>A: item + reserved slot
    A->>D: sauli_authorize_workflow_unlock RPC
    D-->>A: command ID, door, slot, expected slots
    A->>P: GET /v1/state (recovery probe)
    P-->>A: snapshot
    A-->>K: 200 + signed grant (or unavailable)
    K->>A: request-unlock (grant)
    A->>D: kiosk session/device/unit reads
    A->>P: POST /v1/commands (private bearer + signed grant)
    P->>P: replay write; grant and physical interlocks
    P->>S: GPIO BCM27 or BCM23 active-HIGH
    S-->>P: output active
    P-->>A: 200 JSON status=acked + snapshot
    A-->>K: 200 status=acked
    Note over E,P: ESP telemetry is optional before GPIO in checked-in direct code
    E-->>P: HX711 readings after unlock, if available
    P->>A: workflow-event / local completion
    A->>D: reconciliation / persistence RPC
```

**Strict actuation dependencies:** authenticated kiosk/device; active unit and correct reserved/occupied slot; one valid unexpired signed command for the correct door; reachable authenticated Pi; real, ready GPIO owner with verified active-HIGH outputs; closed selected reed; no simultaneous solenoid; durable replay reservation. The current *implementation* additionally requires the Supabase transaction/incident checks, 12 active slot records, a successful ordinary-path Pi state GET, and a second kiosk request. ESP32/HX711, status polling, image matching after assignment, and post-close DB writes are not physically necessary for actuation. The 12-slot signed baseline supports later monitoring but is an avoidable pre-actuation payload/dependency if redesigned carefully.

## 4. Every 409 or equivalent conflict relevant to deposit/retrieval

`Before` and `after` refer to **this command's** GPIO activation. A rejection may refer to an earlier command that did activate. Exact JSON `{error:{code,message}}` is produced by [`main.py:63-65`](services/api/app/main.py). SQL functions usually return an `error` object or raise an exception; the repository decides the HTTP status.

| Origin and code/condition | Trigger; timing; necessity; stuck risk and kiosk message |
|---|---|
| Deposit reservation `NO_AVAILABLE_STORAGE_SLOT` 409; `STORAGE_STATE_CONFLICT` 409 on existing key | No compatible active available slot, or idempotent item lacks slot. Before unlock. Capacity/consistency check is legitimate; can strand an existing item until data repaired. Kiosk has a specific no-slots path, but generic storage conflict text otherwise ([`supabase_found_items.py:95-107`](services/api/app/repositories/supabase_found_items.py), [`found_items.py:75-83`](services/api/app/routes/found_items.py), [`services/found_items.py:37-44`](services/api/app/services/found_items.py)). SQL `STORAGE_STATE_CONFLICT` thrown by reservation RPC is currently wrapped as **503 `DATABASE_INSERT_FAILED`**, not 409, on the new-item RPC path. |
| Retrieval `RETRIEVAL_SESSION_EXISTS`, `RETRIEVAL_QR_ALREADY_USED`, `ITEM_NOT_AVAILABLE`, `STORAGE_POSITION_MISMATCH`, `WRONG_ITEM_NOT_RETURNED` → 409 | `checked()` maps these RPC errors for issuance, replacement, validation, or simulation ([`services/retrieval_sessions.py:14-37`](services/api/app/services/retrieval_sessions.py)). Before unlock except simulation can occur after. Legitimate ownership/consistency checks; active validated session or wrong-item flag can stick until completion/recovery. Not a likely source of **deposit** request-unlock 409. |
| Direct authorization `WORKFLOW_NOT_READY` → 409 | Item no longer reserved or slot not reserved; retrieval session no longer validated/occupied ([`202611210001...sql:31-47`](supabase/migrations/202611210001_sauli_direct_hardware_transport.sql)). Before Pi. Necessary to avoid wrong access; can persist if database state diverges. Kiosk displays generic “workflow not ready” on retry. |
| `WORKFLOW_BUSY` → 409 | Per-unit transaction row is not completed and belongs to another item/session ([`202611210001...sql:49-55`](supabase/migrations/202611210001_sauli_direct_hardware_transport.sql)). Before Pi. Serializing shared physical door is legitimate while active, but stale rows can block unrelated authorized work indefinitely. Kiosk generic text. |
| `WORKFLOW_REQUIRES_REVIEW` → 409 | Same transaction phase is `requires_review` or `warning_active`; malformed command UUID can also produce it ([`202611210001...sql:56-58,74-82`](supabase/migrations/202611210001_sauli_direct_hardware_transport.sql)). Before *new* Pi command. Active wrong-item incident merits a stop; historic pre-activation sensor-only review may not. Persists until recovery/operator action. Kiosk also mislabels this as “Final verification failed” even before opening. |
| `HARDWARE_NOT_READY` → 409 from authorization | Any active DB hardware incident or active slot count other than 12 ([`202611210001...sql:59-69`](supabase/migrations/202611210001_sauli_direct_hardware_transport.sql)). Before Pi. Incident safety policy can be necessary; 12-row count is schema/layout coupling, **not** live sensor readiness. An incident or migration mismatch can persist. Generic kiosk error. |
| `WORKFLOW_<recovery error>` → 409 | `sauli_recover_direct_preactivation_hx711` or `sauli_recover_direct_unopened_workflow` fails its identity, closed-reed, inactive-output, timestamp, incident, or evidence checks ([`supabase_kiosks.py:342-387`](services/api/app/repositories/supabase_kiosks.py), [`202612120002...sql:398-510`](supabase/migrations/202612120002_sauli_unlock_independent_of_telemetry.sql), [`202611220003...sql:6-156`](supabase/migrations/202611220003_sauli_direct_unlock_recovery.sql)). Before new GPIO. Safety checks for uncertain/opened history matter; old timeout recovery still requires full telemetry and can be permanently blocked by a missing sensor. Kiosk says previous unlock needs operator review. |
| `UNLOCK_GRANT_EXPIRED` → 409 | FastAPI grant expiry before dispatch ([`direct_hardware.py:76-80`](services/api/app/integrations/direct_hardware.py)); Pi expiry is returned as `failed` and mapped to 409 ([`hardware_service.py:485-490,1195-1206`](services/pi-controller/src/sauli_pi/hardware_service.py)). Before GPIO. Necessary replay safety; kiosk invalidates grant and can request a new one if DB permits. |
| `UNLOCK_GRANT_REPLAYED` / `HARDWARE_DELIVERY_UNCONFIRMED` → 409 | FastAPI in-memory `jti` reservation sees a previous attempt and Pi state cannot resolve it ([`direct_hardware.py:126-146`](services/api/app/integrations/direct_hardware.py)). Before **second** GPIO; original may have activated. Necessary to prevent double actuation; transient uncertainty may strand retry until expiry/new authorization and verified state. Kiosk invalidates only replayed grant, not `HARDWARE_DELIVERY_UNCONFIRMED` ([`useKioskFlow.tsx:274-280,389-395`](frontend/app/kiosk/_hooks/useKioskFlow.tsx)). |
| Any Pi `status=failed` → FastAPI `CODE` 409 | [`supabase_kiosks.py:401-423`](services/api/app/repositories/supabase_kiosks.py) maps rejected private command response. Pi codes: `expired`, `device_mismatch`, `simulation_mode`, `actuators_disabled`, `outputs_unverified`, `unsupported_action`, `test_channel_not_allowed`, `door_workflow_busy`, `door_not_closed`, `hardware_not_ready`, `invalid_unlock_grant`, `unlock_grant_expired`, `unlock_grant_claim_mismatch`, `invalid_command`, `hardware_failure`, `replay_storage_unavailable`, `replay_state_unknown`; `another_solenoid_active`, `solenoid_already_active`, and malformed rows collapse to `invalid_command` ([`hardware_service.py:440-463,1097-1227`](services/pi-controller/src/sauli_pi/hardware_service.py), [`controller.py:120-134`](services/pi-controller/src/sauli_pi/hardware/controller.py)). Most are before GPIO; an exception after `.on()` can still produce failure **after activation**. Physical interlocks/authentication/replay are necessary; test channel and global disabled-slot assumptions are deployment policy. A definitive no-activation failure calls `sauli_record_direct_unlock_result`, clearing command ID for allowlisted codes or setting review for others ([`202611210001...sql:111-137`](supabase/migrations/202611210001_sauli_direct_hardware_transport.sql)). Generic “hardware rejected” text does not distinguish door, config, storage, replay, or sensor history. |
| Legacy queue/RPC failures | `sauli_queue_workflow_unlock` returns errors or `failed`, but repository maps to **503**, not 409 ([`supabase_kiosks.py:315-325`](services/api/app/repositories/supabase_kiosks.py)). Legacy Pi claim is gated on zero pending presence events ([`hardware.py:211-217`](services/api/app/routes/hardware.py)); stale ESP events can block actuation without a 409. Legacy path has telemetry and DB command queue coupling. |
| Pi sensor simulation route explicit HTTP 409 | No matching open-door workflow, wrong door bank, wrong assigned slot, invalid incident target/restore state ([`hardware_service.py:712-757`](services/pi-controller/src/sauli_pi/hardware_service.py)). It cannot unlock and is **not** the reported `request-unlock` origin; gateway preserves it as `SENSOR_SIMULATION_CONFLICT` 409 ([`direct_hardware.py:219-222`](services/api/app/integrations/direct_hardware.py)). |

Other 409s in the repository belong to matching ownership, match decision, missing reports, device pairing, and admin review operations ([`matching.py:176`](services/api/app/services/matching.py), [`supabase_found_items.py:165-178`](services/api/app/repositories/supabase_found_items.py), [`missing_reports.py:35-53`](services/api/app/routes/missing_reports.py), [`supabase_kiosks.py:134-157,280-307`](services/api/app/repositories/supabase_kiosks.py)); none is called by deposit/retrieval `request-unlock`. Ordinary Supabase transport/RPC exceptions are generally normalized to 503, not 409 ([`supabase_kiosks.py:89-97`](services/api/app/repositories/supabase_kiosks.py)). Thus the HTTP status alone is insufficient attribution.

## 5. Confirmed defects and supporting evidence

Three short source excerpts show why the log and kiosk text can diverge (line numbers in the adjacent paths):

```python
# services/api/app/routes/found_items.py:105-118
result = await confirm_item(...)
try:
    authorized = await request.app.state.kiosks.enqueue_workflow_unlock(...)
except Exception:
    return result.model_copy(update={"unlock_status": "unavailable"})
```

```python
# services/api/app/repositories/supabase_kiosks.py:390-423
status = 409 if code in {"WORKFLOW_NOT_READY", "WORKFLOW_BUSY",
                         "WORKFLOW_REQUIRES_REVIEW", "HARDWARE_NOT_READY"} else 503
# A Pi JSON result with status != "acked" is separately mapped to 409.
```

```tsx
// frontend/app/kiosk/_hooks/kioskUnlockStatus.ts:5-8
if (workflow.phase === "requires_review") {
  return "Final verification failed. Keep the door closed and ask SAULI staff to review the cabinet.";
}
```

The excerpts are abbreviated for diagnosis; follow the linked full functions for exact branches and parameters.

1. **Misleading pre-open review message.** [`kioskUnlockStatus.ts:5-8`](frontend/app/kiosk/_hooks/kioskUnlockStatus.ts) maps any `requires_review` phase to “Final verification failed,” without checking `opened_at`, `activated_at`, or local completion. An earlier failed unlock can therefore appear as a finalization failure before door access.
2. **Obsolete switch wording.** [`PlacementScreen.tsx:20-22`](frontend/app/kiosk/_components/PlacementScreen.tsx) and [`ItemLocationScreen.tsx:22-24`](frontend/app/kiosk/_components/ItemLocationScreen.tsx) hardcode switch/HIGH/LOW labels even for HX711. Null means no live workflow-specific presence, not necessarily a dead P-01 sensor.
3. **Authorization failure hidden at confirmation.** Broad `except Exception` turns any authorization or Pi preflight error into `200` + `unlock_status=unavailable`, losing the error code ([`found_items.py:105-118`](services/api/app/routes/found_items.py), [`retrieval_sessions.py:63-71`](services/api/app/routes/retrieval_sessions.py)). The later retry may surface a different 409 after state changed.
4. **Extra Pi state dependency before grant return.** A successful authorization still requires `/v1/state` to respond before the grant is returned ([`supabase_kiosks.py:339-356`](services/api/app/repositories/supabase_kiosks.py)). This state read is for optional recovery detection. Failure can make a valid reservation look unavailable.
5. **Post-assignment Supabase coupling.** Three kiosk-identity reads recur on each HTTP request, plus a state-changing authorization RPC and transaction check before first actuation ([`supabase_kiosks.py:220-230,333-400`](services/api/app/repositories/supabase_kiosks.py)). Some checks are legitimate, but the serialized per-unit transaction and active-incident row can indefinitely block a newly reserved item.
6. **Global bench rule at Pi.** `_validate_direct_unlock` rejects any assignment to P-06/P-08/M-02/M-04 **and any occupied expected row there**, for every unit ([`hardware_service.py:523-527`](services/pi-controller/src/sauli_pi/hardware_service.py)). That matches the current reduced-capacity cabinet only if all deployed units share it. It is not scoped to `SAULI-LSPUSPCC-001`, unlike the bench SQL finalizer ([`202612120001...sql:204-215`](supabase/migrations/202612120001_sauli_eight_sensor_bench_completion.sql)).
7. **Old persistence labels remain.** Even the latest local HX711 completion SQL writes `event_source='esp32_switch'` and retrieval `completion_source='esp32_switch'` ([`202612120001...sql:257-281`](supabase/migrations/202612120001_sauli_eight_sensor_bench_completion.sql)). Audit source labels can mislead diagnosis.
8. **Fallback finalizer still requires all 12 live sensors.** The non-local-completion reconciliation path requires 12 ready, fault-free, boolean `present` readings at finalization ([`202612120002...sql:272-309`](supabase/migrations/202612120002_sauli_unlock_independent_of_telemetry.sql)). Disabled bench channels cannot satisfy that path; the intended 8-sensor completion requires the Pi's verified `local_completion` and the 202612120001 function. This is a completion dependency, not a direct pre-actuation dependency.

No repository evidence proves that the production Pi actually ran the new validator, that the ESP32 flashed the bench firmware, that both December migrations applied, or that the supplied 409 came from any one branch.

## 6. Ranked likely causes of the observed 409

| Rank | Hypothesis | Evidence and discriminating observation |
|---|---|---|
| 1 | Existing transaction is `requires_review` / `warning_active`, possibly left by a prior pre-activation rejection or earlier deployment | Explains the kiosk’s exact review/finalization text; authorizer returns `WORKFLOW_REQUIRES_REVIEW` before Pi ([`202611210001...sql:49-61`](supabase/migrations/202611210001_sauli_direct_hardware_transport.sql)). Confirm with 409 JSON and transaction row. If a prior attempt caused it, compare Pi replay result and applied 202612120002 function. |
| 2 | Pi command rejects a physical/config guard or stale grant; FastAPI converts its `status=failed` to 409 | Explains `request-unlock 409`, null live assigned presence if `_start_local_operation` was never reached. Check JSON code, `last_unlock`, `/health`, reed raw/door state, actuator flags, `solenoid_led_test_channel`, replay file health. Review text would then require an additional persisted review or reconciliation path. |
| 3 | `WORKFLOW_BUSY` from a different incomplete per-unit transaction, or active incident / 12-slot mismatch → `HARDWARE_NOT_READY` | These are exact pre-Pi 409 branches. Check transaction identity, incident rows, slot count/status; a different busy row alone does not necessarily explain the reported review text. |
| 4 | Deployed API, Pi, SQL, or firmware is older/mismatched | Git pull does not establish running module path, restarted service, applied migration, built frontend, or flashed firmware. Old HX711 vetoes and legacy transport could produce a different failure. Compare effective service and imported module paths, RPC definitions, and ESP `sensor_mode`. |
| 5 | Grant expiry/replay or uncertain delivery | The separate browser POST allows delays, retries, or lost responses. Specific response codes and matching `jti`/Pi `last_unlock` separate these. Less consistent with the persistent review message by itself. |

## 7. Database dependencies and race analysis

For a **new deposit after successful slot assignment**, ordinary direct mode performs exactly **one state-changing authorization RPC** before grant issuance; that RPC queries device/unit, assigned slot/item, unit row lock, transaction row lock, active incident existence, and active slot count/aggregate, then upserts one hardware transaction row ([`202611210001...sql:22-105`](supabase/migrations/202611210001_sauli_direct_hardware_transport.sql)). It performs **one authenticated Pi state GET** even when recovery is unnecessary ([`supabase_kiosks.py:339-356`](services/api/app/repositories/supabase_kiosks.py)). Browser grant delivery is a second HTTP request requiring **three additional Supabase identity reads** (browser session, device, unit), then no authorization RPC with a supplied grant ([`supabase_kiosks.py:220-230,333-402`](services/api/app/repositories/supabase_kiosks.py)). In the confirm request, three identity reads and an idempotency read occur before assignment; `confirm_item()` repeats the idempotency read, then does two Storage API uploads and the reservation RPC ([`found_items.py:75-105`](services/api/app/routes/found_items.py), [`services/found_items.py:37-72`](services/api/app/services/found_items.py)). Thus the ordinary **post-assignment** path has one RPC/transaction write, one Pi read, then three DB reads on the next HTTP request before Pi POST; no DB call occurs between Pi accepting a valid command and GPIO `.on()`. If recovery is entered, add one recovery RPC, a repeated authorization RPC, and possibly a second Pi state read. If no grant is supplied on retry, repeat authorization and Pi read. If Pi fails definitively, add `sauli_record_direct_unlock_result` RPC **after** the failed activation attempt.

The existing grant path is closest to a direct authenticated command, but the grant carries 12 expected occupancy values and must be ferried through the browser. A browser request delay can expire the grant; an API restart forgets `_used_grants` while the Pi replay file remains the durable replay boundary; an uncertain network result is intentionally not retried blindly ([`direct_hardware.py:126-171`](services/api/app/integrations/direct_hardware.py), [`hardware_service.py:440-463`](services/pi-controller/src/sauli_pi/hardware_service.py)). The reservation RPC and authorization RPC are separate transactions: an item can remain reserved when authorization fails. Reusing `command_id` while `awaiting_door_open` is replay-safe but can repeatedly return a stored failed result unless `sauli_record_direct_unlock_result` clears it. For codes not allowlisted by that SQL function, review is deliberate and can become permanently stuck without verified recovery. A late Pi event or current-state reconciliation can change the same one-row transaction while the kiosk tries to authorize it. The log’s 200/409 sequence alone cannot tell which operation won.

The direct grant already contains the minimum core fields for a simplified command: unique command ID, device/unit identity, workflow ID/type, authorized bank/door, assigned slot, issue/expiry time, and a server signature binding them. A versioned expected-state reference or digest can support later monitoring without making all 12 sensor states a pre-actuation requirement. Keep private bearer authentication, HMAC or equivalent signed authorization, short expiry, durable replay protection, correct bank selection, selected closed reed, mutual exclusion, and output hold limit. Backend dispatch immediately after successful assignment/authorization would remove the browser round trip, but the API must still handle uncertain delivery by reading Pi evidence rather than pulsing twice.

## 8. Raspberry Pi hardware control and failure gates

BCM7/8 are pocket/medium reed inputs; BCM27/23 are pocket/medium solenoid outputs; BCM17 buzzer and BCM24 main light ([`controller.py:7-14,41-53`](services/pi-controller/src/sauli_pi/hardware/controller.py)). Real mode creates GPIO Zero inputs with pull-ups/debounce and only claims outputs if polarity was verified ([`controller.py:78-97`](services/pi-controller/src/sauli_pi/hardware/controller.py)). Solenoids must be configured active-HIGH ([`hardware_service.py:164-176`](services/pi-controller/src/sauli_pi/hardware_service.py)). BCM16/20 are obsolete high-impedance light gates, not driven outputs ([`controller.py:41-52`](services/pi-controller/src/sauli_pi/hardware/controller.py)). The example config is **simulation, actuators disabled, polarity unverified** and cannot actuate as copied ([`hardware.example.json:1-35`](services/pi-controller/hardware.example.json)).

`execute_direct_command()` serializes concurrent requests with an async lock and persists a failed replay reservation before command execution. The Pi returns its stored result for duplicate command IDs; it never pulses twice for the same ID ([`hardware_service.py:440-463`](services/pi-controller/src/sauli_pi/hardware_service.py)). `handle_command()` checks real mode, enabled actuators, verified outputs, grant, slot/bank, 12-row baseline, bench disabled-slot occupancy, selected reed closed, no active solenoid, and door workflow not busy before `.on()` ([`hardware_service.py:1097-1161`](services/pi-controller/src/sauli_pi/hardware_service.py)). `DoorWorkflow.start()` repeats busy/closed checks ([`door.py:37-47`](services/pi-controller/src/sauli_pi/workflows/door.py)). This duplicate check is cheap but redundant. GPIO itself rejects an active other or same solenoid ([`controller.py:120-134`](services/pi-controller/src/sauli_pi/hardware/controller.py)). No ESP send, telemetry read, HX session success, or backend DB read is required by these validators. `_start_local_operation()` *attempts* HX initialization from cached telemetry but catches malformed-frame exceptions ([`hardware_service.py:539-579`](services/pi-controller/src/sauli_pi/hardware_service.py)). Constructor creates `EspLink` but does not connect synchronously; the ESP loop runs separately ([`hardware_service.py:197-198,1248-1271,1678-1686`](services/pi-controller/src/sauli_pi/hardware_service.py)).

The solenoid is **held on**, not given a short pulse: it activates at command time, deactivates on verified local completion, DB-synchronized finish, abort, or the default 300-second maximum hold ([`hardware_service.py:899-949,960-975,1242-1246`](services/pi-controller/src/sauli_pi/hardware_service.py), [`controller.py:136-154`](services/pi-controller/src/sauli_pi/hardware/controller.py), [`hardware.example.json:22`](services/pi-controller/hardware.example.json)). With missing ESP data, local completion may not occur, so the hold timeout is the hard safety stop. `DoorWorkflow` defaults to reporting open/close timeouts while continuing to wait, unless configured `abort` ([`door.py:69-100`](services/pi-controller/src/sauli_pi/workflows/door.py), [`hardware.example.json:26-29`](services/pi-controller/hardware.example.json)). A failed GPIO call and other unexpected exceptions can mark `hardware_failure`; inspect Pi state before treating FastAPI 409 as proof the output never energized.

## 9. ESP32, HX711, disabled compartments, and indicators

The intended eight-channel bench mask is **0x055F**, enabling P-01…P-05, P-07, M-01, M-03; disabling P-06, P-08, M-02, M-04 ([`platformio.ini:26-33`](firmware/esp32-weight/platformio.ini), [`main.cpp:35-48`](firmware/esp32-weight/src/main.cpp)). But PlatformIO's **default environment is the switch build**, and the normal HX711 environment defaults to all 12 enabled ([`platformio.ini:1-3,16-33`](firmware/esp32-weight/platformio.ini)). Building/uploading without the explicit bench environment could therefore silently leave the wrong sensor mode or mask. The December bench migration marks the four slots `out_of_service` only for `SAULI-LSPUSPCC-001`, after checking they are empty and no active transaction exists ([`202612120001...sql:9-47`](supabase/migrations/202612120001_sauli_eight_sensor_bench_completion.sql)). `reserve_sauli_storage_slot` excludes non-available slots ([`202611020001...sql:326-329`](supabase/migrations/202611020001_sauli_multi_unit_foundation.sql)). Verify actual DB state; a migration can fail preflight or be unapplied.

Pi defaults and example config match **pocket 4 g, medium 4 g, restore 2 g, stable samples 2** ([`hardware_service.py:106-124`](services/pi-controller/src/sauli_pi/hardware_service.py), [`hardware.example.json:4-8`](services/pi-controller/hardware.example.json)). Per-slot overrides can change effective thresholds ([`hardware_service.py:125-133`](services/pi-controller/src/sauli_pi/hardware_service.py)); read deployed config without the token. The HX session uses directional signed weight changes and 2 stable telemetry samples; it does not infer absolute occupancy from a boot-tared zero ([`hx711_presence.py:1-6,102-185`](services/pi-controller/src/sauli_pi/hx711_presence.py)). It accepts the four disabled channels as unmonitored only when the exact disabled set is reported; any other failed channel blocks *completion*, not GPIO ([`hx711_presence.py:59-82,210-238`](services/pi-controller/src/sauli_pi/hx711_presence.py), [`hardware_service.py:824-897`](services/pi-controller/src/sauli_pi/hardware_service.py)). If the assigned channel was unavailable at unlock, the monitor may join it only before the door opens; once opened, an absent baseline can leave completion pending ([`hardware_service.py:787-811`](services/pi-controller/src/sauli_pi/hardware_service.py)). ESP reboot invalidates the HX session, also blocking automatic completion ([`hx711_presence.py:108-113,225-226`](services/pi-controller/src/sauli_pi/hx711_presence.py)).

ESP firmware reports `sensor_mode`, 12 rows with disabled faults, and light modes; boot tare and optional calibration are firmware concerns ([`main.cpp:249-369`](firmware/esp32-weight/src/main.cpp)). Pi uses ESP UART for telemetry and indicator guidance; Pi local logic uses HX movement for assigned-slot and wrong-item detection, stores incident transitions, drives buzzer, and sends LED policy to the ESP ([`hardware_service.py:650-710,1248-1369`](services/pi-controller/src/sauli_pi/hardware_service.py), [`main.cpp:447-503`](firmware/esp32-weight/src/main.cpp)). Without ESP, authorization and GPIO remain possible in direct mode, but item verification, wrong-removal detection, and automatic completion are degraded. The exact “switch data” wording arises solely from frontend string literals, not from a live declaration of switch mode. The null value can mean no matching local operation, no Pi state overlay, failed Pi status read, or an unavailable assigned sensor.

## 10. Transaction state diagrams and recovery

The database transaction has one row **per unit**; `sauli_authorize_workflow_unlock` upserts it to `awaiting_door_open` ([`202611210001...sql:49-97`](supabase/migrations/202611210001_sauli_direct_hardware_transport.sql)). Pi has a separate local operation and `DoorWorkflow` state. UI phase is a **merge**, not a single source of truth ([`supabase_kiosks.py:33-58,461-625`](services/api/app/repositories/supabase_kiosks.py)).

```mermaid
stateDiagram-v2
    [*] --> ItemReserved: deposit confirm + slot reservation
    ItemReserved --> AwaitingDoorOpen: authorization RPC / grant
    AwaitingDoorOpen --> Unlocked: Pi validates + GPIO active
    Unlocked --> DoorOpen: selected reed opens
    DoorOpen --> ItemVerified: assigned HX movement (deposit adds)
    ItemVerified --> DoorClosed: selected reed closes
    DoorClosed --> LocallyCompleted: fresh post-close full verification
    LocallyCompleted --> Completed: Supabase completion RPC
    DoorOpen --> WarningActive: wrong slot movement
    WarningActive --> DoorOpen: wrong item returned + incident cleared
    AwaitingDoorOpen --> AwaitingDoorOpen: definitive pre-activation rejection + command ID cleared
    AwaitingDoorOpen --> RequiresReview: uncertain/unsafe failure or reconciliation
    DoorClosed --> RequiresReview: mismatch or invalid evidence
    Unlocked --> Fault: open/close abort or hold limit
    Fault --> RequiresReview: backend reconciliation
    RequiresReview --> AwaitingDoorOpen: verified narrow recovery / operator rearm
```

```mermaid
stateDiagram-v2
    [*] --> Issued: claimant QR issued
    Issued --> Expired: QR TTL
    Issued --> Cancelled: replacement/cancellation
    Issued --> Validated: kiosk QR validation
    Validated --> AwaitingDoorOpen: authorization RPC / grant
    AwaitingDoorOpen --> Unlocked: Pi validates + GPIO active
    Unlocked --> DoorOpen: selected reed opens
    DoorOpen --> ItemVerified: assigned HX movement (retrieval removes)
    DoorOpen --> WarningActive: wrong item removed
    WarningActive --> DoorOpen: wrong item returned
    ItemVerified --> DoorClosed: selected reed closes
    DoorClosed --> LocallyCompleted: fresh post-close full verification
    LocallyCompleted --> Completed: Supabase marks item retrieved, frees slot, logs
    AwaitingDoorOpen --> RequiresReview: unsafe/uncertain failure
    DoorClosed --> RequiresReview: invalid completion evidence
    RequiresReview --> AwaitingDoorOpen: verified narrow recovery / operator rearm
```

`requires_review` is an absorbing state for normal authorization: same-workflow and other-workflow requests are refused ([`202611210001...sql:49-58`](supabase/migrations/202611210001_sauli_direct_hardware_transport.sql)). Automatic recovery exists only for tightly proven unopened pre-activation HX rejections or old unopened timeout ([`supabase_kiosks.py:342-389`](services/api/app/repositories/supabase_kiosks.py)); admin review rearm exists with strict physical evidence and incident checks ([`202611220004...sql:219-310`](supabase/migrations/202611220004_sauli_local_physical_completion.sql)). A real opened or uncertain state needs supervised reconciliation. A completed local physical transaction can keep `sync_pending` and retry backend persistence ([`hardware_service.py:899-927,1372-1453`](services/pi-controller/src/sauli_pi/hardware_service.py)). A disconnected/missing sensor can prevent local completion and eventually hit the solenoid hold limit. Missing telemetry does not justify declaring the original unlock unauthorized.

Why “Final verification failed” can precede opening: the UI checks only the **database/UI `requires_review` phase**. The state may be inherited from an earlier command, set by a failure result, or set by reconciliation of invalid pre-open evidence. The UI never asks whether the current command's GPIO activated or whether the reed opened before choosing that text ([`kioskUnlockStatus.ts:5-8`](frontend/app/kiosk/_hooks/kioskUnlockStatus.ts)). The supplied logs do not prove which path set it.

## 11. Frontend error propagation and accuracy

The proxy preserves backend status and JSON body; FastAPI emits stable error codes ([`route.ts:19-29`](frontend/app/api/kiosk/[...path]/route.ts), [`main.py:63-65`](services/api/app/main.py)). `sauli.ts` extracts `error.message`, `error.code`, and HTTP status into `SauliApiError` ([`sauli.ts:104-120`](frontend/libs/api/sauli.ts)). Initial deposit/retrieval unlock catches it and stores `message (CODE)` ([`useKioskFlow.tsx:269-287,321-339`](frontend/app/kiosk/_hooks/useKioskFlow.tsx)); `DoorUnlockNotice` can show that, but suppresses itself when phase is review/warning ([`DoorUnlockNotice.tsx:8-14`](frontend/app/kiosk/_components/DoorUnlockNotice.tsx), [`PlacementScreen.tsx:28`](frontend/app/kiosk/_components/PlacementScreen.tsx)). Thus the most useful 409 code may be hidden precisely when review is reported. Polling merges Pi and DB state every 350 ms and can overwrite the generic error display with `Final verification failed` ([`useKioskFlow.tsx:106-147`](frontend/app/kiosk/_hooks/useKioskFlow.tsx)). `resolveUnlockStatus` treats a Pi failure as unavailable, but a DB review phase does not itself tell whether a new grant is safe; the retry button is hidden during review ([`kioskUnlockStatus.ts:43-56`](frontend/app/kiosk/_hooks/kioskUnlockStatus.ts), [`DoorUnlockNotice.tsx:10-13`](frontend/app/kiosk/_components/DoorUnlockNotice.tsx)).

The text “Placement needs attention” and “Final verification failed” describe the current review state poorly when the door never opened. “Waiting for live switch data” is inaccurate for HX711. Better future UI should present distinct `authorization denied`, `physical command rejected`, `delivery unconfirmed`, `door did not open`, `sensor verification pending`, `database synchronization pending`, and `operator review` states using command ID and activation evidence, with human-safe instructions. Do not interpret a 409 as a failed final verification without lifecycle evidence.

## 12. Deployment consistency and exact read-only checks

The repository supplies separate systemd units for kiosk bootstrap and hardware owner. Hardware runs `/home/sauli/.venvs/sauli-pi-hardware/bin/python -m sauli_pi.hardware_service` with `/etc/sauli/hardware.json`; kiosk uses `/opt/sauli/pi-controller/.venv/bin/python -m sauli_pi.main` ([`sauli-pi-hardware.service:8-13`](services/pi-controller/sauli-pi-hardware.service), [`sauli-pi-kiosk.service:8-12`](services/pi-controller/sauli-pi-kiosk.service)). A Git pull under one path does not prove either service imports that checkout. Editable installs and systemd overrides must be inspected. Backend is created by [`main.py:34-55`](services/api/app/main.py); inspect its deployed process/working directory and Python import path. Frontend `NEXT_PUBLIC_*` variables are embedded at build time, whereas `SAULI_API_INTERNAL_URL` is server-side runtime ([`sauli.ts:4`](frontend/libs/api/sauli.ts), [`kiosk-server.ts:5-7`](frontend/libs/api/kiosk-server.ts)); a Git pull alone does not rebuild/redeploy Vercel or flash ESP32. No host, database, or frontend deployment data was accessible in this investigation.

Run these on the **relevant host**; commands below are read-only and omit secrets:

```bash
# Pi checkout, service and overrides
git -C /home/sauli/sauli rev-parse HEAD
git -C /home/sauli/sauli status --short
systemctl cat sauli-pi-hardware.service
systemctl show sauli-pi-hardware.service -p FragmentPath -p DropInPaths -p ExecStart -p WorkingDirectory -p MainPID
systemctl cat sauli-pi-kiosk.service
systemctl show sauli-pi-kiosk.service -p FragmentPath -p DropInPaths -p ExecStart -p WorkingDirectory -p MainPID
/home/sauli/.venvs/sauli-pi-hardware/bin/python -c 'import sauli_pi.hardware_service as h,sauli_pi.hx711_presence as x; print(h.__file__); print(x.__file__)'
/opt/sauli/pi-controller/.venv/bin/python -c 'import sauli_pi.main as m; print(m.__file__)'
curl -fsS http://127.0.0.1:8765/health | jq '{ok,mode,fault}'
curl -fsS http://127.0.0.1:8765/state | jq '{pi,door_workflow,last_unlock,local_warning,hx711_session_active,hx711_monitor_error,hx711_monitored_slots,hx711_unavailable_slots,esp:{connection:.esp.connection,error:.esp.error,boot_id:.esp.boot_id,sensor_mode:.esp.telemetry.sensor_mode,seq:.esp.telemetry.seq}}'
journalctl -u sauli-pi-hardware.service --since '30 minutes ago' --no-pager | rg 'command_received|command_failed|command_rejected|command_completed|solenoid_hold|esp_connection|hx711_monitor|replay_storage'
python3 - <<'PY'
import json
p='/etc/sauli/hardware.json'
d=json.load(open(p))
keys=('mode','command_transport','device_id','enable_actuators','output_polarity_verified','reed_closed_level','output_active_high','solenoid_led_test_channel','solenoid_max_hold_seconds','esp_port','esp_baud','hx711_pocket_change_threshold_g','hx711_medium_change_threshold_g','hx711_restore_threshold_g','hx711_stable_telemetry_samples','hx711_slot_thresholds_g')
print({k:d.get(k) for k in keys})
PY
```

The unauthenticated `/state` is local to the configured Pi bind address in the checked-in service; inspect locally or through an approved secure shell. Do not paste raw state if it contains identifying workflow data. The `journalctl` selection may still contain command IDs; redact before sharing. Do **not** print `/etc/sauli/hardware.json` wholesale because it contains `direct_api_token`.

```bash
# On the FastAPI host, substitute the actual checkout and interpreter from the running service
git -C /path/to/api-checkout rev-parse HEAD
git -C /path/to/api-checkout status --short
systemctl cat sauli-api.service
systemctl show sauli-api.service -p ExecStart -p WorkingDirectory -p MainPID -p FragmentPath -p DropInPaths
/path/to/api-venv/bin/python -c 'import app.main,app.repositories.supabase_kiosks,app.integrations.direct_hardware; print(app.main.__file__); print(app.repositories.supabase_kiosks.__file__); print(app.integrations.direct_hardware.__file__)'
# Check only presence/mode of private endpoint config, never print the endpoint token:
/path/to/api-venv/bin/python -c 'from app.config import Settings; s=Settings.from_env(); print({"transport":s.hardware_transport,"configured_device_count":len(s.hardware_direct_devices),"grant_ttl_seconds":s.hardware_unlock_grant_ttl_seconds})'
```

If FastAPI is containerized or not named `sauli-api.service`, use the actual process manager/container image digest and run the interpreter command *inside that runtime*. An interpreter from an arbitrary shell can import different code. Likewise, `systemctl cat` may show environment-file paths; avoid printing their contents.

```sql
-- Supabase SQL editor, read-only. Substitute the real unit/item IDs.
select version from supabase_migrations.schema_migrations
 where version in ('202611210001','202611220003','202611220004','202611300001','202612120001','202612120002')
 order by version;
select pg_get_functiondef('public.sauli_authorize_workflow_unlock(uuid,uuid,uuid)'::regprocedure);
select pg_get_functiondef('public.sauli_reconcile_local_hardware_completion(uuid,jsonb)'::regprocedure);
select pg_get_functiondef('public.sauli_reconcile_direct_hardware_workflow(uuid,jsonb)'::regprocedure);
select unit_id, assigned_slot_id, found_item_id, retrieval_session_id,
       phase, last_door, command_id, opened_at, closed_at, updated_at
  from public.sauli_hardware_transactions where unit_id = '<unit-uuid>'::uuid;
select s.code, s.status, s.is_active, s.current_found_item_id
  from public.storage_slots s where s.unit_id = '<unit-uuid>'::uuid order by s.code;
select i.slot_id, s.code, i.kind, i.active, i.created_at, i.resolved_at
  from public.sauli_hardware_incidents i join public.storage_slots s on s.id=i.slot_id
  where i.unit_id='<unit-uuid>'::uuid order by i.created_at desc limit 20;
```

Check the ESP32's flashed mode from Pi `/state` (`esp.telemetry.sensor_mode`, disabled channel faults) and, if available, PlatformIO build/upload logs or firmware binary hash for the exact `esp32-s3-n16r8-hx711-bench` environment. A source checkout cannot prove the flashed image. For the frontend, compare Vercel production deployment **Git SHA/build timestamp** with the local `git rev-parse HEAD`, and inspect the production build's `NEXT_PUBLIC_API_BASE_URL` and server `SAULI_API_INTERNAL_URL` through deployment settings **without printing secrets**. The browser Network panel can show the actual failed `POST /api/kiosk/found-items/<id>/request-unlock` response body and status; record `error.code`, `error.message`, item ID, and timestamp, redacting cookies and grant. If using a controlled read-only replay of an already failed request, do **not** resend it merely to capture a body: a POST can actuate a door. Capture a new operator-supervised attempt only under physical test procedure.

## 13. Architectural complexity assessment

| Category | Current logic and assessment |
|---|---|
| Essential authorization/safety | Kiosk session, active unit/device, correct reserved/occupied slot, signed short-lived grant, private Pi bearer, replay protection, closed selected reed, one output at a time, output polarity verification and max hold. Keep. |
| Essential hardware control | Single Pi GPIO owner, reed debounce, selected bank mapping, `.on()`/`.off()` and emergency timeout. Keep and verify physically. |
| Item monitoring | HX711 directional changes, wrong-slot movement, restoration, indicator/buzzer guidance. Keep **after** actuation, tolerate unavailable sensors by holding transaction pending with clear operator path. |
| Database persistence | Atomic reservation, validated retrieval, incident log, completed deposit/retrieval update, idempotency and eventual sync. Keep. |
| Redundant validation | Repeated kiosk identity reads across confirm and request; repeated `DoorWorkflow.start` versus prior closed/busy check; full 12-slot baseline checked in DB, grant gateway, and Pi. Evaluate consolidation without weakening guarantees. |
| Unnecessary coupling | Ordinary successful authorization waits for Pi `/v1/state`; browser carries grant in a second call; stale one-row transaction and incident can block unrelated work; local completion requires all enabled sensors; fallback finalizer requires all 12. Simplify. |
| Legacy simulation | `simulate_sauli_placement`, `sauli_simulate_retrieval`, kiosk development controls, Pi `/v1/sensor-simulation`, mock data. Keep test-only and isolated; remove from production user path. |
| Obsolete fallback/duplicate code | Legacy DB queue, heartbeat/claim/ack, old switch finalizer and older migration function definitions coexist for rollback/history. Do not delete migrations; retire unused runtime branches after deployment cutover. |

## 14. Proposed minimal corrected architecture (design only)

1. **Deposit:** atomically save item and reserve an enabled slot. Authorize a single short-lived, signed command for that item, slot, bank, and unit. Have FastAPI dispatch it to the Pi immediately and return explicit `accepted`, `rejected`, or `delivery uncertain` evidence with command ID. Do not label authorization alone as queued/actuated.
2. **Retrieval:** claimant QR creates a validated session for the occupied item and unit. Issue the same signed command bound to that session. Preserve one-time QR and access checks.
3. **Pi:** authenticate backend, verify grant and replay ID, check the selected closed reed, outputs/polarity, bank mapping, and mutual exclusion, then energize the authorized solenoid. Start a local operation record around actuation. A missing ESP frame must not block this step. Hold/deactivate under an explicit safe physical policy and maximum duration.
4. **Monitoring:** after reed opening, establish or continue HX711 movement tracking for the assigned slot and all enabled slots. Detect wrong removal/placement, alarm/indicate, and clear only after stable reverse movement. Never infer absolute occupancy from boot tare. If a sensor is unavailable, report verification pending; preserve physical access safety and avoid fabricating success.
5. **Closure and persistence:** on reed close, stop the actuator under the chosen physical policy; acquire fresh post-close sensor evidence; persist a durable Pi completion/incident record and synchronize it idempotently to Supabase. Keep `physically complete / sync pending` distinct from `needs operator review` and from `unlock rejected`. A temporary database outage must not re-energize the solenoid or erase local completion.
6. **Recovery:** permit automatic retry only for *proven no-activation* failures; resolve uncertain delivery by reading Pi command evidence before any new ID. Provide an operator workflow for real physical ambiguity or sensor failure. Do not reset application data as normal recovery.

The signed envelope can omit the full 12-row occupancy array for *actuation* if monitoring receives a separately versioned baseline or reads one once the command is accepted. A command needs unique ID, authorized device/unit/workflow, assigned slot and bank, expiry, and signature. Keep DB as the authority for reservation/access, then keep Pi actuation local and deterministic after authorization. Avoid adding a second state machine or automatic blind retry. The exact hold/deactivation policy must be established from the actual latch and door mechanics before changing code.

## 15. Exact files/functions likely to change in a later implementation

| File/function | Reason |
|---|---|
| [`services/api/app/routes/found_items.py`](services/api/app/routes/found_items.py) `confirm_and_store`, `retry_placement_unlock`; [`routes/retrieval_sessions.py`](services/api/app/routes/retrieval_sessions.py) `validate_qr`, `retry_retrieval_unlock` | Return explicit authorization/dispatch state and error code; consider backend immediate dispatch. |
| [`services/api/app/repositories/supabase_kiosks.py`](services/api/app/repositories/supabase_kiosks.py) `enqueue_workflow_unlock`, `hardware_workflow`, `hardware_workflow_event`, `merge_direct_warning` | Remove ordinary-path Pi state preflight, separate current command and DB review evidence, simplify recovery and status truth. |
| [`services/api/app/integrations/direct_hardware.py`](services/api/app/integrations/direct_hardware.py) `issue_unlock_grant`, `command_from_grant`, `_request` | Version minimal command, robust delivery evidence/idempotency and clearer command failure mapping. |
| [`services/pi-controller/src/sauli_pi/hardware_service.py`](services/pi-controller/src/sauli_pi/hardware_service.py) `_validate_direct_unlock`, `_start_local_operation`, `handle_command`, `_local_completion_evidence`, `_direct_event_loop` | Keep physical checks; scope bench policy; decouple actuation from monitoring and state sync; clarify completion and failure records. |
| [`services/pi-controller/src/sauli_pi/hardware/controller.py`](services/pi-controller/src/sauli_pi/hardware/controller.py) `activate_solenoid`, `deactivate_solenoid`; [`workflows/door.py`](services/pi-controller/src/sauli_pi/workflows/door.py) `DoorWorkflow` | Only if physical hold/release behavior must change after bench proof. |
| [`services/pi-controller/src/sauli_pi/hx711_presence.py`](services/pi-controller/src/sauli_pi/hx711_presence.py) `HX711PresenceSession` | Handle late/unavailable enabled channels and recovery without unsafe occupancy assumptions. |
| [`frontend/app/kiosk/_hooks/useKioskFlow.tsx`](frontend/app/kiosk/_hooks/useKioskFlow.tsx), [`kioskUnlockStatus.ts`](frontend/app/kiosk/_hooks/kioskUnlockStatus.ts), [`PlacementScreen.tsx`](frontend/app/kiosk/_components/PlacementScreen.tsx), [`ItemLocationScreen.tsx`](frontend/app/kiosk/_components/ItemLocationScreen.tsx), [`DoorUnlockNotice.tsx`](frontend/app/kiosk/_components/DoorUnlockNotice.tsx), [`frontend/libs/api/sauli.ts`](frontend/libs/api/sauli.ts) | Render real command/door/sensor/sync states and HX terminology. |
| New additive Supabase migration plus [`supabase/reset_sauli_data.sql`](supabase/reset_sauli_data.sql) if tables/keys/slots/bucket change | Revise authorization/recovery/finalization definitions; obey repo reset-script requirement. Do not edit old applied migrations in place. |
| [`firmware/esp32-weight/platformio.ini`](firmware/esp32-weight/platformio.ini), [`src/main.cpp`](firmware/esp32-weight/src/main.cpp) | Make selected bench build explicit in deployment and remove obsolete switch assumptions only after hardware validation. |
| [`services/pi-controller/sauli-pi-hardware.service`](services/pi-controller/sauli-pi-hardware.service), [`sauli-pi-kiosk.service`](services/pi-controller/sauli-pi-kiosk.service), deployment docs | Pin running checkout/interpreter and restart/redeploy procedure. |

## 16. Recommended implementation order

1. Capture current 409 body, transaction row, incident rows, Pi command state, and deployed versions. Resolve whether the failure is DB authorization, grant, Pi validation, or post-activation.
2. Correct any deployment mismatch and safely reconcile the specific stuck transaction under operator supervision; verify slot mask and reed/output config. Do not change application logic until the runtime branch is known.
3. Make response/status semantics explicit and fix frontend pre-open wording so operators can diagnose without conflating unlock and finalization.
4. Remove the ordinary successful-path Pi `/v1/state` prerequisite and reduce unnecessary post-assignment DB reads/round trips while retaining signed authorization, device identity, and replay safety.
5. Scope reduced-capacity policy per unit; align command envelope and Pi validation with that policy. Keep monitoring and finalization separate.
6. Consolidate direct completion/recovery behavior, then retire legacy transport/runtime simulation paths after a controlled cutover. Add an additive migration when SQL changes, and update reset script if schema/slot changes.
7. Bench test physically before campus deployment; verify restart/outage behavior and operator recovery.

## 17. Regression and physical hardware test plan

Use a test cabinet with clear access, staff supervision, and a measurement on BCM23/27 or solenoid voltage. Record command ID, HTTP code/body, Pi `activated_at`, reed edges, ESP mode/sequence, transaction phase, and slot row for every case. Never infer activation from HTTP 200 alone.

| Scenario | Required outcome |
|---|---|
| Direct deposit/retrieval in each bank with ESP disconnected, stale, boot-taring, uncalibrated, one enabled sensor failed | Valid authorization still energizes **only** correct bank once; physical safety interlocks still work. Monitoring/finalization reports pending appropriately. |
| Wrong unit/slot, disabled slot, bad signature, expired grant, duplicate command, prior uncertain delivery | No unauthorized/double energizing; clear distinct error code and recoverable/needs-review status. |
| Selected reed open/unknown, another solenoid active, actuator disabled, unverified polarity, replay file unwritable | No GPIO activation; specific diagnostics; no false “final verification failed.” |
| Assigned item placed/lifted with two stable ≥4 g changes; wrong item removed and returned with ≥2 g reversal; door closes | Proper provisional feedback, incident buzzer/LED, incident clearing, post-close proof and one DB completion. Verify per-slot override behavior separately. |
| P-06/P-08/M-02/M-04 disabled with exact mask; one of remaining eight fails | Disabled slots never assigned; their disabled telemetry does not block valid 8-channel completion; a failed enabled sensor leaves explicit pending/review, not an unauthorized door. |
| API timeout before/after Pi acceptance, DB outage after physical completion, Pi reboot, ESP reboot, repeated kiosk retry | No replay pulse; durable completion syncs once; uncertain delivery remains distinct; recovery requires evidence; hold timeout safely deactivates. |
| Legacy mode deliberately selected | Document and test separately, or remove; ensure default runtime does not silently enter it. |

Existing automated coverage includes [`test_direct_hardware.py`](services/api/tests/test_direct_hardware.py), [`test_kiosk_recovery.py`](services/api/tests/test_kiosk_recovery.py), [`test_direct_workflow_status.py`](services/api/tests/test_direct_workflow_status.py), [`test_direct_commands.py`](services/pi-controller/tests/test_direct_commands.py), [`test_hx711_presence.py`](services/pi-controller/tests/test_hx711_presence.py), [`test_hardware.py`](services/pi-controller/tests/test_hardware.py), and frontend [`kioskReducer.test.mjs`](frontend/app/kiosk/_tests/kioskReducer.test.mjs), [`storage-flow.test.mjs`](frontend/tests/storage-flow.test.mjs). They provide simulated logic coverage, not proof of wiring, flashed firmware, systemd import path, or deployed SQL. Tests were not executed during this read-only investigation because they may write caches and cannot settle the supplied runtime 409.

## 18. Remaining uncertainties and evidence required

- **Exact failed response:** `error.code`, message, timestamp, item/session ID, command ID if available. Without it, no root cause can be confirmed.
- **Live Supabase:** transaction phase/owner/command ID/opened/closed timestamps; active incidents; 12 active slot statuses; migration list and actual function definitions. The migration 202612120001 can fail its preflight when an incomplete transaction already exists ([`202612120001...sql:9-24`](supabase/migrations/202612120001_sauli_eight_sensor_bench_completion.sql)).
- **Live Pi:** imported module path, effective config (excluding token), `/health`, `last_unlock`, replay result, reed raw/door state, outputs, local warning and monitor error, event logs. A previously activated output changes recovery decisions.
- **Live ESP32:** firmware environment/hash, `sensor_mode`, disabled faults/mask, connected enabled channel readiness and calibration, serial health. The default PlatformIO environment is switch mode.
- **Running backend/frontend:** commit or image digest, process/venv path, environment mode, direct endpoint mapping, build SHA. Git pull success does not prove running code changed.
- **Physical latch behavior:** whether a held solenoid must remain powered through closure and what deactivation point is safe. The source documents software hold behavior; only a supervised hardware test establishes the mechanism.

This report intentionally makes no application, firmware, migration, configuration, or database changes and proposes no unauthenticated unlock endpoint. The only repository addition is this Markdown analysis.
