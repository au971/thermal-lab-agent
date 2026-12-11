# Thermal Lab Agent

[![License: Apache 2.0](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)
![Python 3.11](https://img.shields.io/badge/python-3.11-blue.svg)
![Node >= 22.19](https://img.shields.io/badge/node-%3E%3D22.19-green.svg)

Thermal Lab Agent lets a chat agent run heating experiments on lab hardware.
You ask for something like "heat the plate to 60 °C in 2 minutes and hold it
for 5". The agent sets up the run, the backend drives the power supply, a
vision model reads the temperature off a camera image, and the agent reports
the measured result.

> [!WARNING]
> This software switches real power supplies and lasers. It has safety
> interlocks (see [Safety](#safety)), but the safety of your setup is your
> responsibility. Run it on a trusted network only: the backend gives its API
> token to any client that can reach it.

## Features

- Chat agent built on [Pi Coding Agent](https://www.npmjs.com/package/@earendil-works/pi-coding-agent)
  that starts, watches, pauses and reports experiments.
- One run model for every experiment: a temperature target, a list of steps,
  multi-round heat/cool loops, presets, saved skills, or Python the agent
  writes. Each run is recorded with its data.
- Closed-loop temperature control on a 2 s tick. The controller recognises
  the specimen by its cold resistance and learns its heat capacity and heat
  loss during the ramp.
- Up to six cameras in the web console. An OpenAI- or Anthropic-compatible
  vision model reads the temperature display.
- Campaigns (multi-run searches where the agent picks each candidate), a lab
  notebook, and an activity timeline where you can pause, stop or take over a
  run.
- Commissioning of new instruments: the agent records an instrument's
  commands in a profile, and a short armed hardware test must pass before the
  instrument can be controlled.
- Email reports through Resend, SMTP or a webhook.

## Architecture

```mermaid
flowchart LR
    Browser["Web console<br/>(Vue 3, port 5173)"]
    Agent["Agent service<br/>(Node, port 3000)"]
    Backend["Lab OS backend<br/>(FastAPI, port 8000)"]
    Watchdog["Power watchdog"]
    LLM["Chat model API"]
    VLM["Vision model API"]
    HW["Power supplies, lasers, cameras"]

    Browser -- chat --> Agent
    Browser -- REST / SSE --> Backend
    Agent -- tools over HTTP --> Backend
    Agent --> LLM
    Backend --> VLM
    Backend --> HW
    Watchdog -. lasers and outputs off if the backend stops .-> HW
```

| Process | Stack | Entry point | Default URL |
|---|---|---|---|
| Backend ("Lab OS") | Python 3.11, FastAPI, SQLite | `lab_os/main.py` | `http://127.0.0.1:8000` |
| Agent service | Node.js, Express, Pi Coding Agent | `lab_agent/server.js` | `http://127.0.0.1:3000` |
| Web console | Vue 3, TypeScript, Vite, Element Plus, ECharts | `lab_frontend/` | `http://localhost:5173` |
| Power watchdog | Python | `lab_os/power_watchdog.py` | — |

In a deployment the backend also serves the built console on port 8000.

## Hardware

| Device | Connection | Driver |
|---|---|---|
| Multicomp Pro MP711057 DC supply | USB-serial (CH340) | CH340 |
| Siglent SPD3303C DC supply | USB VISA | NI-VISA runtime |
| 808 nm laser module (on/off) | USB-serial (CP2102) | Silicon Labs CP210x |
| Fluence Jasper X0 laser (status, shutter, power setpoint; experimental) | RS-232 (PL2303) | PL2303 |
| UVC cameras, up to six | USB | none |

The Jasper X0 driver is experimental and has not been tested on hardware
yet. Emission is switched on in the Fluence GUI, not by this software.

Other serial, VISA, TCP, OPC UA or SiLA 2 instruments can be added as
instrument profiles. The backend starts without any hardware attached.
Development and hardware testing happen on Windows; the macOS and Linux
deploy scripts get less testing.

## Getting started

You need Python 3.11, Node.js 22.19 or newer, an API key for a chat model, and
a vision model endpoint for temperature readout (a local vLLM server works).

Install (Windows, PowerShell):

```powershell
git clone <repository-url> thermal-lab-agent
cd thermal-lab-agent\lab_os
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
copy config.local.json.example config.local.json
cd ..\lab_agent;    npm ci
cd ..\lab_frontend; npm ci
```

On macOS or Linux the venv's Python is `.venv/bin/python` and the copy command
is `cp`.

Edit `lab_os/config.local.json` (see [Configuration](#configuration)), then
start the four processes, each in its own terminal:

```powershell
cd lab_os;       .\.venv\Scripts\python.exe main.py            # backend
cd lab_os;       .\.venv\Scripts\python.exe power_watchdog.py  # watchdog
cd lab_agent;    npm start                                     # agent service
cd lab_frontend; npm run dev                                   # web console
```

`deploy/dev/start_all_windows.bat` and `deploy/dev/start_all_macos_linux.sh`
start all four at once.

Open `http://localhost:5173`, add a chat model provider and its key in the
settings, and send a message.

## Configuration

Settings that belong to one machine are gitignored:

| Setting | File | How to set it |
|---|---|---|
| Power supply address, cameras, vision model URL / model / key, URL overrides | `lab_os/config.local.json` | copy `config.local.json.example` and edit |
| Chat model providers and keys | `lab_agent/.pi/model-config.json` | web console settings |
| Email sender and recipients | `email` in `lab_os/config.local.json` | web console, Email Settings |
| Backend API token | `lab_os/auth-token.json` | created on first start |

Service URLs come from `shared/endpoints.json`. A machine can override them in
`config.local.json` (`backend_url`, `agent_url`, `frontend_url`) or with
`LAB_BACKEND_URL`, `LAB_AGENT_URL` and `LAB_FRONTEND_URL`.

## Safety

The checks sit below the agent, in the backend and a separate process, so they
apply to anything that drives the hardware:

- Each output has one owner at a time (a lease). If the owner stops renewing
  it, the output is switched off.
- Every power supply write is checked against voltage, current and power
  limits. Turning an output off is always allowed.
- Two camera readings at or above the temperature limit (100 °C by default)
  switch off every output and close the laser shutter.
- A run stops when the supply is lost, the readings freeze, go flat or jump,
  the sensor saturates, or the temperature overshoots for too long.
- If the backend stops answering, the power watchdog closes the Jasper
  shutter, switches the 808 nm laser off and keeps it off, and switches the
  DC supplies off.
- The agent can write only inside `lab_os/agent_workspace/`, cannot read
  credential files and cannot restart the services. This guards against
  mistakes; it is not a sandbox.
- Starting hardware shows an approval card unless you switch the chat to Auto
  mode. Opening the Jasper shutter always needs a beam-path confirmation. A
  new instrument needs a passing hardware test first
  ([docs/HIL_ACCEPTANCE.md](docs/HIL_ACCEPTANCE.md)).

## Development

```text
lab_os/         backend, power watchdog, runtime data (gitignored)
lab_agent/      agent service; tools and skills in .pi/
lab_frontend/   web console
shared/         endpoint and UI-state definitions used by all three
contracts/      OpenAPI document and JSON Schemas
deploy/         launchd and systemd units, dev launchers
tools/          contract generator, hardware probe scripts
docs/           hardware-test checklist
```

Tests (Windows paths; use `.venv/bin/python` elsewhere):

```powershell
cd lab_os;       .\.venv\Scripts\python.exe -m pytest -q    # backend
cd lab_agent;    node --test tests/*.test.mjs                # agent service
cd lab_frontend; npx vitest run; npm run build               # web console
npm ci; node --test shared/tests/*.test.mjs                  # shared modules (repo root)
npm run contracts:check                                      # OpenAPI is current (repo root)
```

Run `npm run contracts:generate` after changing an API route or schema.
[AGENTS.md](AGENTS.md) describes the architecture, conventions and safety
rules in detail.

## Deployment

[deploy/README.md](deploy/README.md) covers a first install in `/opt/lab-os`
on macOS (launchd) or Linux (systemd). The deploy scripts update the code,
rebuild the console and restart the backend, agent and power watchdog.

## Contributing

Issues and pull requests are welcome. Read [AGENTS.md](AGENTS.md) first. New
features need tests, and machine-specific data (serial numbers, IP addresses,
credentials, experiment data) stays out of the repository.

## License

Licensed under the [Apache License, Version 2.0](LICENSE). The software is
provided "as is", without warranty of any kind. It drives real power supplies
and lasers: you are responsible for the safety of your own setup.
