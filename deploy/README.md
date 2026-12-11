# Deployment

Unattended installs run three services from `/opt/lab-os`: the backend (which
also serves the built web console on port 8000), the agent service (port 3000)
and the power watchdog.

| File | Purpose |
|---|---|
| `deploy-macos.sh`, `lab-os-*.plist`, `macos-run.sh`, `logpipe.py` | macOS, launchd |
| `deploy-linux.sh`, `lab-os-*.service` | Linux, systemd |
| `dev/start_all_*` | development: start all four processes in terminals |

## macOS

The services are launchd agents of one user, because macOS gives camera
access only to processes in a logged-in session. For a lab machine that runs
on its own:

- turn on automatic login for that user (System Settings > Users & Groups;
  FileVault must be off);
- `sudo pmset -a sleep 0 disksleep 0 autorestart 1` (no sleep, power on after
  a power cut);
- turn off automatic installation of macOS updates.

Install Python 3.11 and Node.js 22 or newer for that user. Homebrew no longer
supports Intel Macs; [uv](https://docs.astral.sh/uv/) and the Node.js
`darwin-x64` tarball both install under `~/.local` without sudo:

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
~/.local/bin/uv python install 3.11
```

Then clone and deploy:

```bash
sudo mkdir -p /opt/lab-os && sudo chown "$USER" /opt/lab-os
git clone <repository-url> /opt/lab-os
cp /opt/lab-os/lab_os/config.local.json.example /opt/lab-os/lab_os/config.local.json  # then edit it
/opt/lab-os/deploy/deploy-macos.sh
```

The script:

- moves to the newest release tag (`--ref main` or `--ref v0.1.0` picks
  another version);
- refuses to run while a lease is held or a campaign is running (`--force`
  overrides);
- installs dependencies only when the lock files changed, and rebuilds the
  console when the version changed;
- installs and restarts the three launchd agents;
- waits up to 60 s for the backend and agent, and rolls back to the previous
  version if they do not come up.

To update from another machine:

```bash
ssh <user>@<host> /opt/lab-os/deploy/deploy-macos.sh
```

Logs are in `/opt/lab-os/logs/`, one file per service, capped at 10 MB with
five old files kept.

## Linux

Create the deploy user and give it the serial ports, then clone and run the
script (it needs sudo for systemctl):

```bash
sudo useradd --system --home /opt/lab-os labos
sudo usermod -aG dialout labos
sudo mkdir -p /opt/lab-os && sudo chown labos /opt/lab-os
sudo -u labos git clone <repository-url> /opt/lab-os
sudo -u labos python3.11 -m venv /opt/lab-os/lab_os/.venv
sudo -u labos cp /opt/lab-os/lab_os/config.local.json.example /opt/lab-os/lab_os/config.local.json
/opt/lab-os/deploy/deploy-linux.sh
```

Run the script again to update: it pulls, reinstalls dependencies, rebuilds
the console and restarts the services. Logs: `journalctl -u lab-os-backend`
(or `-agent`, `-watchdog`).

## Notes

- The units bind to `0.0.0.0` and allow any CORS origin, so the console works
  from other machines on the LAN. Keep the host on a trusted network.
- Open `http://<host>:8000` and add a chat model provider in the settings.
