# SAULI production optimization report

## Executive summary

The repository now has a selectable local Ollama or RunPod queue adapter, claimant authorization for paid search, explicit worker startup, separate liveness and readiness endpoints, production simulation guards, admin protection for hardware diagnostics, and a small CPU container. The desktop-off acceptance test has **not** been run. RunPod endpoint credentials, its deployed worker image, Supabase production configuration, and a cloud server were unavailable in this workspace; production readiness remains unverified.

## Confirmed issues and priorities

1. **Critical:** `POST /api/matches/search` accepted anonymous requests and invoked AI. It now requires a verified claimant. The existing claimant layout already requires sign-in, so the public homepage and sign-in modal remain unchanged.
   A new database reservation RPC also caps claimant searches at ten per hour and two concurrent searches globally by default, and blocks simultaneous requests with the same idempotency key before inference.
2. **High:** API lifespan started the combined queue worker in every process whenever Supabase was configured. Idle polling was every five seconds. Matching and email polling are now separately enabled and both default off; idle polling is configurable and defaults to 30 seconds when enabled.
3. **High:** Only a local Ollama gateway existed. The RunPod adapter uses authenticated `/run` submission and `/status/{job_id}` polling, strict Pydantic validation, model name, schema, and base64 image fields. It does not repeat an ambiguous submission. Job IDs are included in provider errors for investigation.
4. **High:** Placement and retrieval simulation routes could change state with a kiosk session. They now require `SIMULATION_ENABLED=true`, which is rejected in staging and production. The sensor simulator remains behind its independent kiosk and Pi controls.
5. **Medium:** `/health` made fresh Ollama, database, and Storage calls. `/livez` is process only; `/readyz` caches database and Storage results for 30 seconds. The deeper `/health` route now requires admin authorization. RunPod readiness never wakes a GPU.
6. **Medium:** The item-placed matching path fetched fleet inventory for each new item and again for every report. The Supabase repository now looks up the exact occupied item once and reuses it for report evaluation.
7. **Medium:** Retrieval logs refreshed every five seconds even though completed records change infrequently. The interval is now 30 seconds, with existing focus and storage events retained; overlapping and hidden requests are skipped.
8. **Medium:** The hardware diagnostics page and proxy were public. Both now require the configured Supabase admin identity and role.
9. **High:** Two ten-MiB images could exceed Vercel's default 4.5 MB Function request cap and RunPod `/run`'s 10 MB cap. Camera capture now produces at most two-MB JPEGs per photo using bounded quality fallback at the original pixel dimensions; the frontend and RunPod adapter reject oversized combined requests before inference. Backend decoding runs in a bounded thread pool rather than on the event loop. Image quality for small text and objects has not been benchmarked.

## Files and changes

- `services/api/app/config.py`, `main.py`, `worker.py`, `integrations/runpod.py`, and `routes/health.py`: provider configuration, startup control, dedicated queue command, health checks, and production API docs isolation.
- `services/api/app/routes/matches.py`, `found_items.py`, `retrieval_sessions.py`, and `missing_reports.py`: claimant gate, search reservation, simulation gate, and admin matching retry.
- `services/api/app/services/email_notifications.py`, `missing_reports.py`, and `repositories/supabase_found_items.py`: worker polling and retry count, exact item lookup.
- `frontend/app/hardware-debug/page.tsx`, `api/hardware-debug/route.ts`, `app/api/kiosk/[...path]/route.ts`, `app/kiosk/_hooks/cameraCapture.ts`, `libs/api/sauli.ts`, and `admin/_components/RetrievalLogs.tsx`: admin guards, upload and timeout bounds, and less frequent log refresh.
- `services/Dockerfile`, `.dockerignore`, `.env.example`, and `requirements.txt`: CPU deployment and server-only configuration; pytest remains in `requirements-dev.txt`.
- API tests were updated for intentional auth and simulation behavior, with mocked RunPod tests added.

`supabase/migrations/202612230001_sauli_search_budget.sql` adds one non-destructive reservation table and two service-role-only RPCs. The user reports executing this migration successfully in Supabase; the local review did not connect to that database. The migration must be present before deploying the API; otherwise paid search fails closed with `SEARCH_BUDGET_UNAVAILABLE`. `supabase/reset_sauli_data.sql` was updated so an explicit all-unit development reset clears reservations. The reset script remains outside migrations and was not run. No Auth account, Storage object, or hardware threshold was changed.

## Inference architecture and compatibility

`AI_PROVIDER=ollama` retains the existing local gateway and model. `AI_PROVIDER=runpod` creates a pooled HTTP client and sends the configured `OLLAMA_MODEL` explicitly. The adapter expects RunPod's **queue-based official Ollama worker** interface, not a generic OpenAI endpoint. The worker advertises `messages`, `model`, `format`, and `options`, and returns native Ollama chat output. The serverless envelope supplies job status and ID. [RunPod request and job documentation](https://docs.runpod.io/serverless/endpoints/send-requests) and the [official worker interface](https://github.com/runpod-workers/worker-ollama/blob/main/README.md) were checked on 2026-12-23. The user confirmed an official worker deployment identified as v1.3.0, native Ollama model source, and `OLLAMA_MODEL=qwen3.5:9b-q8_0`. The v1.3.0 tag and deployed image digest could not be retrieved from the available public source; therefore this version's exact image forwarding, JSON schema forwarding, and option forwarding remain **unverified**. The current repository's interface documents schema and options but does not provide a two-image example. The Hugging Face GGUF projector limitation does not apply to the stated native Ollama model source. Verify two-image vision, schema output, and options with an approved paid smoke test before switching production traffic. No model or quantization fallback is performed by SAULI, and returned model names are checked.

RunPod status handling covers queued, in-progress, completed, failed, cancelled, and timed-out states. The adapter never automatically resubmits after POST timeout, because RunPod warns that the first submission may already have queued. It attempts `/cancel/{job_id}` when its caller is cancelled. A submitted job's ID is returned in timeout errors. It is **not yet persisted** in a database, and there is no status-resume API; thus client retry after an ambiguous kiosk outcome remains a duplicate-cost risk. Claimant searches now have durable reservations that block such retries. A production rollout needs durable job identifiers and a result-resume flow for every inference operation. The worker interface does not document native Ollama's `think` parameter, so this adapter does not send it. Reasoning-disable compatibility must be established against the deployed image.

Found-item analysis remains two inferences: image consistency and full item analysis. They were not combined because no image-based equivalence benchmark was available. The current universal `num_ctx=12288` and `num_predict=3072` remain unchanged for the same reason; narrower per-operation budgets require representative output and accuracy measurements. Captured JPEGs are limited to two MB each to fit the Vercel proxy, with up to three quality levels and no pixel resizing. Existing backend storage and sensitive document handling are unchanged. [Vercel's default 4.5 MB request cap](https://vercel.com/docs/functions/limitations) and [RunPod's 10 MB `/run` cap](https://docs.runpod.io/serverless/workers/handler-functions) were checked. Small-text and identifying-mark quality still requires a representative physical benchmark.

## Request and cost estimates

These are arithmetic estimates from code, not observed production traffic or provider billing.

| Operation | Before | After | Assumption |
| --- | ---: | ---: | --- |
| Idle queue RPCs per API process per 30-day month | up to 2,073,600 | 0 by default; up to 345,600 when both workers are enabled | One five-second cycle before, one 30-second cycle after; two claim RPCs per cycle when both queues are enabled. Actual counts depend on enabled features and queue activity. |
| Retrieval log requests per continuously visible admin tab per 30 days | 518,400 | 86,400 | Five versus 30 seconds; focus/events add requests. |
| Found-item AI calls | 2 | 2 | Consistency plus analysis, with malformed-response repair still possible. |
| Search AI calls for N eligible items | 1 + ceil(N/10), plus fallback calls | Same | One query extraction; batch comparison size ten; malformed or incomplete batches cause individual calls. |
| New item matching inventory queries | One fleet query plus repeated fleet queries per report | One exact occupied-item lookup, reused | Search and report queries are still needed. |

The default disabled worker removes idle queue polling, but queued matching and notification work will **not run** until a dedicated worker process is enabled. If matching and email are both enabled, each idle cycle still does one claim RPC for each enabled queue. Actual GPU savings cannot be estimated responsibly without measured inference duration, cold-start frequency, selected GPU price, and worker idle time. Formula: estimated GPU cost = billed worker seconds × actual GPU price per second; compare provider invoices to this estimate. No paid benchmark was sent.

## Security and development isolation

Claimant search now depends on `get_claimant_user`. Kiosk analysis continues to depend on a registered browser kiosk session. Admin role checks remain server side. Simulation routes are unavailable by default; `SIMULATION_ENABLED` cannot be true in staging or production. Production Swagger, ReDoc, and OpenAPI routes are disabled. Hardware debug access is checked in the page and its data route. Backend `/api/hardware/public` still exposes sanitized telemetry; its exposure should be reviewed separately before production rollout.

## Environment and deployment

Set `ENVIRONMENT=production`, `AI_PROVIDER=runpod`, `RUNPOD_ENDPOINT_ID`, `RUNPOD_API_KEY`, `OLLAMA_MODEL=qwen3.5:9b-q8_0`, Supabase server credentials, `RETRIEVAL_TOKEN_PEPPER` (stable random value of at least 32 characters), `SAULI_ADMIN_USER_ID`, `FRONTEND_ORIGIN`, `FRONTEND_BASE_URL`, and the direct hardware device map. Use `MATCHING_WORKER_ENABLED=true` and `EMAIL_WORKER_ENABLED=true` only in one designated queue-processing process; leave them false in web replicas. Enable `EMAILJS_ENABLED` only with valid provider settings. Keep all secrets off Vercel `NEXT_PUBLIC_*` variables. `WORKER_IDLE_POLL_SECONDS=30`, `MATCHING_JOB_MAX_ATTEMPTS=3`, `SEARCH_HOURLY_LIMIT=10`, `SEARCH_CONCURRENCY_LIMIT=2`, `RUNPOD_TIMEOUT_SECONDS=240`, `AI_REQUEST_TIMEOUT_SECONDS=245`, and `RUNPOD_POLL_SECONDS=2` can be tuned. Do not enable simulation in production. The Vercel kiosk proxy is bounded at 260 seconds with `maxDuration=300`, matching [Hobby's current 300-second ceiling](https://vercel.com/docs/plans/hobby); longer cold starts require a durable asynchronous status flow before raising this timeout. The total found-item operation has a 245-second limit in RunPod mode, so the two inference calls must both fit within it.

Build with `docker build -f services/Dockerfile -t sauli-api services`. Run the image with an injected server-only environment file and port 8000. Use `/livez` for process health and `/readyz` for dependency readiness. The container runs one non-root Uvicorn process without reload. Run a **single separate** instance of the same image with command `python -m app.worker` and the worker flags enabled; keep those flags false on the web container. Avoid scaling the queue process horizontally until queue lease renewal and partial-job resume are implemented.

The CPU server must join the same Tailscale tailnet as the Pi. Configure `HARDWARE_DIRECT_DEVICES` with each registered device UUID, private `.ts.net` or 100.64.0.0/10 address, and matching token. Keep the Pi HTTP service bound to loopback and expose it only through private Tailscale Serve. Verify the CPU server can reach the Pi privately and that revocation still blocks commands. Do not make port 8765 public. Point Vercel `NEXT_PUBLIC_API_BASE_URL` at the HTTPS CPU backend origin; keep CORS `FRONTEND_ORIGIN` equal to the Vercel origin.

For RunPod, start with Flex workers, minimum/active zero, maximum one, one 24 GB GPU, and a bounded execution timeout longer than the model's observed cold start plus inference. Configure the worker's **same** `OLLAMA_MODEL`; verify the model is actually present and vision-capable. The official worker's model cache and network volume options may reduce billed cold-start work, but storage can add fixed cost. With min workers zero, first users pay cold-start latency; longer idle timeout improves subsequent latency while billing idle GPU seconds. Benchmark with authorized test jobs only after confirming endpoint image, vision support, queue limit, and price. Do not change live RunPod resources or spend credits as part of this repository change.

## Verification and remaining risks

- FastAPI: 183 passed after the final changes; mocked RunPod mapping, model mismatch, status polling, cancellation, ambiguous-timeout, and search reservation tests included.
- Pi controller: 234 passed with explicit pytest temp directory and `pythonpath=src`.
- ESP32 lighting policy: 9 passed. No firmware build or device flash was performed.
- Frontend: 67 passed; TypeScript check and production build passed. ESLint passed with one pre-existing `ItemCaptureStep` hook dependency warning.
- Live **local Ollama** `qwen3.5:9b-q8_0` integration: strict text JSON returned `answer=5`; a two-image structured request returned `color=red` and `same_object=true`; an authenticated FastAPI search using an in-memory repository returned HTTP 200. These tests did not write Supabase records or contact RunPod.
- Backend container startup and cloud-to-Pi connectivity were not exercised. No live Supabase, RunPod, or desktop-off transaction was exercised.

### Hardware deployment impact

This change set does not modify the Raspberry Pi controller, ESP32 firmware, their configuration files, or the direct hardware transport API. The Raspberry Pi does **not** require redeployment, and the ESP32 does **not** require reflashing for this change set. Backend simulation endpoints now return 403 unless `SIMULATION_ENABLED=true` in development, and the frontend hardware diagnostics page/API require admin authorization. The browser kiosk proxy has updated upload and timeout bounds; its normal direct hardware commands and sensor protocol are unchanged.

Major remaining work: kiosk and IP rate limits and quotas; durable RunPod job resume and cancellation; global concurrency across **all** inference operations (the new global cap covers claimant searches only); matching job lease renewal and progress checkpoints; safe bounded fallback comparisons and cache invalidation; full image-size and Vercel-body benchmarking; server pagination of admin logs; comprehensive polling lifecycle changes; and structured metrics/cost accounting. Search reservations retain ambiguous outcomes and refuse resubmission, but do not yet expose a recovery endpoint for such jobs. Current matching attempt cap is enforced by the worker using durable `attempt_count`; a lease-expired job may be claimed once more before being marked failed, but no inference runs on that excess claim. Manual retry resets the count through an admin-only route. These gaps mean the service is **not yet ready for an unrestricted paid production launch**.

## Rollback and suggested commits

Rollback the application image and Vercel deployment together. Keep the old desktop Ollama endpoint available until a full cloud transaction is proven. Setting `AI_PROVIDER=ollama` selects the old gateway; worker flags can be disabled to stop queue processing. The additive search reservation table and RPCs can remain unused by the older API; no data reset is needed. Review a separate database rollback only if required. Suggested commits: `Add RunPod queue adapter and provider config`; `Require claimant search and reserve search budgets`; `Isolate simulations and make workers opt-in`; `Add CPU image and production runbook`.

## Desktop shutdown checklist

1. Configure Vercel, Supabase, CPU backend secrets, and the tailnet endpoint; confirm no secret is in a public frontend variable.
2. Verify exact RunPod worker image, vision-capable Qwen model and quantization, structured JSON, two-image input, cold start, and timeout with an authorized test budget.
3. Apply any separately reviewed future database migrations before enabling features that depend on them; do not run a reset.
4. Test a full deposit, claimant search, missing report, match, QR retrieval, email (if enabled), and failed-AI behavior with the desktop powered off.
5. Verify P-06, P-08, M-02, and M-04 remain disabled, physical door and weight safeguards still work, and the Pi is unreachable from the public internet.
6. Review cloud and RunPod invoices and logs, rotate any desktop-stored secrets, then decommission the desktop services.
