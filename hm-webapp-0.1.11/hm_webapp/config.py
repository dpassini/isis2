"""Configuration (environment variables, normally set in /etc/hm-webapp.env)."""
import os
import pathlib

APP_DIR = pathlib.Path(__file__).resolve().parent
ROOT_DIR = APP_DIR.parent


def _read_version() -> str:
    for p in (ROOT_DIR / "VERSION", APP_DIR / "VERSION"):
        if p.exists():
            return p.read_text().strip()
    return "0.0.0-dev"


VERSION = _read_version()

# SQLite database file
DB_PATH = os.environ.get("HM_DB", "/var/lib/hm-webapp/hm.db")

# Address the PXE clients use to reach this server (generated iPXE scripts and
# the kernel command line point here)
SERVER_IP = os.environ.get("HM_SERVER_IP", "10.0.0.1")
HTTP_BASE = os.environ.get("HM_HTTP_BASE", f"http://{SERVER_IP}")   # serves /live/*
AGENT_PORT = int(os.environ.get("HM_AGENT_PORT", "80"))              # agent API (via nginx)

# UI login (HTTP basic auth). Empty password disables auth (dev only!)
UI_USER = os.environ.get("HM_UI_USER", "admin")
UI_PASSWORD = os.environ.get("HM_UI_PASSWORD", "")

# An agent that polled within this many seconds counts as "online"
AGENT_ONLINE_SECONDS = int(os.environ.get("HM_AGENT_ONLINE_SECONDS", "30"))
# Poll interval suggested to agents in wait mode
AGENT_POLL_SECONDS = int(os.environ.get("HM_AGENT_POLL_SECONDS", "5"))

# Uploaded disk images (manifest + partclone streams). install.sh sets HM_IMAGES_DIR
# to /srv/http/images when that path is a dedicated mount, else /var/lib/.../images
# with /srv/http/images as a symlink.
IMAGES_DIR = os.environ.get("HM_IMAGES_DIR", "/var/lib/hm-webapp/images")
# Per-artifact size limit (0 = unlimited). nginx should allow large bodies on the upload route.
UPLOAD_MAX_BYTES = int(os.environ.get("HM_UPLOAD_MAX_BYTES", "0"))
