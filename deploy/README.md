# Deployment

Unattended installs run three services from `/opt/lab-os`: the backend (which
also serves the built web console on port 8000), the agent service (port 3000)
and the power watchdog. The units here assume that path and a deploy user
named `labos`; edit them if yours differ.

| File | Purpose |
|---|---|
| `deploy-macos.sh`, `lab-os-*.plist` | macOS, launchd (per-user agents) |
| `deploy-linux.sh`, `lab-os-*.service` | Linux, systemd |
| `dev/start_all_*` | development: start all four processes in terminals |

## First-time setup

```bash
sudo mkdir -p /opt/lab-os && sudo chown "$USER" /opt/lab-os
git clone <repository-url> /opt/lab-os
cd /opt/lab-os

python3.11 -m venv lab_os/.venv
cp lab_os/config.local.json.example lab_os/config.local.json   # then edit it
```

On Linux, create the deploy user and give it the serial ports:

```bash
sudo useradd --system --home /opt/lab-os labos
sudo usermod -aG dialout labos
sudo chown -R labos /opt/lab-os
```

Then run the deploy script once. It installs the dependencies, builds the
console, installs the service units and starts them:

```bash
deploy/deploy-macos.sh    # macOS, as the deploy user
deploy/deploy-linux.sh    # Linux, needs sudo
```

Open `http://<host>:8000` and add a chat model provider in the settings.

## Updates

Run the same script again: it pulls, reinstalls dependencies, rebuilds the
console and restarts all three services.

## Notes

- The units bind to `0.0.0.0` and allow any CORS origin, so the console works
  from other machines on the LAN. Keep the host on a trusted network.
- macOS writes logs to `/opt/lab-os/logs/`; on Linux use
  `journalctl -u lab-os-backend` (or `-agent`, `-watchdog`).
- These scripts are less tested than the Windows development setup.
