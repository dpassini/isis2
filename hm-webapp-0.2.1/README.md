# hm-webapp

Web UI and API for the PXE host manager: automatic host discovery, an inventory
database, and a queue of actions (wipe, upload, download, rescue, ...) that hosts
pick up either at their next PXE boot or immediately while waiting in the agent.

Version: see `VERSION` (also shown in the UI footer and at `/api/version`).

## How it works

```
host PXE boots -> iPXE -> /boot.ipxe (static bootstrap) -> GET /boot?mac=...&uuid=...
                                                              |
        unknown / never inventoried -> boot agent, hm.action=register
        action queued               -> boot agent with that action (one-shot)
        default boot = agent        -> boot agent, hm.action=wait
        otherwise                   -> `exit`: boot the local disk
```

- **Discovery** happens in `/boot`: the MAC (plus UUID/serial/vendor/product from
  SMBIOS) is recorded before Linux even starts, so even a host that can't boot the
  image shows up.
- **Agent** (`hm-agent` in the PXE image) checks in with a hardware inventory, runs
  any action from the kernel command line, then stays in **wait mode**, polling
  `/api/agent/next` every few seconds. Actions queued in the UI start within seconds.
- Actions are **one-shot**: dispatched exactly once, then tracked
  queued -> dispatched -> running -> done/failed.
- If the web app is down, the bootstrap script falls back to the local disk.

## Install (Debian 13, after setup-pxe-server.sh)

```bash
tar xzf hm-webapp-<version>.tgz && cd hm-webapp-<version>
sudo PXE_IP=10.0.0.1 PXE_SUBNET=10.0.0.0/24 ./install.sh
```

The installer: creates the `hm-webapp` user and a virtualenv in `/opt/hm-webapp`
(needs internet for pip), writes `/etc/hm-webapp.env` (with a generated UI password),
installs the systemd unit, adds nginx config, and replaces `/srv/http/boot.ipxe`
with the bootstrap script (the old one is saved as `boot.ipxe.phase1`).

Then rebuild the PXE image so it has the matching agent: `sudo ./build-image.sh agent`
in the hm-build directory.

**Upgrade:** extract the new tarball and run `./install.sh` again. The database and
`/etc/hm-webapp.env` are kept. If `python3`, `curl`, etc. are already installed, the
installer skips `apt` entirely. Use `SKIP_APT=1` to forbid apt on air-gapped hosts.

**Install apt warnings** (`Not live until…`, `not-after date`): almost always the server
clock is wrong. Check `timedatectl status`, enable NTP (`sudo timedatectl set-ntp true`),
wait a minute, then re-run `./install.sh`.

## Network layout and security

| Where | What is reachable |
|---|---|
| PXE side, `http://<PXE_IP>/` | static files (`/live`, `boot.ipxe`), `GET /boot`, `POST /api/agent/*`. **No authentication.** |
| Admin UI, `http://<mgmt IP>:8080/` | everything, HTTP basic auth, PXE subnet denied by nginx |

- The app itself listens on `127.0.0.1:8000` only.
- The agent API is unauthenticated, so anyone on the PXE network can register hosts or
  report fake status. Keep the PXE network isolated. Per-host tokens are a good next step.
- All values that reach an iPXE script or the kernel command line are validated against
  strict whitelists (disk paths, image names, host names).
- The UI blocks cross-site POSTs (Origin/Referer check), since browsers send basic-auth
  credentials cross-site. Put TLS in front of it before exposing it beyond a lab.

## Configuration (`/etc/hm-webapp.env`)

| Variable | Default | |
|---|---|---|
| `HM_DB` | `/var/lib/hm-webapp/hm.db` | SQLite file |
| `HM_SERVER_IP` | `10.0.0.1` | address clients use; goes into generated scripts |
| `HM_HTTP_BASE` | `http://$HM_SERVER_IP` | where `/live/vmlinuz` etc. are served |
| `HM_AGENT_PORT` | `80` | port the agent uses (nginx) |
| `HM_UI_USER` / `HM_UI_PASSWORD` | `admin` / generated | empty password disables auth (dev only) |
| `HM_AGENT_ONLINE_SECONDS` | `30` | agent counts as online if it polled this recently |
| `HM_AGENT_POLL_SECONDS` | `5` | poll interval suggested to agents |
| `HM_IMAGES_DIR` | see install | `/srv/http/images` if that path is a mount, else `/var/lib/hm-webapp/images` with a symlink at `/srv/http/images` |
| `HM_UPLOAD_MAX_BYTES` | `0` | per-artifact cap (`0` = unlimited) |

Restart after changes: `sudo systemctl restart hm-webapp`.

## Agent API (what hm-agent speaks)

| Endpoint | Form fields | Reply |
|---|---|---|
| `POST /api/agent/checkin` | mac, manufacturer, product, serial, uuid, cpu_model, cpu_count, mem_bytes, disks (lsblk -J), nics (ip -j addr), agent_version | `host_id=`, `name=`, `poll=` |
| `POST /api/agent/next` | mac | `action=none` or `action=wipe`, `action_id=`, `disk=`, `image=`, `after=`; `action=checkin` if unregistered |
| `POST /api/agent/status` | mac, status (started/running/progress/done/failed/info), detail, action_id | `ok` |
| `POST /api/agent/upload/{artifact}?mac=&image=` | small body (`manifest.json`) | `ok bytes=N` |
| `PUT /api/agent/upload/{artifact}?mac=&image=` | streamed body (`*.partclone.zst`, `*.raw.zst`; use with `curl -T -`) | `ok bytes=N` |
| `GET /api/agent/download/{image}/{artifact}?mac=` | stream one stored artifact | raw bytes |
| `GET /boot` | mac, uuid, serial, manufacturer, product | iPXE script |

Replies are plain `key=value` lines so the bash agent needs no JSON tooling.

## Development

```bash
python3 -m unittest discover -s tests -v      # logic + template tests (no web deps needed)
pip install -r requirements-dev.txt           # adds the HTTP tests (FastAPI TestClient)
HM_DB=/tmp/hm.db HM_UI_PASSWORD= uvicorn hm_webapp.main:app --port 8000
```

Layout: `hm_webapp/core.py` (all logic), `db.py` (schema; bump `SCHEMA_VERSION` and add
migrations when it changes), `ipxe.py` (script generation), `main.py` (routes),
`templates/`, `static/`, `deploy/` (systemd, nginx, bootstrap script).

## Releasing

Edit `VERSION`, then `./make-tarball.sh [outdir]` creates `hm-webapp-<version>.tgz`
containing a top-level `hm-webapp-<version>/` directory.

## Not built yet

Linux upload needs hm-agent 0.2.1+ and hm-webapp 0.1.2+; **wipe** (0.2.9+) zeros all disks;
download in the agent,
Windows/BitLocker upload, image management UI, per-host agent tokens,
IPMI/Wake-on-LAN to reboot hosts into the agent, multi-user accounts.
