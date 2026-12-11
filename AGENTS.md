# AGENTS.md — repository guide for AI agents

The shared, committed guide for anyone working in this repository (an AI agent
or a human). Read it before editing. Before starting work, also check
`git log --oneline -10` and `git status`.

## Project

Thermal Lab Agent is a laboratory automation platform; "Lab OS" names its
backend. It controls DC power
supplies, lasers and up to six cameras (those in `camera_sources`), and runs VLM-based temperature
monitoring. An AI agent can run experiments on it with as little supervision as
possible. The design keeps safety in the hardware layer (leases, the electrical
envelope, the thermal guard, watchdogs), so the agent's tools and prompts can
stay permissive.

## Processes and commands

| Process | Tech | Entry | Default URL |
|---|---|---|---|
| Hardware backend | Python FastAPI + Uvicorn | `lab_os/main.py` | `http://127.0.0.1:8000` |
| Agent service | Node Express + Pi Coding Agent | `lab_agent/server.js` | `http://127.0.0.1:3000` |
| Frontend | Vue 3 + TypeScript + Vite + Element Plus + ECharts | `lab_frontend/` | `http://localhost:5173` |
| Power watchdog | Python, standalone | `lab_os/power_watchdog.py` | — |

Repository layout:

| Folder | Holds |
|---|---|
| `lab_os/` | Python backend, power watchdog, and the runtime data: `collected_data/`, `lab_data.db`, `agent_workspace/`, `config.local.json`, `auth-token.json` |
| `lab_agent/` | Node agent service: `server.js`, `agent_runtime/`, `.pi/` (extensions, skills, model config), its tests |
| `lab_frontend/` | Vue web console |
| `shared/` | Read by all three: `endpoints.json`, `ui_state.json`, their loaders and hand-written type declarations |
| `contracts/` | Committed OpenAPI and JSON Schemas |
| `lab_clients/`, `lab_training/` | MCP/CLI clients; training data pipeline. In development and gitignored, so they exist only in local checkouts |
| `tools/` | Repo-level tools: `contracts/` generators, `hardware_probes/` |
| `deploy/` | launchd/systemd units; `dev/` one-click launchers |

The agent's Pi sessions run with `lab_os/` as their working directory, so the
agent reads `collected_data/` and writes `agent_workspace/` by relative path;
its own code is `../lab_agent/` from there (`agent_runtime/paths.js`;
`LAB_OS_DIR` overrides the data folder).

The URLs have one source: `shared/endpoints.json`. The `backend_url` /
`agent_url` / `frontend_url` keys in `lab_os/config.local.json`, then the
`LAB_BACKEND_URL` / `LAB_AGENT_URL` / `LAB_FRONTEND_URL` environment
variables, override them (`LAB_OS_HOST` sets
the backend bind address, `LAB_OS_CORS_ORIGINS` the CORS list). The backend
(`config.py`), the agent (`shared/endpoints.mjs`), the Pi tools and the frontend
(`vite.config.ts` → `src/api/endpoints.ts`) all read it. The frontend replaces a
loopback host with the page's own host, so the UI works from another machine.

```powershell
# Backend (run from lab_os/; main.py uses top-level api./core. imports)
cd lab_os
.\.venv\Scripts\python.exe main.py

# Independent power watchdog (keep it running for any unattended run)
.\.venv\Scripts\python.exe power_watchdog.py

# Agent service (no build step; .pi extensions load at runtime through jiti)
cd ..\lab_agent; npm start

# Frontend
cd ..\lab_frontend; npm run dev        # npm run build for production

# Dev supervisor (from lab_os/): runs backend, agent and power watchdog (optionally Vite), restarts on exit
.\.venv\Scripts\python.exe tools/supervise.py --frontend

# Headless CLI client (from lab_os/; same API/auth as the web console;
# lives in ../lab_clients, which is local-only while in development)
.\.venv\Scripts\python.exe ..\lab_clients\lab_cli.py processes
.\.venv\Scripts\python.exe ..\lab_clients\lab_cli.py campaign watch <campaign_id>
.\.venv\Scripts\python.exe ..\lab_clients\lab_cli.py stop     # unified stop: turn + run + outputs
```

Tests and checks:

```powershell
# from lab_os/
.\.venv\Scripts\python.exe -m pytest -q                         # backend, tests/test_*.py
.\.venv\Scripts\python.exe tools/generate_contracts.py          # contracts/openapi.json
# only where the local-only lab_clients/ and lab_training/ exist
.\.venv\Scripts\python.exe -m pytest -q ..\lab_clients\tests    # MCP server and CLI
.\.venv\Scripts\python.exe ..\lab_clients\check_tool_parity.py  # Web/Pi vs MCP tool drift
.\.venv\Scripts\python.exe -m pytest -q ..\lab_training\tests   # training pipeline
# from lab_agent/
node --test tests/*.test.mjs                                    # agent service
# from lab_frontend/
npx vitest run; npm run build      # build runs vue-tsc first; `npm run typecheck` alone
# from the repository root (root package.json; npm install there once)
node --test shared/tests/*.test.mjs                             # shared modules, contract schemas
npm run contracts:generate                                      # API -> contracts/openapi.json
npm run contracts:check                                         # contracts/ must be current
```

Regenerate the contracts after changing any API route or schema;
`tests/test_contracts.py` fails otherwise. Python dependencies are pinned in
`lab_os/requirements.txt` (venv at `lab_os/.venv`). OPC UA and SiLA 2 support
(`asyncua`, `sila2`) is optional, in `lab_os/requirements-optional.txt`; without
it those profiles and discovery report that the package is not installed.
Node ≥ 22.19.

## Architecture map

### Backend layers

- `main.py`: app bootstrap, CORS, lifespan (database init, hardware init,
  lease recovery, lease watchdog, thermal guard, device watch, campaign
  scheduler). Backend `print()` output goes to the server terminal only.
- `api/routes_*.py`: thin HTTP routers. Endpoints delegate to `services/`,
  `automation/`, `devices/` or `instruments/`.
- `core/`: hardware singletons. `power_ctrl` is `PowerProxy`, which routes
  through the active `DcRuntime` (bundled MP711057/SPD3303C or an approved
  declarative driver). There are also `laser_ctrl`, the Jasper controller and
  `get_video_manager()` (OpenCV). Each one runs a hotplug thread that does a
  safe shutdown on disconnect.
- `services/`: Lab OS business logic. It covers:
  - plans (`plan_service.py`, fuzzy plan-name matching);
  - telemetry (`data_service.py`, CSV + SQLite);
  - VLM OCR (`vlm_service.py`, `POST /api/vlm/read`);
  - the VLM monitor (`vlm_monitor_service.py`), the only writer of plan rows
    and snapshots, on a fixed `sample_sec` grid;
  - email (`email_service.py`, Resend/SMTP/Webhook, settings in
    `config.local.json`);
  - leases, the thermal guard, device watch, agent events, lab notes and the
    activity timeline (see below);
  - agent scripts (`script_runner.py`, `/api/instruments/scripts`): Python in
    `agent_workspace/scripts`, run with `python -I -B` and an audit hook that
    blocks writes and deletes outside the workspace and reads of credential
    files.
- `automation/`: agent-owned automation. Nothing in `services/`, `core/` or the
  manual UI imports it.
  - `controller.py` + `control/`: closed-loop temperature control (see
    "Temperature control").
  - `runs/`: the durable run store, service and executor. Every top-level
    experiment is a `kind=protocol` run started through
    `POST /api/protocols/run`. Spec, steady-state, calibration, controller and
    `autonomous_loop` runs are capabilities a protocol calls, linked as
    children through `parent_run_id`.
  - `protocol_runs.py` / `protocol_capabilities.py` and `lab_os/lab_sdk/`: the
    agent-authored Python protocols. They cover validation, the restricted
    executor, and the `lab` capability surface (hardware through leases,
    `lab.run_loop`, `lab.notes`, `lab.science()` / `lab.decide()`).
  - `loop.py` / `loop_plan.py` / `loop_runs.py` / `loop_interface.py`: the
    multi-round heat/cool loop. An anomaly records an `awaiting_operator` run
    event and waits for the operator. `loop_interface.py` declares what the
    loop needs from Lab OS; `services/loop_io.py` implements it.
  - Campaigns:
    - `campaigns.py` (manifest + state machine), `candidates.py` (constraint
      and duplicate checks), `campaign_runner.py` (queue + scheduler) and
      `campaign_audit.py`;
    - `design_service.py` and `feasibility.py` / `plant_model.py` (design
      from objective and constraints; refuses when nothing is feasible),
      `processes.py` / `thermal_process.py` (process templates).
    - Candidates run as spec-recipe protocols (`runs.start_candidate` /
      `runs.candidate_result`). The agent is the only decision maker: it
      submits every candidate (there is no built-in optimizer) and a dead
      search pauses with the evidence for the agent to stop or redesign.
  - `operator_control.py`: operator takeover of a run or campaign (below).
  - `skills.py`, `recipes.py`, `templates/`: saved agent skills and recipes.
  - `lab_os_client.py`: the boundary to the Lab OS VLM read and monitor.
    In-process calls with the HTTP routes' contract (same checks, every
    failure as `LabOsApiError`, same time limits).
- `devices/`: device abstraction.
  - `transport.py` / `catalog.py`: discovery (read-only `*IDN?` probing).
  - `registry.py` and the adapters.
  - `bindings.py`: installation DC bindings in the `device_bindings` table.
  - `bundled.py` + `manifests/`: the bundled MP/SPD descriptors.
  - `dc_runtime.py` / `dc_driver.py`: the unified DC runtime and the bridge for
    approved drivers.
  - `envelope.py`: the electrical envelope.
  - `profile_adapter.py` / `driver_adapter.py`, `opcua.py`, `sila2.py`.
- `instruments/`: instrument knowledge and commissioning.
  - `profiles.py`: one profile record holding verified knowledge plus the
    embedded driver, HIL and approval state.
  - `research.py`: datasheet fetch with SSRF blocking.
  - `drivers.py`: declaration checks, approve and revoke.
  - `hil.py`: armed hardware-in-the-loop validation. A pass approves the
    driver and enables bounded control.
- MCP and CLI clients live outside `lab_os/`, in `lab_clients/` (in
  development, gitignored, local checkouts only)
  (`mcp_server.py`, launched by `mcp_lab_server.py`; `lab_cli.py`). They use
  the HTTP API only and import no `lab_os` code; `labos.py` locates the
  `lab_os` folder (`LAB_OS_DIR`) for URLs, the token and the skills. A dependency-free MCP
  stdio server over the same HTTP API, mirroring the Pi tools (`lab_*`). See
  `docs/MCP_LAB_OS.md` (local-only, like `lab_clients/`).
- Training lives outside `lab_os/`, in `lab_training/` (not part of the
  runtime; in development, gitignored, local checkouts only): Pi session files → SFT export, the OCR dataset and the model
  gate. The agent service keeps no second transcript; who answered each
  approval card goes to `agent_workspace/logs/approvals.log`.
- `models.py` / `database.py` / `migrations.py`: SQLAlchemy over `lab_data.db`
  (gitignored).

### Agent service (`lab_agent/`)

- `server.js`: `POST /api/agent/chat` (SSE: `text_delta`, `tool_start`,
  `tool_end`, `done`, `error`), durable turns, sessions and approvals.
- `agent_runtime/`: the runtime-neutral layer.
  - `pi.js` adapts Pi Coding Agent; `contract.js` normalizes its events.
  - `turn_manager.js`: durable turns with replay; a client can detach and
    reattach.
  - `approval.js` / `approval_mode.js`: two modes, `ask` and `auto`. Auto
    answers a select card only by the choice whose `value` is `approve`, never
    by wording. Question cards always wait for the user. In ask mode,
    CLI/MCP can answer through `/api/agent/approvals`.
  - `system_prompt.md`: the one static system prompt. The selected plan and
    approval mode arrive per turn through `turn_context.js`, so switching them
    keeps the session. Only a model change rebuilds it.
  - `event_consumer.js`: consumes backend agent events (below).
  - `model_gateway.js`: provider config, model discovery and fallback.
- `.pi/extensions/lab_os/tools/*.ts`: the agent tools. Each calls the backend
  through `callLabBackend()` (`utils/api.ts`), optionally pushes a UI event and
  returns text. The main ones:
  - `tool_run`: one entry for every experiment shape: `target_c`, `steps`,
    `rounds`, timed, `preset=steady_state|calibrate`, `skill`, or `source`
    (agent-written protocol code).
  - `tool_runs`: read, wait, stop, steer, controller report and finalize.
  - `tool_campaign`, `tool_skill`, `tool_notes` (the lab notebook), `tool_plan`.
  - Device tools, instrument commissioning (`tool_instrument_profile`,
    `tool_validate_instrument_hil`, `tool_run_script`, `tool_dc_binding`),
    email and `tool_control_ui`.

  The `.ts` files are loaded at runtime by jiti. There is no compile step:
  restart `server.js` after editing them. `server.js` scans the folder to build
  the allowed-tools list.
- `.pi/extensions/lab_os/permissions.ts`: a small accident-prevention gate.
  - Credential files are unreadable.
  - `write` / `edit` stay under `agent_workspace/`.
  - Shell commands may not write into runtime source.
  - The agent may not kill, start or restart the Lab OS services.
  - `git push`, `git reset --hard` and `git clean` are refused.
  - Network access, package installs and data files are allowed.
  - `read` / `write` / `edit` / `bash` are enabled; `powershell` / `find` /
    `ls` / `grep` are not.

  This is not an OS security boundary; hardware safety does not depend on it.
- `.pi/skills/*/SKILL.md`: agent playbooks (experiment, temperature-control,
  hardware, plans, data-analysis, email).
- `agent_workspace/` (gitignored): the agent's writable area (`scripts/`,
  `drafts/`, `exports/`, `plans/`, `imports/`, `logs/`). `logs/permissions.log`
  and `logs/scripts.log` are the audit trail of the agent's actions; keep them.
  Cleanup:
  - Session ownership: `logs/session_files.jsonl` records the files a chat
    session created under `scripts/`, `exports/` and `drafts/` (new files from
    the `write` tool, files a `tool_run_script` run creates, its result
    record). Deleting the chat session deletes them
    (`lab_agent/agent_runtime/workspace_files.js`,
    `lab_os/services/workspace_files.py`). Edits and overwrites keep the
    original owner; bash-written files and MCP downloads have none.
  - Retention: at backend start and every 24 h, files in `exports/`,
    `scripts/results/` and `drafts/` older than `workspace_retention_days`
    (`config.local.json`, default 30, `0` = off) are deleted. Scripts,
    `plans/`, `skills/`, `imports/` and `logs/` are never deleted by age.

### Hardware-layer safety

- **Leases** (`services/leases.py`, `GET /api/leases`): exclusive, heartbeat-
  renewed ownership of `dc:<device>:<channel>` (`*` = whole supply),
  `camera:<cam>`, `laser:808`, `laser:jasper` and `device:<id>`.
  - Acquiring is all-or-nothing.
  - An expired lease runs the resource's safe action (output off, laser off,
    shutter closed).
  - Leases left over after a restart are treated the same way.
  - Manual UI changes take a transient lease. The operator can force-release
    any lease (Devices panel).
- **Electrical envelope** (`devices/envelope.py`): every DC write, whoever
  makes it, is checked against the stricter of the global envelope and the
  device/binding limits. Turning an output off is never refused.
- **Thermal guard** (`services/thermal_guard.py`): two consecutive readings at
  or above `safety_max_temp_c` (default 100 °C) on any camera cut every DC
  output and laser, close the Jasper shutter, end every lease, and send a
  `safety_trip` event.
- **Power watchdog** (`power_watchdog.py`, a separate process):
  - If the backend is unreachable for about 6 s, it makes the hardware safe
    directly, lasers first: it closes the Jasper shutter (only after the port
    answers `*IDN?` as a Jasper), asserts the 808 serial break and keeps that
    port open until the backend answers again (the module reads an idle line
    as "on"), then forces the supplies off (MP over CH340 serial, SPD over
    VISA).
  - While the backend is alive, it force-releases overdue leases.

### Agent events, notes, takeover, activity

- `services/agent_events.py` (`/api/agent-events`): a durable backend → agent
  queue.
  - Kinds: `run_event` (finished, `awaiting_operator`, `campaign_decision`),
    `attempt_review`, `safety_trip`, `lease_expired`, and
    `device_offline` / `device_online` (from `services/device_watch.py`).
  - The agent service acks an event only after its turn ran, reopening the
    conversation from disk after a restart.
  - Events with no session, or about work the operator has taken over, land
    in the chat Inbox.
  - Pending events expire after 6 h.
- `services/lab_notes.py` (`/api/notes`): the lab notebook. A finished run's
  `lab.science()` / `lab.decide()` record becomes one note.
- **Operator takeover** (`automation/operator_control.py`): taking over pauses
  the run or campaign and sets `operator_control`.
  - While it is set, agent and MCP clients (identified by the `X-Lab-Client`
    header) get 409 on resume, continue, modify, skip or submit. Stop is
    always allowed.
  - Events about it go to the Inbox instead of waking the agent.
  - Handing back clears the mark and resumes.
- `services/activity.py` (`GET /api/activity?campaign_id=|run_id=`): one
  UTC-ordered timeline merging run events, agent events and lab notes for a
  campaign (its runs and their children) or a run.

### UI bridge and shared UI state

- `/api/ui/broadcast` fans `{action, payload}` out to every client of the SSE
  endpoint `/api/ui/stream-bridge` (no history replay).
  - Backend services call `broadcast_event()`.
  - Agent tools call `notifyFrontendUI()`.
  - The frontend's `useAgentBridge.ts` dispatches `state_changed`,
    `show_system_toast`, `show_agent_message` and `update_ui_state`.
- `shared/ui_state.json` is the one list of UI keys the agent may set
  (`tool_control_ui`). The Pi tools and the frontend `uiRegistry`
  (`src/api/uiState.ts`) read it. Add a key there, nowhere
  else.

### Frontend (`lab_frontend/src/`)

- `App.vue`: the shell. Its logic lives in composables:
  - `useModelSettings`, `useEmailSettings`, `useExperimentData`,
    `useCameras`, `useExperimentCommands`, `useDeviceControls`,
    `useChatAttachments`, `useMessageRendering`;
  - plus `useHardwareState`, `useExperimentTimers`, `useCharting` and
    `usePlanState`.

  `App.test.ts` mounts the whole shell as a smoke test.
- `SidebarPanel.vue`: a shell around `SidebarPowerLaserCard`,
  `SidebarPlanCard`, `SidebarCameraCard` and `SidebarEnvironmentCard`.
- Chat:
  - `ChatPanel.vue` hosts the chat; the menu opens Activity, Devices and the
    Inbox.
  - `useChatStream.ts` is a facade over `composables/chat/`: `chatState`,
    `useChatSession`, `useChatSend` and `useChatUiRequest`.
  - Streaming uses `fetch` + `ReadableStream`, because the agent endpoint is a
    POST.
- `ActivityPanel.vue`: the run/campaign list plus `RunDetail.vue` and
  `ActivityTimeline.vue` (pause, resume, stop, take over, hand back).
- `DevicesPanel.vue`: devices, online state, enabled/active DC, lease holders
  and force-release.
- `ExperimentRunPanel.vue`, `ExperimentToolbar.vue`, `VideoMatrixPanel.vue`,
  `ChartPanel.vue`, `AgentInbox.vue`.
- `src/api/*.ts`: HTTP clients. `endpoints.ts` resolves the URLs.

## Hardware

| Device | Transport | Notes |
|---|---|---|
| Multicomp Pro MP711057 | USB-serial CH340 (VID 1A86:7523), 115200 8N1 | Auto-detected port; SCPI-style ASCII; OVP/OCP and memory are write-only/ignored; output forced OFF on connect |
| Siglent SPD3303C | USB VISA (`USB0::0xF4EC::0x1430::…::INSTR`) | Needs the NI-VISA runtime + `pyvisa` |
| 808 nm laser | CP2102 USB-serial | Needs the Silicon Labs CP210x VCP driver |
| Jasper X0 | PL2303 USB-serial RS-232 | Driver only needed if a Jasper is connected |
| Thermal camera | UVC ("2K USB Camera"), 2560×1440 MJPG | `camera_format.cam2` in `config.py`; no vendor driver |

Hardware access is Windows-specific (OpenCV `CAP_DSHOW`, serial, VISA). The
backend starts cleanly with hardware absent. `config.local.json` holds
machine-specific settings (VLM endpoint, active power device, email, endpoint
overrides). `lab_agent/.pi/model-config.json` and `lab_os/auth-token.json` hold
agent credentials. All three are gitignored. **Never commit them.**

## Temperature control

`automation/controller.py` (with `automation/control/`) runs the closed loop:

1. Probe the cold resistance and identify the specimen's profile.
2. Apply feedforward with online C/k.
3. Correct with a receding-horizon slope and PI trim.
4. Read a fresh temperature every 2 s through the Lab OS VLM read (the same
   path as `POST /api/vlm/read`, called in-process).

One executor runs every closed-loop heater experiment:
`automation/control/engine.py` executes a list of steps (`ramp_temp`,
`hold_temp`, `hold_power`, `cool`, `wait`), one tick at a time through
`control/step_core.py` (reading, safety checks, model shadow, command shaping;
pure math in `automation/control_law.py`).
- A target run (`target_c`) is compiled by `control/target.py` into `ramp_temp`
  (catch-up slope, guard at target + 1.5 °C) + `hold_temp`, plus passive
  cooling; `target.py` also builds the target report (reach/hold/overshoot,
  profile candidate, run history).
- A declarative spec (`steps`, `steady_state`) is validated by
  `control/spec.py` and runs on the same engine with the spec report.
- Every step gets the same stops: supply disconnected or not delivering,
  frozen reading, saturation, over-temperature, lost sensor, and two readings
  above the step target + 5 °C. Calibration (`control/calibration.py`) is a
  separate open-loop fixed-power run.

Every run starts and stops the Lab OS monitor, which writes the plan/chart and
snapshots on the run's `sample_sec` grid. If the monitor cannot start, the run
aborts before heating. The controller never writes active profiles, plan rows
or snapshots.

- **Control law.** The law is fixed (smooth) with a 2 s tick. The agent's
  levers are target, ramp, hold, `max_power_w`, the active profile and
  `sample_sec`.
- **Readings.** Raw accepted readings feed the jump, flat, frozen and
  over-temperature checks. Control uses a median with an upward raw lead; three
  falling readings (each step <= 3 °C) are followed directly. A hold supplies
  the model loss at the setpoint, not at the measured temperature.
  Power changes are slew-limited, but cuts to zero are immediate.
- **Profiles** (the `thermal_profiles` table; run outcomes in
  `thermal_run_history`) are a small active registry used for feedforward
  only, never as a hard stop.
  - Each run emits a `profile_candidate`. The agent keeps, replaces or
    discards it with `tool_update_thermal_profile`.
  - If more than one active profile matches the probe, `profile_name` is
    required.
- **No stop-at-target yet.** `hold_sec=0` ends at the end of the ramp.

## Safety invariants

1. **One owner per resource.** Leases enforce it. Never drive the hardware
   around them (for example by opening a supply's port in a script while the
   backend runs).
2. **Never toggle camera streams from a control thread.** It once caused a
   crash with the PSU on.
3. Cut the output on every stop or error, and keep `power_watchdog.py` running
   for unattended runs.
4. Keep the sensor and hardware safety nets:
   - the 129 °C saturation stop, the max-temperature stop and the thermal
     guard;
   - failed, flat and frozen reading detection;
   - the jump allowance scaled by dt, and the overshoot stop;
   - the electrical envelope, and DC-supply-lost detection.

   The thermal model is a feedforward aid, not a safety sensor. Report
   model/reading divergence after a run; never cut a run on it.
5. The autonomous loop (`automation/loop*.py`, `services/loop_io.py`,
   `services/vlm_service.py`, `services/data_service.py`) is tuned production
   code. Changes there must keep its orchestration, triggering, sampling and
   disk-write behaviour unchanged, and need tests.

## Conventions

- Runtime data is gitignored: `collected_data/`, `lab_data.db` (runs,
  campaigns, thermal profiles, DC bindings, instrument profiles, leases,
  events, notes) and `agent_workspace/`. Treat it as data, not code.
- A new feature needs tests. After a change, run all three suites and the
  build, and regenerate the contracts if routes changed.
- Keep the Web/Pi and MCP tool surfaces in step (`check_tool_parity.py`, in
  the local-only `lab_clients/`).
- Commit small, scoped changes. Do not push unless asked.

## Machine-specific data

Nothing specific to one lab or one machine belongs in the repository:
instrument serial numbers, VISA resource names, hostnames and IPs (LAN, VPN,
VLM servers), user names, real names, e-mail addresses, credentials, raw probe
reports and experiment data.

- **Code defaults are generic.** `lab_os/config.py` `_DEFAULTS` is the one
  place for defaults; machine-specific keys (`visa_resource_name`,
  `jasper_serial_number`, `vlm_base_url`, ...) default to `""`. Never add a
  second fallback literal at the point of use (`config.get(key, "<real
  value>")`); read the configured value and fail clearly when it is empty.
- **Real values live outside git**: `lab_os/config.local.json` (copy
  `config.local.json.example`), environment variables, or the other gitignored
  files listed under "Hardware".
- **Docs use placeholders**: `C:\path\to\...`, `<SERIAL>`, `your-vllm-host`,
  `example.com`. Probe and run outputs stay in their gitignored `output/` or
  data folders; summarize them in docs without identifiers.
- **Tests use fake data**: `example.com` addresses, names such as alice/bob,
  and private IPs only in test files.
