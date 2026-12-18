"""Service-role access to registered units and short-lived kiosk identities."""

import asyncio
import hashlib
import logging
import secrets
import time
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import httpx
from postgrest.exceptions import APIError
from starlette.concurrency import run_in_threadpool

from app.core.errors import ServiceError

log = logging.getLogger("sauli.kiosks")


def digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def secret() -> str:
    return secrets.token_urlsafe(48)


def valid_secret(value: str | None) -> bool:
    return bool(value and 50 <= len(value) <= 128 and value.isascii()
                and all(char.isalnum() or char in "-_" for char in value))


def direct_movement_status(state: dict, slot: str | None) -> str | None:
    rows = (((state.get("esp") or {}).get("telemetry") or {}).get("slots") or [])
    return next((row.get("movement_status") for row in rows
                 if isinstance(row, dict) and row.get("code") == slot), None)


def merge_direct_warning(result: dict, state: dict) -> None:
    """Overlay authenticated live Pi evidence without making it routine DB data."""
    warning = state.get("local_warning") or {}
    if (warning.get("monitoring") is not True
            or warning.get("command_id") != result.get("_command_id")):
        return
    violations = warning.get("violations") or []
    result["assigned_slot"] = warning.get("assigned_slot")
    result["assigned_present"] = warning.get("assigned_present")
    result["assigned_movement_status"] = direct_movement_status(
        state, warning.get("assigned_slot"))
    result["expected_present"] = warning.get("expected_present")
    result["provisional_success"] = warning.get("provisional_success") is True
    result["awaiting_finalization"] = warning.get("awaiting_finalization") is True
    result["finalization_error"] = warning.get("finalization_error")
    result["local_phase"] = warning.get("local_phase")
    result["locally_completed"] = warning.get("locally_completed") is True
    result["sync_pending"] = warning.get("sync_pending") is True
    result["wrong_slots"] = [row["slot"] for row in violations
        if isinstance(row, dict) and isinstance(row.get("slot"), str)]
    if result["locally_completed"] and result["sync_pending"]:
        result["phase"] = "synchronizing"
    elif result["wrong_slots"]:
        result["phase"] = "warning_active"
    elif result["awaiting_finalization"]:
        result["phase"] = "awaiting_door_close"
    elif warning.get("provisional_success") is True:
        result["phase"] = "provisional_success"


class SupabaseKioskRepository:
    def __init__(self, items, *, hardware=None, hardware_transport: str = "legacy"):
        self.items = items
        self.hardware = hardware
        self.hardware_transport = hardware_transport

    def client(self):
        return self.items.require()

    async def _read_with_retry(self, fetch, operation: str):
        def retry():
            # Only read-only queries may be retried: a failed RPC or write may
            # already have committed before its connection dropped.
            for attempt in range(3):
                try:
                    return fetch()
                except (httpx.TransportError, APIError) as exc:
                    if attempt == 2:
                        log.warning("Kiosk %s read failed after retries (%s)",
                                    operation, type(exc).__name__)
                        raise ServiceError("SUPABASE_UNAVAILABLE",
                                           "Kiosk service is temporarily unavailable. Please try again.", 503) from exc
                    time.sleep(0.2 * (attempt + 1))
        return await run_in_threadpool(retry)

    async def _read_identity(self, fetch):
        return await self._read_with_retry(fetch, "identity")

    async def rpc(self, name: str, params: dict):
        try:
            return await run_in_threadpool(
                lambda: self.client().rpc(name, params).execute().data
            )
        except (httpx.TransportError, APIError) as exc:
            log.warning("Kiosk database RPC unavailable: %s (%s)", name, type(exc).__name__)
            raise ServiceError("SUPABASE_UNAVAILABLE",
                               "Kiosk service is temporarily unavailable. Please try again.", 503) from exc

    async def check_rate_limit(self, action: str, subject: str, maximum: int) -> None:
        allowed = await self.rpc("sauli_check_kiosk_rate_limit", {
            "p_action": action, "p_subject_hash": digest(subject),
            "p_max_attempts": maximum, "p_window_seconds": 300,
        })
        if not allowed:
            raise ServiceError("KIOSK_RATE_LIMITED", "Too many attempts. Try again later.", 429)

    async def locations(self) -> list[dict]:
        return await self._read_with_retry(lambda: self.client().table("sauli_units")
            .select("id,unit_code,display_name,campus_code,campus_name,building_name,floor,location_description")
            .eq("status", "active").order("unit_code").execute().data or [], "locations")

    async def units(self) -> list[dict]:
        return await self._read_with_retry(lambda: self.client().table("sauli_units")
            .select("*").order("unit_code").execute().data or [], "units")

    async def devices(self) -> list[dict]:
        return await self._read_with_retry(lambda: self.client().table("kiosk_devices")
            .select("id,unit_id,device_code,hostname,hardware_type,status,is_primary,last_seen_at,controller_version,firmware_version,created_at,revoked_at")
            .order("created_at").execute().data or [], "devices")

    async def register_unit(self, data: dict) -> dict:
        return await self.rpc("sauli_register_unit", {"p_unit": data})

    async def edit_unit(self, unit_id: UUID, data: dict) -> dict | None:
        rows = await run_in_threadpool(lambda: self.client().table("sauli_units")
            .update(data).eq("id", str(unit_id)).select("*").execute().data or [])
        return rows[0] if rows else None

    async def set_unit_status(self, unit_id: UUID, status: str) -> dict | None:
        rows = await run_in_threadpool(lambda: self.client().table("sauli_units")
            .update({"status": status}).eq("id", str(unit_id)).select("*").execute().data or [])
        return rows[0] if rows else None

    async def register_device(self, unit_id: UUID, device_code: str,
                              hostname: str | None, hardware_type: str) -> dict:
        row = await self.rpc("sauli_register_kiosk_device", {
            "p_unit_id": str(unit_id), "p_device_code": device_code,
            "p_hostname": hostname, "p_hardware_type": hardware_type,
        })
        if not isinstance(row, dict) or row.get("error"):
            raise ServiceError("DEVICE_REGISTRATION_DENIED",
                               "The device cannot be registered for this unit.", 409)
        return row

    async def approve_pairing(self, device_id: UUID, admin_id: UUID) -> dict:
        code = secret()
        expires = datetime.now(UTC) + timedelta(minutes=10)
        row = await self.rpc("sauli_approve_kiosk_pairing", {
            "p_device_id": str(device_id), "p_request_hash": digest(code),
            "p_actor": str(admin_id), "p_expires_at": expires.isoformat(),
        })
        if not isinstance(row, dict) or row.get("error"):
            raise ServiceError("PAIRING_DENIED", "This device is not ready for enrollment.", 409)
        return {"pairing_code": code, "expires_at": expires.isoformat(),
                "request_id": row["request_id"]}

    async def enroll(self, device_code: str, pairing_code: str) -> dict:
        if not valid_secret(pairing_code):
            raise ServiceError("PAIRING_DENIED", "Enrollment was denied.", 403)
        credential = secret()
        row = await self.rpc("sauli_redeem_pairing", {
            "p_device_code": device_code, "p_request_hash": digest(pairing_code),
            "p_secret_hash": digest(credential)})
        if not isinstance(row, dict) or row.get("error"):
            raise ServiceError("PAIRING_DENIED", "Enrollment was denied.", 403)
        return {"device_credential": credential, **row}

    async def device_from_credential(self, credential: str | None) -> dict | None:
        if not valid_secret(credential):
            return None
        def fetch():
            rows = self.client().table("kiosk_device_credentials")
            rows = (rows.select(self.IDENTITY_SELECT).eq("secret_hash", digest(credential))
                .is_("revoked_at", "null").limit(1).execute().data or [])
            if not rows:
                return None
            expires = rows[0]["expires_at"]
            if expires and datetime.fromisoformat(expires.replace("Z", "+00:00")) <= datetime.now(UTC):
                return None
            return self._embedded_active_device(rows[0])
        return await self._read_identity(fetch)

    IDENTITY_SELECT = (
        "expires_at,device:kiosk_devices!inner("
        "id,unit_id,device_code,status,revoked_at,controller_version,"
        "unit:sauli_units!inner(unit_code,status,display_name,campus_name,building_name,location_description))"
    )

    @staticmethod
    def _embedded_active_device(identity: dict) -> dict | None:
        device = identity.get("device")
        if not isinstance(device, dict) or device.get("status") != "active" or device.get("revoked_at"):
            return None
        unit = device.get("unit")
        if not isinstance(unit, dict) or unit.get("status") != "active":
            return None
        return device

    def _active_device(self, device_id: str) -> dict | None:
        rows = (self.client().table("kiosk_devices").select("id,unit_id,device_code,status,revoked_at,controller_version")
            .eq("id", device_id).limit(1).execute().data or [])
        if not rows or rows[0]["status"] != "active" or rows[0]["revoked_at"]:
            return None
        units = (self.client().table("sauli_units")
            .select("unit_code,status,display_name,campus_name,building_name,location_description")
            .eq("id", rows[0]["unit_id"]).limit(1).execute().data or [])
        if not units or units[0]["status"] != "active":
            return None
        return {**rows[0], "unit": units[0]}

    async def bootstrap(self, device_id: str) -> dict:
        code = secret()
        expires = datetime.now(UTC) + timedelta(seconds=60)
        try:
            await run_in_threadpool(lambda: self.client().table("kiosk_browser_bootstraps")
                .insert({"device_id": device_id, "code_hash": digest(code),
                         "expires_at": expires.isoformat()}).execute())
        except (httpx.TransportError, APIError) as exc:
            log.warning("Kiosk bootstrap write unavailable (%s)", type(exc).__name__)
            raise ServiceError("SUPABASE_UNAVAILABLE",
                               "Kiosk service is temporarily unavailable. Please try again.", 503) from exc
        return {"bootstrap_code": code, "expires_at": expires.isoformat()}

    async def redeem_bootstrap(self, code: str) -> dict:
        if not valid_secret(code):
            raise ServiceError("BOOTSTRAP_DENIED", "Kiosk authorization failed.", 403)
        token = secret()
        expires = datetime.now(UTC) + timedelta(hours=8)
        row = await self.rpc("sauli_redeem_browser_bootstrap", {
            "p_code_hash": digest(code), "p_session_hash": digest(token),
            "p_expires_at": expires.isoformat()})
        if not isinstance(row, dict) or row.get("error"):
            raise ServiceError("BOOTSTRAP_DENIED", "Kiosk authorization failed.", 403)
        return {"session_token": token, "expires_at": expires.isoformat(), **row}

    async def browser_session(self, token: str | None) -> dict | None:
        if not valid_secret(token):
            return None
        def fetch():
            rows = (self.client().table("kiosk_browser_sessions")
                .select(self.IDENTITY_SELECT).eq("token_hash", digest(token))
                .is_("revoked_at", "null").limit(1).execute().data or [])
            if not rows or datetime.fromisoformat(rows[0]["expires_at"].replace("Z", "+00:00")) <= datetime.now(UTC):
                return None
            return self._embedded_active_device(rows[0])
        return await self._read_identity(fetch)

    async def rotate(self, device: dict, credential: str) -> dict:
        replacement = secret()
        ok = await self.rpc("sauli_rotate_device_credential", {
            "p_device_id": device["id"], "p_old_hash": digest(credential),
            "p_new_hash": digest(replacement)})
        if not ok:
            raise ServiceError("DEVICE_REVOKED", "Device access has ended.", 403)
        return {"device_credential": replacement}

    async def revoke(self, device_id: UUID, admin_id: UUID) -> bool:
        return bool(await self.rpc("sauli_revoke_device", {
            "p_device_id": str(device_id), "p_actor": str(admin_id)}))

    async def heartbeat(self, device: dict, version: str | None) -> None:
        changes = {"last_seen_at": datetime.now(UTC).isoformat()}
        if version is not None and version != device.get("controller_version"):
            changes["controller_version"] = version
        try:
            await run_in_threadpool(lambda: self.client().table("kiosk_devices")
                .update(changes).eq("id", device["id"]).execute())
        except (httpx.TransportError, APIError) as exc:
            log.warning("Kiosk heartbeat write unavailable (%s)", type(exc).__name__)
            raise ServiceError("SUPABASE_UNAVAILABLE",
                               "Kiosk service is temporarily unavailable. Please try again.", 503) from exc

    async def hardware_heartbeat(self, device: dict, snapshot: dict) -> None:
        result = await self.rpc("sauli_reconcile_hardware_workflow", {
            "p_device_id": device["id"], "p_snapshot": snapshot,
        })
        if result.get("error"):
            raise ServiceError("HARDWARE_RECONCILIATION_FAILED", "Hardware state could not be reconciled.", 503)

    async def hardware_guidance(self, device: dict) -> dict:
        # This RPC only reads slot, incident, and workflow state. A dropped
        # response cannot have changed the database, so bounded retry is safe.
        return await self._read_with_retry(
            lambda: self.client().rpc("sauli_hardware_guidance", {
                "p_unit_id": device["unit_id"],
            }).execute().data,
            "hardware guidance",
        )

    async def rearm_unopened_hardware_review(
        self, unit_id: UUID, actor_id: UUID, reason: str,
    ) -> dict:
        if self.hardware_transport != "legacy" and self.hardware is not None:
            def fetch_device():
                rows = (self.client().table("kiosk_devices").select("id")
                    .eq("unit_id", str(unit_id)).eq("is_primary", True)
                    .eq("status", "active").is_("revoked_at", "null")
                    .limit(1).execute().data or [])
                return rows[0] if rows else None
            device = await self._read_with_retry(fetch_device, "review device")
            if not device:
                raise ServiceError("REVIEW_REARM_DENIED",
                                   "The primary hardware device is unavailable.", 409)
            snapshot = await self.hardware.state(device["id"])
            result = await self.rpc("sauli_rearm_direct_hardware_review", {
                "p_unit_id": str(unit_id), "p_device_id": device["id"],
                "p_actor_id": str(actor_id), "p_reason": reason.strip(),
                "p_snapshot": snapshot,
            })
        else:
            result = await self.rpc("sauli_rearm_unopened_hardware_review", {
                "p_unit_id": str(unit_id), "p_actor_id": str(actor_id),
                "p_reason": reason.strip(),
            })
        if not isinstance(result, dict) or result.get("error"):
            raise ServiceError("REVIEW_REARM_DENIED",
                               "Review could not be cleared. Check current hardware state.", 409)
        return result

    async def enqueue_workflow_unlock(self, device: dict, *,
                                      item_id: str | None = None,
                                      session_id: str | None = None,
                                      grant: str | None = None,
                                       authorize_only: bool = False,
                                       authorization: dict | None = None) -> dict:
        if self.hardware_transport == "legacy":
            result = await self.rpc("sauli_queue_workflow_unlock", {
                "p_device_id": device["id"], "p_item_id": item_id,
                "p_session_id": session_id,
            })
            if not isinstance(result, dict) or result.get("error"):
                code = result.get("error", "HARDWARE_UNAVAILABLE") if isinstance(result, dict) else "HARDWARE_UNAVAILABLE"
                raise ServiceError(code, "The door could not be requested. Check the hardware and try again.", 503)
            if result.get("status") == "failed":
                raise ServiceError("UNLOCK_FAILED", "The unlock signal failed. Ask an operator to check the door.", 503)
            return result

        if self.hardware is None:
            raise ServiceError("HARDWARE_UNAVAILABLE", "Direct hardware transport is unavailable.", 503)
        workflow_id = item_id or session_id
        operation = "deposit" if item_id else "retrieval"
        if workflow_id is None or (item_id is None) == (session_id is None):
            raise ServiceError("INVALID_WORKFLOW", "Select one authorized workflow.", 422)
        if grant is None and authorization is None:
            authorization_params = {
                "p_device_id": device["id"], "p_item_id": item_id,
                "p_session_id": session_id,
            }
            authorization = await self.rpc(
                "sauli_authorize_workflow_unlock", authorization_params)
            recovery_snapshot = None
            recovery_required = (isinstance(authorization, dict)
                                 and authorization.get("error") == "WORKFLOW_REQUIRES_REVIEW")
            # Normal authorization never waits on a Pi state read. Recovery
            # probes the Pi only after the database explicitly reports review.
            if recovery_required:
                # The only automatic recovery is an unopened legacy timeout.
                # State comes from the authenticated private Pi endpoint and
                # the SQL function independently validates the DB workflow,
                # both closed reeds, inactive outputs, and all 12 sensors.
                if recovery_snapshot is None:
                    recovery_snapshot = await self.hardware.state(device["id"])
                # Historical HX711/calibration-only failures sometimes left
                # an unopened transaction in requires_review. The dedicated
                # RPC can clear *only* a proven pre-activation rejection;
                # unlike the normal timeout recovery it needs no sensor data.
                rejected = recovery_snapshot.get("pre_activation_hx711_rejections") or []
                recovery_rpc = (
                    "sauli_recover_direct_preactivation_hx711"
                    if any(isinstance(row, dict) and row.get("code") in
                           {"hx711_sensor_not_ready", "hx711_baseline_unstable",
                            "sensor_state_mismatch", "hardware_not_ready"}
                           and (authorization.get("error") or row.get("id") == str(authorization.get("command_id")))
                           for row in rejected)
                    else "sauli_recover_direct_unopened_workflow")
                recovery = await self.rpc(recovery_rpc, {
                    **authorization_params, "p_snapshot": recovery_snapshot,
                })
                if not isinstance(recovery, dict) or recovery.get("error"):
                    recovery_code = (recovery.get("error")
                                     if isinstance(recovery, dict)
                                     else "RECOVERY_NOT_ELIGIBLE")
                    raise ServiceError(
                        f"WORKFLOW_{recovery_code}",
                        "The previous unlock requires a verified operator review before retrying.",
                        409,
                    )
                authorization = await self.rpc(
                    "sauli_authorize_workflow_unlock", authorization_params)
            if not isinstance(authorization, dict) or authorization.get("error"):
                code = authorization.get("error", "HARDWARE_UNAVAILABLE") if isinstance(authorization, dict) else "HARDWARE_UNAVAILABLE"
                status = 409 if code in {"WORKFLOW_NOT_READY", "WORKFLOW_BUSY",
                                         "WORKFLOW_REQUIRES_REVIEW", "HARDWARE_NOT_READY"} else 503
                raise ServiceError(code,
                    "The workflow is not ready for a new unlock authorization.", status)
            grant = self.hardware.issue_unlock_grant(
                device, authorization, workflow_id=workflow_id, operation=operation)
            if authorize_only:
                return {"command_id": authorization["command_id"],
                        "status": "authorized", "unlock_grant": grant}
        if grant is None:
            if not isinstance(authorization, dict) or authorization.get("error"):
                raise ServiceError("INVALID_WORKFLOW", "Unlock authorization is missing.", 422)
            grant = self.hardware.issue_unlock_grant(
                device, authorization, workflow_id=workflow_id, operation=operation)
        response = await self.hardware.command_from_grant(
            device, grant, workflow_id=workflow_id, operation=operation)
        if response.get("status") != "acked":
            code = response.get("code", "hardware_rejected")
            snapshot = response.get("snapshot") or {}
            reported = snapshot.get("last_unlock") or {}
            if (reported.get("command_id") != response.get("id")
                    or not reported.get("activated_at")):
                # Legacy HX711 rejection occurred in the pre-activation
                # validator. Record it as an ordinary no-actuation readiness
                # failure; do not force an unnecessary operator review.
                pre_activation_code = ("hardware_not_ready"
                    if code in {"hx711_sensor_not_ready", "hx711_baseline_unstable"} else code)
                await self.rpc("sauli_record_direct_unlock_result", {
                    "p_device_id": device["id"],
                    "p_command_id": response.get("id"),
                    "p_status": "failed", "p_code": pre_activation_code,
                })
            raise ServiceError(
                code.upper(),
                f"The hardware rejected the unlock ({code}).",
                409,
            )
        return {"command_id": response["id"], "status": "acked",
                "code": response.get("code", "unlock_held")}

    async def hardware_workflow_event(self, device: dict, snapshot: dict,
                                      presence: dict | None) -> dict:
        if presence is not None or self.hardware_transport == "legacy":
            raise ServiceError("LEGACY_HARDWARE_TRANSPORT_DISABLED",
                               "Legacy item presence events have been retired.", 410)
        if snapshot.get("local_incident_updates"):
            incident_result = await self.rpc("sauli_apply_direct_security_updates", {
                "p_device_id": device["id"], "p_snapshot": snapshot,
            })
            if not isinstance(incident_result, dict) or incident_result.get("error"):
                raise ServiceError("HARDWARE_INCIDENT_UPDATE_FAILED",
                                   "Security evidence could not be recorded.", 503)
            return incident_result
        rpc_name = ("sauli_reconcile_local_hardware_completion"
                    if (snapshot.get("local_completion") or {}).get("verified") is True
                    else "sauli_reconcile_direct_hardware_workflow")
        result = await self.rpc(rpc_name, {
            "p_device_id": device["id"], "p_snapshot": snapshot,
        })
        if not isinstance(result, dict):
            raise ServiceError("HARDWARE_RECONCILIATION_FAILED",
                               "Hardware workflow state could not be reconciled.", 503)
        return result

    async def hardware_workflow(self, device: dict, *, item_id: str | None,
                                session_id: str | None) -> dict:
        direct = self.hardware_transport != "legacy"
        requested_workflow = item_id or session_id
        if direct and self.hardware is not None and requested_workflow:
            try:
                live = await self.hardware.state(device["id"])
                warning = live.get("local_warning") or {}
                if (warning.get("monitoring") is True
                        and warning.get("workflow_id") == str(requested_workflow)):
                    workflow = live.get("door_workflow") or {}
                    door_name = workflow.get("door") or (
                        "pocket" if str(warning.get("assigned_slot", "")).startswith("P-")
                        else "medium")
                    observed = ((live.get("pi") or {}).get("doors") or {}).get(
                        door_name) or {}
                    reported = live.get("last_unlock") or {}
                    result = {
                        "placement_status": "reserved" if item_id else None,
                        "retrieval_status": "validated" if session_id else None,
                        "wrong_slots": [], "hardware_online": True,
                        "phase": "awaiting_door_open",
                        "door": observed.get("door")
                            if observed.get("door") in {"open", "closed"} else "unknown",
                        "last_unlock": ({
                            "status": reported.get("status"),
                            "activated_at": reported.get("activated_at"),
                            "deactivated_at": reported.get("deactivated_at"),
                        } if reported else None),
                        # Only an authenticated Pi acknowledgment proves delivery.
                        "unlock_command_status": (
                            "acked" if reported.get("command_id") == warning.get("command_id")
                            and reported.get("activated_at")
                            and reported.get("status") in {"accepted", "completed"}
                            else "failed" if reported.get("command_id") == warning.get("command_id")
                            and reported.get("status") in {"failed", "rejected"}
                            else None),
                        "unlock_retry_available": False,
                        "assigned_slot": warning.get("assigned_slot"),
                        "assigned_present": warning.get("assigned_present"),
                        "assigned_movement_status": direct_movement_status(
                            live, warning.get("assigned_slot")),
                        "expected_present": warning.get("expected_present"),
                        "provisional_success": warning.get("provisional_success") is True,
                        "awaiting_finalization": warning.get("awaiting_finalization") is True,
                        "finalization_error": warning.get("finalization_error"),
                        "local_phase": warning.get("local_phase"),
                        "locally_completed": warning.get("locally_completed") is True,
                        "sync_pending": warning.get("sync_pending") is True,
                        "_command_id": warning.get("command_id"),
                    }
                    merge_direct_warning(result, live)
                    result.pop("_command_id", None)
                    return result
            except ServiceError:
                pass
        def fetch():
            client = self.client()
            item = None
            session = None
            if item_id:
                rows = (client.table("found_items").select("id,unit_id,placement_status")
                    .eq("id", item_id).eq("unit_id", device["unit_id"]).limit(1).execute().data or [])
                item = rows[0] if rows else None
            if session_id:
                rows = (client.table("retrieval_sessions").select("id,found_item_id,status")
                    .eq("id", session_id).limit(1).execute().data or [])
                if rows:
                    owned = (client.table("found_items").select("id").eq("id", rows[0]["found_item_id"])
                        .eq("unit_id", device["unit_id"]).limit(1).execute().data or [])
                    session = rows[0] if owned else None
            if (item_id and item is None) or (session_id and session is None):
                raise ServiceError("HARDWARE_WORKFLOW_NOT_FOUND", "Workflow not found for this kiosk.", 404)
            incidents = (client.table("sauli_hardware_incidents").select("slot_id,kind")
                .eq("unit_id", device["unit_id"]).eq("active", True)
                .execute().data or []) if (item_id or session_id) else []
            codes = {}
            if incidents:
                slots = (client.table("storage_slots").select("id,code")
                    .eq("unit_id", device["unit_id"]).execute().data or [])
                codes = {row["id"]: row["code"] for row in slots}
            snapshots = [] if direct else (client.table("sauli_hardware_snapshots")
                .select("received_at,snapshot").eq("unit_id", device["unit_id"])
                .order("received_at", desc=True).limit(1).execute().data or [])
            transaction_rows = (client.table("sauli_hardware_transactions")
                .select("phase,last_door,found_item_id,retrieval_session_id,command_id")
                .eq("unit_id", device["unit_id"]).limit(1).execute().data or [])
            transaction = next((row for row in transaction_rows
                if (item_id and row["found_item_id"] == item_id) or
                   (session_id and row["retrieval_session_id"] == session_id)), None)
            unlock_retry_available = False
            unlock_command_status = None
            if transaction and transaction.get("command_id") and not direct:
                commands = (client.table("sauli_hardware_commands")
                    .select("status,expires_at").eq("id", transaction["command_id"])
                    .eq("unit_id", device["unit_id"]).limit(1).execute().data or [])
                if commands:
                    unlock_command_status = commands[0]["status"]
                if (commands and transaction["phase"] == "awaiting_door_open"
                        and commands[0]["status"] == "pending"):
                    expires_at = datetime.fromisoformat(commands[0]["expires_at"].replace("Z", "+00:00"))
                    unlock_retry_available = expires_at <= datetime.now(UTC)
            online = False
            last_unlock = None
            observed_door = "unknown"
            if snapshots:
                age = (datetime.now(UTC) - datetime.fromisoformat(
                    snapshots[0]["received_at"].replace("Z", "+00:00"))).total_seconds()
                snapshot = snapshots[0]["snapshot"] or {}
                online = age <= 5 and ((snapshot.get("esp") or {}).get("connection") == "online")
                if transaction:
                    reported = snapshot.get("last_unlock") or {}
                    if reported.get("command_id") == transaction.get("command_id"):
                        last_unlock = {"status": reported.get("status"),
                                       "activated_at": reported.get("activated_at"),
                                       "deactivated_at": reported.get("deactivated_at")}
                    if age <= 5 and transaction.get("last_door") in ("open", "closed"):
                        observed_door = transaction["last_door"]
            return {"placement_status": item["placement_status"] if item else None,
                    "retrieval_status": session["status"] if session else None,
                    "wrong_slots": [codes.get(row["slot_id"], "unknown") for row in incidents],
                    "hardware_online": online,
                    "phase": transaction["phase"] if transaction else None,
                    "door": observed_door,
                    "last_unlock": last_unlock,
                    "unlock_command_status": unlock_command_status,
                    "unlock_retry_available": unlock_retry_available,
                    "assigned_slot": None,
                    "assigned_present": None,
                    "expected_present": None,
                    "provisional_success": False,
                    "awaiting_finalization": False,
                    "finalization_error": None,
                    "local_phase": None,
                    "locally_completed": False,
                    "sync_pending": False,
                    "_command_id": transaction.get("command_id") if transaction else None}
        result = await self._read_with_retry(fetch, "workflow")
        if direct and self.hardware is not None:
            try:
                state = await self.hardware.state(device["id"])
                result["hardware_online"] = bool(state)
                reported = state.get("last_unlock") or {}
                command_matches = bool(result.get("_command_id")
                    and reported.get("command_id") == result["_command_id"])
                result["last_unlock"] = ({
                    "status": reported.get("status"),
                    "activated_at": reported.get("activated_at"),
                    "deactivated_at": reported.get("deactivated_at"),
                } if command_matches else None)
                if command_matches and reported.get("activated_at") and reported.get("status") in {"accepted", "completed"}:
                    result["unlock_command_status"] = "acked"
                elif command_matches and reported.get("status") in {"failed", "rejected"}:
                    result["unlock_command_status"] = "failed"
                else:
                    result["unlock_command_status"] = None
                workflow = state.get("door_workflow") or {}
                door = workflow.get("door")
                if door in {"pocket", "medium"}:
                    observed = ((state.get("pi") or {}).get("doors") or {}).get(door) or {}
                    if observed.get("door") in {"open", "closed"}:
                        result["door"] = observed["door"]
                merge_direct_warning(result, state)
            except ServiceError:
                result["hardware_online"] = False
        result.pop("_command_id", None)
        return result

    async def claim_hardware_commands(self, device: dict) -> list[dict]:
        if self.hardware_transport != "legacy":
            return []
        rows = await self.rpc("sauli_claim_hardware_commands", {
            "p_device_id": device["id"], "p_unit_id": device["unit_id"]})
        return [{"id": row["id"], "device_id": row["device_id"],
                 "action": row["action"], "expires_at": row["expires_at"],
                 "created_at": row["created_at"]}
                for row in (rows or [])]

    async def ack_hardware_command(self, device: dict, command_id: str,
                                   status: str, code: str) -> bool:
        if self.hardware_transport != "legacy":
            return False
        rows = await run_in_threadpool(lambda: self.client().table("sauli_hardware_commands")
            .update({"status": status, "result_code": code,
                     "acknowledged_at": datetime.now(UTC).isoformat()})
            .eq("id", command_id).eq("device_id", device["id"])
            .eq("unit_id", device["unit_id"]).eq("status", "claimed")
            .select("id").execute().data or [])
        return bool(rows)

    async def enqueue_hardware_test(self, device_id: str, action: str) -> dict:
        device = await run_in_threadpool(lambda: self._active_device(device_id))
        if device is None:
            raise ServiceError("DEVICE_ACCESS_DENIED", "Device is not active.", 403)
        if self.hardware_transport != "legacy":
            raise ServiceError(
                "DIRECT_TEST_UNLOCK_DISABLED",
                "Direct-mode solenoid tests cannot bypass the workflow unlock guard.",
                403,
            )
        expires = datetime.now(UTC) + timedelta(seconds=10)
        rows = await run_in_threadpool(lambda: self.client().table("sauli_hardware_commands")
            .insert({"device_id": device["id"], "unit_id": device["unit_id"],
                     "action": action, "expires_at": expires.isoformat()})
            .select("id,status,expires_at").execute().data or [])
        return rows[0]

    async def enqueue_capture_light(self, device: dict, enabled: bool) -> dict:
        if self.hardware_transport != "legacy":
            expires = datetime.now(UTC) + timedelta(seconds=10)
            command_id = str(uuid4())
            response = await self.hardware.command(device["id"], {
                "id": command_id, "device_id": device["id"],
                "action": "capture_light_on" if enabled else "capture_light_off",
                "expires_at": expires.isoformat(), "transport": "direct",
            })
            return {"id": command_id, "status": response.get("status"),
                    "code": response.get("code")}
        expires = datetime.now(UTC) + timedelta(seconds=10)
        rows = await run_in_threadpool(lambda: self.client().table("sauli_hardware_commands")
            .insert({"device_id": device["id"], "unit_id": device["unit_id"],
                     "action": "capture_light_on" if enabled else "capture_light_off",
                     "expires_at": expires.isoformat()})
            .select("id,status").execute().data or [])
        return rows[0]

    async def public_hardware_status(self) -> dict:
        if self.hardware_transport != "legacy" and self.hardware is not None:
            units, devices = await asyncio.gather(self.locations(), self.devices())
            labels = {unit["id"]: unit["display_name"] for unit in units}
            active = [device for device in devices
                      if device["status"] == "active" and not device["revoked_at"]
                      and self.hardware.configured(device["id"])]
            states = await self.hardware.states([device["id"] for device in active])
            result = []
            for device in active:
                snapshot = states.get(device["id"]) or {}
                if not snapshot or device["unit_id"] not in labels:
                    continue
                pi = snapshot.get("pi") or {}
                esp = snapshot.get("esp") or {}
                telemetry = esp.get("telemetry") or {}
                result.append({
                    "unit_name": labels[device["unit_id"]],
                    "received_at": snapshot.get("recorded_at"),
                    "sequence": snapshot.get("sequence"),
                    "observed_at": snapshot.get("observed_at"),
                    "connection": "online",
                    "doors": pi.get("doors", {}), "outputs": pi.get("outputs", {}),
                    "lock_feedback": "unavailable",
                    "door_workflow": snapshot.get("door_workflow", {}),
                    "last_unlock": snapshot.get("last_unlock"),
                    "esp": {"connection": esp.get("connection", "offline"),
                            "boot_id": esp.get("boot_id"),
                            "telemetry_seq": telemetry.get("seq"),
                            "frame_errors": esp.get("frame_errors", 0),
                            "error": esp.get("error"),
                            "sensor_mode": "hx711" if telemetry.get("sensor_mode") == "hx711" else None,
                            "slots": telemetry.get("slots", []) if telemetry.get("sensor_mode") == "hx711" else []},
                    "events": snapshot.get("events", [])[:10],
                })
            return {"units": result}
        rows, units, devices = await asyncio.gather(
            self._read_with_retry(lambda: self.client().table("sauli_hardware_snapshots")
                .select("device_id,unit_id,snapshot,received_at").order("received_at", desc=True)
                .limit(50).execute().data or [], "hardware status"),
            self.locations(), self.devices())
        labels = {unit["id"]: unit["display_name"] for unit in units}
        active_devices = {device["id"] for device in devices
                          if device["status"] == "active" and not device["revoked_at"]}
        now = datetime.now(UTC)
        result = []
        for row in rows:
            if row["unit_id"] not in labels or row["device_id"] not in active_devices:
                continue
            snapshot = row.get("snapshot") or {}
            received = datetime.fromisoformat(row["received_at"].replace("Z", "+00:00"))
            age = (now - received).total_seconds()
            pi = snapshot.get("pi") or {}
            esp = snapshot.get("esp") or {}
            telemetry = esp.get("telemetry") or {}
            result.append({
                "unit_name": labels[row["unit_id"]],
                "received_at": row["received_at"],
                "sequence": snapshot.get("sequence"),
                "observed_at": snapshot.get("observed_at"),
                "connection": "online" if age <= 10 else "stale" if age <= 30 else "offline",
                "doors": pi.get("doors", {}), "outputs": pi.get("outputs", {}),
                "lock_feedback": "unavailable",
                "door_workflow": snapshot.get("door_workflow", {}),
                "last_unlock": snapshot.get("last_unlock"),
                "esp": {"connection": esp.get("connection", "offline"),
                        "boot_id": esp.get("boot_id"),
                        "telemetry_seq": telemetry.get("seq"),
                        "frame_errors": esp.get("frame_errors", 0),
                        "error": esp.get("error"),
                        "sensor_mode": "hx711" if telemetry.get("sensor_mode") == "hx711" else None,
                        "slots": telemetry.get("slots", []) if telemetry.get("sensor_mode") == "hx711" else []},
                "events": snapshot.get("events", [])[:10],
            })
        return {"units": result}
