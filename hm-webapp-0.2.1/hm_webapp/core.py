"""Business logic: discovery, boot decisions, action queue, agent API.

No web-framework imports here, so everything is unit-testable.
All functions take an open sqlite3 connection; callers wrap writes in db.tx().
"""
import json
import re
import sqlite3

from . import config, db

MAC_RE = re.compile(r"^[0-9a-f]{2}(:[0-9a-f]{2}){5}$")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,62}$")
DISK_RE = re.compile(r"^/dev/[A-Za-z0-9][A-Za-z0-9._/-]{0,39}$")
IMAGE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
IFACE_RE = re.compile(r"^[A-Za-z0-9._-]{1,40}$")

ACTIONS = ("wait", "shell", "info", "rescue", "wipe", "upload", "download", "multicast_download")
NEEDS_DISK = ("upload", "download", "multicast_download")
NEEDS_IMAGE = ("upload", "download", "multicast_download")
MCAST_PASS_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
AFTER_CHOICES = ("wait", "reboot", "poweroff")
STATUS_REPORTS = ("started", "running", "progress", "done", "failed", "info")
ACTIVE_STATUSES = ("queued", "dispatched", "running")
TERMINAL_STATUSES = ("done", "failed", "canceled", "missed")


EMPTY_INVENTORY = {"cpu_model": "", "cpu_count": 0, "mem_bytes": 0, "disks": [], "nics": []}


class ValidationError(ValueError):
    pass


class NotFound(LookupError):
    pass


# ------------------------------------------------------------------ cleaning
def clean(value, limit: int = 120) -> str:
    """Printable, trimmed, length-limited string (safe to store and display)."""
    s = "".join(ch for ch in str(value or "") if ch.isprintable())
    return s.strip()[:limit]


def norm_mac(value):
    m = clean(value, 40).lower().replace("-", ":")
    if not MAC_RE.match(m) or m in ("00:00:00:00:00:00", "ff:ff:ff:ff:ff:ff"):
        return None
    return m


def default_name(mac: str) -> str:
    return "host-" + mac[-8:].replace(":", "")


def _int(value, default=0) -> int:
    try:
        return max(0, int(str(value).strip()))
    except (TypeError, ValueError):
        return default


def _json(value):
    try:
        return json.loads(value) if value else None
    except ValueError:
        return None


# ------------------------------------------------------------------ hosts
def get_host(conn, host_id: int):
    row = conn.execute("SELECT * FROM hosts WHERE id=?", (host_id,)).fetchone()
    if row is None:
        raise NotFound(f"host {host_id}")
    return row


def upsert_host(conn, mac, ip="", uuid="", serial="", manufacturer="", product=""):
    """Find or create a host by MAC. Returns (row, created)."""
    ts = db.now()
    uuid, serial = clean(uuid, 64), clean(serial, 64)
    manufacturer, product = clean(manufacturer), clean(product)
    ip = clean(ip, 64)

    row = conn.execute("SELECT * FROM hosts WHERE mac=?", (mac,)).fetchone()
    if row is None:
        cur = None
        for name in (default_name(mac), "host-" + mac.replace(":", "")):
            try:
                cur = conn.execute(
                    "INSERT INTO hosts(mac,name,uuid,serial,manufacturer,product,"
                    "last_ip,first_seen,last_seen) VALUES (?,?,?,?,?,?,?,?,?)",
                    (mac, name, uuid, serial, manufacturer, product, ip, ts, ts),
                )
                break
            except sqlite3.IntegrityError:
                continue
        if cur is None:
            raise RuntimeError("could not allocate a host name")
        db.add_event(conn, cur.lastrowid, f"Discovered via PXE from {ip or 'unknown address'}")
        return get_host(conn, cur.lastrowid), True

    conn.execute(
        "UPDATE hosts SET last_seen=?,"
        " last_ip=COALESCE(NULLIF(?,''), last_ip),"
        " uuid=COALESCE(NULLIF(?,''), uuid),"
        " serial=COALESCE(NULLIF(?,''), serial),"
        " manufacturer=COALESCE(NULLIF(?,''), manufacturer),"
        " product=COALESCE(NULLIF(?,''), product)"
        " WHERE id=?",
        (ts, ip, uuid, serial, manufacturer, product, row["id"]),
    )
    return get_host(conn, row["id"]), False


def update_host_settings(conn, host_id, name, default_boot, notes):
    name = clean(name, 63)
    if not NAME_RE.match(name):
        raise ValidationError("Name must be letters, digits, '.', '_' or '-' (max 63 chars).")
    if default_boot not in ("local", "agent"):
        raise ValidationError("Default boot must be 'local' or 'agent'.")
    host = get_host(conn, host_id)
    try:
        conn.execute(
            "UPDATE hosts SET name=?, default_boot=?, notes=? WHERE id=?",
            (name, default_boot, clean(notes, 1000), host_id),
        )
    except sqlite3.IntegrityError:
        raise ValidationError(f"The name '{name}' is already in use.")
    db.add_event(conn, host_id, f"Settings changed (name={name}, default boot={default_boot})")
    return host


def delete_host(conn, host_id):
    host = get_host(conn, host_id)
    conn.execute("DELETE FROM hosts WHERE id=?", (host_id,))
    return host


def decorate_host(conn, row) -> dict:
    """Host dict plus computed state for the UI."""
    h = dict(row)
    ts = db.now()
    h["online"] = h["agent_last_seen"] > 0 and ts - h["agent_last_seen"] <= config.AGENT_ONLINE_SECONDS
    active = conn.execute(
        "SELECT * FROM actions WHERE host_id=? AND status IN ('queued','dispatched','running') "
        "ORDER BY CASE status WHEN 'running' THEN 0 WHEN 'dispatched' THEN 1 ELSE 2 END, id LIMIT 1",
        (h["id"],),
    ).fetchone()
    h["active"] = dict(active) if active else None
    if not h["checked_in"]:
        h["state"], h["state_class"] = "discovered", "warn"
    elif h["online"] and h["active"] and h["active"]["status"] in ("dispatched", "running"):
        h["state"], h["state_class"] = f"busy: {h['active']['action']}", "busy"
    elif h["online"]:
        h["state"], h["state_class"] = "agent: waiting", "ok"
    else:
        h["state"], h["state_class"] = "not in agent", "muted"
    try:
        parsed = json.loads(h["inventory"] or "{}")
    except ValueError:
        parsed = {}
    h["inv"] = {**EMPTY_INVENTORY, **(parsed if isinstance(parsed, dict) else {})}
    return h


# ------------------------------------------------------------------ actions
def validate_action(action, disk="", image="", after="wait"):
    action = clean(action, 20)
    disk, image, after = clean(disk, 60), clean(image, 80), clean(after, 20) or "wait"
    if action not in ACTIONS:
        raise ValidationError(f"Unknown action '{action}'.")
    if after not in AFTER_CHOICES:
        raise ValidationError(f"Unknown 'after' choice '{after}'.")
    args = {}
    # wipe zeros every local disk on the agent; disk field (if submitted) is not used.
    if action in NEEDS_DISK:
        if not DISK_RE.match(disk) or ".." in disk:
            raise ValidationError("A valid disk like /dev/sda is required.")
        args["disk"] = disk
    if action in NEEDS_IMAGE:
        if not IMAGE_RE.match(image):
            raise ValidationError("An image name (letters, digits, . _ -) is required.")
        args["image"] = image
    if action == "multicast_download":
        raise ValidationError(
            "Multicast deploy must be started from Deploy groups, not the per-host action form."
        )
    return action, args, after


def validate_multicast_args(args: dict) -> dict:
    role = clean(args.get("role", ""), 10)
    if role not in ("sender", "receiver"):
        raise ValidationError("multicast role must be sender or receiver.")
    disk = clean(args.get("disk", ""), 60)
    image = clean(args.get("image", ""), 80)
    if not DISK_RE.match(disk) or ".." in disk:
        raise ValidationError("A valid disk like /dev/sda is required.")
    if not IMAGE_RE.match(image):
        raise ValidationError("A valid image name is required.")
    mcast_pass = clean(args.get("mcast_pass", ""), 80)
    if not MCAST_PASS_RE.match(mcast_pass):
        raise ValidationError("Invalid multicast passphrase.")
    try:
        sid = int(args.get("session_id", 0))
    except (TypeError, ValueError):
        raise ValidationError("Invalid session_id.")
    if sid <= 0:
        raise ValidationError("Invalid session_id.")
    try:
        min_wait = max(0, min(int(args.get("min_wait", 20)), 600))
        max_wait = max(min_wait, min(int(args.get("max_wait", 80)), 3600))
    except (TypeError, ValueError):
        raise ValidationError("Invalid min_wait/max_wait.")
    return {
        "role": role,
        "disk": disk,
        "image": image,
        "mcast_pass": mcast_pass,
        "session_id": sid,
        "min_wait": min_wait,
        "max_wait": max_wait,
    }


def queue_action(conn, host_id, action, disk="", image="", after="wait", user=""):
    action, args, after = validate_action(action, disk, image, after)
    return queue_action_with_args(conn, host_id, action, args, after=after, user=user)


def queue_action_with_args(
    conn, host_id, action: str, args: dict, after: str = "wait", user: str = ""
) -> int:
    action = clean(action, 20)
    after = clean(after, 20) or "wait"
    if action not in ACTIONS:
        raise ValidationError(f"Unknown action '{action}'.")
    if after not in AFTER_CHOICES:
        raise ValidationError(f"Unknown 'after' choice '{after}'.")
    if action == "multicast_download":
        args = validate_multicast_args(args)
    else:
        _, args, after = validate_action(action, args.get("disk", ""), args.get("image", ""), after)
    get_host(conn, host_id)
    cur = conn.execute(
        "INSERT INTO actions(host_id, action, args, after, created, created_by) VALUES (?,?,?,?,?,?)",
        (host_id, action, json.dumps(args), after, db.now(), clean(user, 60)),
    )
    log_args = {k: v for k, v in args.items() if k != "mcast_pass"}
    desc = " ".join([action] + [f"{k}={v}" for k, v in log_args.items()])
    db.add_event(conn, host_id, f"Queued: {desc} (after: {after}) by {clean(user, 60) or 'unknown'}")
    return cur.lastrowid


def cancel_action(conn, action_id, user=""):
    act = conn.execute("SELECT * FROM actions WHERE id=?", (action_id,)).fetchone()
    if act is None:
        raise NotFound(f"action {action_id}")
    if act["status"] == "queued":
        conn.execute("UPDATE actions SET status='canceled', finished=?, detail='canceled by admin' WHERE id=?",
                     (db.now(), action_id))
        db.add_event(conn, act["host_id"], f"Canceled queued {act['action']}#{action_id}")
    elif act["status"] in ("dispatched", "running"):
        conn.execute("UPDATE actions SET status='failed', finished=?, detail='marked failed by admin' WHERE id=?",
                     (db.now(), action_id))
        db.add_event(conn, act["host_id"], f"Marked {act['action']}#{action_id} as failed", "warn")
    return act["host_id"]


def action_view(row) -> dict:
    a = dict(row)
    try:
        args = json.loads(a["args"] or "{}")
    except ValueError:
        args = {}
    safe = {k: v for k, v in args.items() if k != "mcast_pass"}
    if args.get("mcast_pass"):
        safe["mcast_pass"] = "(set)"
    a["args_text"] = " ".join(f"{k}={v}" for k, v in safe.items())
    return a


def list_actions(conn, host_id, limit=20):
    rows = conn.execute("SELECT * FROM actions WHERE host_id=? ORDER BY id DESC LIMIT ?", (host_id, limit))
    return [action_view(r) for r in rows]


ACTIVE_STATUSES = ("queued", "dispatched", "running")
TERMINAL_STATUSES = ("done", "failed", "canceled", "missed")


def list_all_actions(conn, limit: int = 500, filter: str = "all") -> list[dict]:
    """All actions with host names (tasks page). filter: all|active|done"""
    limit = max(1, min(int(limit), 2000))
    base = (
        "SELECT a.*, h.name AS host_name, h.mac AS host_mac "
        "FROM actions a JOIN hosts h ON h.id = a.host_id "
    )
    if filter == "active":
        placeholders = ",".join("?" * len(ACTIVE_STATUSES))
        rows = conn.execute(
            f"{base} WHERE a.status IN ({placeholders}) ORDER BY a.id DESC LIMIT ?",
            (*ACTIVE_STATUSES, limit),
        ).fetchall()
    elif filter == "done":
        placeholders = ",".join("?" * len(TERMINAL_STATUSES))
        rows = conn.execute(
            f"{base} WHERE a.status IN ({placeholders}) ORDER BY a.id DESC LIMIT ?",
            (*TERMINAL_STATUSES, limit),
        ).fetchall()
    else:
        rows = conn.execute(f"{base} ORDER BY a.id DESC LIMIT ?", (limit,)).fetchall()
    out = []
    for r in rows:
        a = action_view(r)
        a["host_name"] = r["host_name"]
        a["host_mac"] = r["host_mac"]
        out.append(a)
    return out


def delete_action(conn, action_id: int, user: str = "") -> int:
    """Remove an action row (multicast_session_actions removed via FK CASCADE)."""
    act = conn.execute("SELECT * FROM actions WHERE id=?", (action_id,)).fetchone()
    if act is None:
        raise NotFound(f"action {action_id}")
    conn.execute("DELETE FROM actions WHERE id=?", (action_id,))
    who = clean(user, 60) or "admin"
    db.add_event(
        conn,
        act["host_id"],
        f"Deleted {act['action']}#{action_id} (was {act['status']}) by {who}",
        "warn",
    )
    return act["host_id"]


def list_events(conn, host_id, limit=60):
    return [dict(r) for r in conn.execute(
        "SELECT * FROM events WHERE host_id=? ORDER BY id DESC LIMIT ?", (host_id, limit))]


def _next_queued(conn, host_id):
    return conn.execute(
        "SELECT * FROM actions WHERE host_id=? AND status='queued' ORDER BY id LIMIT 1", (host_id,)
    ).fetchone()


def _dispatch(conn, act, via):
    cur = conn.execute(
        "UPDATE actions SET status='dispatched', dispatched=? WHERE id=? AND status='queued'",
        (db.now(), act["id"]),
    )
    if cur.rowcount != 1:
        return False
    db.add_event(conn, act["host_id"], f"Dispatched {act['action']}#{act['id']} ({via})")
    return True


def action_params(act) -> dict:
    """Parameters handed to the agent (kernel cmdline or poll response)."""
    args = json.loads(act["args"] or "{}")
    p = {"action": act["action"], "action_id": act["id"], "after": act["after"]}
    for key in (
        "disk",
        "image",
        "role",
        "mcast_pass",
        "min_wait",
        "max_wait",
        "sender_delay",
        "mcast_broadcast",
        "session_id",
    ):
        if args.get(key) is not None and args.get(key) != "":
            p[key] = args[key]
    return p


# ------------------------------------------------------------------ PXE boot decision
def decide_boot(conn, host) -> dict:
    """What should this host do right now?  -> {'kind': 'agent'|'local', 'params': {...}}"""
    hid = host["id"]
    if not host["checked_in"]:
        db.add_event(conn, hid, "Booting agent to register (no inventory yet)")
        return {"kind": "agent", "params": {"action": "register", "after": "wait"},
                "reason": "registering new host"}

    act = _next_queued(conn, hid)
    if act is not None and _dispatch(conn, act, "PXE boot"):
        return {"kind": "agent", "params": action_params(act),
                "reason": f"running queued action {act['action']}"}

    if host["default_boot"] == "agent":
        db.add_event(conn, hid, "Booting agent (default boot: agent, waiting for work)")
        return {"kind": "agent", "params": {"action": "wait", "after": "wait"},
                "reason": "waiting for work"}

    db.add_event(conn, hid, "Known host, nothing queued: booting local disk")
    return {"kind": "local", "params": {}, "reason": "booting local disk"}


# ------------------------------------------------------------------ agent API
def build_inventory(f) -> dict:
    """Turn the agent's form fields into a clean inventory dict."""
    disks = []
    j = _json(f.get("disks", ""))
    devices = j.get("blockdevices", []) if isinstance(j, dict) else []
    for d in devices[:64]:
        if not isinstance(d, dict) or d.get("type") not in (None, "disk"):
            continue
        name = clean(d.get("name", ""), 40)
        if not IFACE_RE.match(name):
            continue
        size = _int(d.get("size"))
        if size == 0:          # empty card readers, zram0, ...
            continue
        disks.append({
            "name": name,
            "path": f"/dev/{name}",
            "size": size,
            "model": clean(d.get("model") or "", 80),
            "serial": clean(d.get("serial") or "", 80),
            "rotational": str(d.get("rota")).lower() in ("1", "true"),
            "transport": clean(d.get("tran") or "", 20),
        })
    nics = []
    j = _json(f.get("nics", ""))
    for n in (j if isinstance(j, list) else [])[:64]:
        if not isinstance(n, dict) or n.get("ifname") in (None, "lo"):
            continue
        addrs = []
        for a in n.get("addr_info", []) or []:
            if isinstance(a, dict) and a.get("family") == "inet" and a.get("local"):
                addrs.append(clean(f"{a['local']}/{a.get('prefixlen', '')}", 50))
        nics.append({
            "name": clean(n.get("ifname"), 40),
            "mac": clean(n.get("address", ""), 20),
            "state": clean(n.get("operstate", ""), 16),
            "addrs": addrs,
        })
    return {
        "cpu_model": clean(f.get("cpu_model", ""), 120),
        "cpu_count": _int(f.get("cpu_count")),
        "mem_bytes": _int(f.get("mem_bytes")),
        "disks": disks,
        "nics": nics,
    }


def agent_checkin(conn, mac, ip, f):
    host, created = upsert_host(
        conn, mac, ip, f.get("uuid", ""), f.get("serial", ""),
        f.get("manufacturer", ""), f.get("product", ""),
    )
    inv = build_inventory(f)
    conn.execute(
        "UPDATE hosts SET inventory=?, checked_in=1, agent_last_seen=?, agent_version=? WHERE id=?",
        (json.dumps(inv), db.now(), clean(f.get("agent_version", ""), 30), host["id"]),
    )
    gib = inv["mem_bytes"] / 2**30
    db.add_event(conn, host["id"],
                 f"Agent checked in: {len(inv['disks'])} disk(s), {len(inv['nics'])} NIC(s), {gib:.1f} GiB RAM")
    return get_host(conn, host["id"])


def agent_next(conn, mac, ip) -> dict:
    """Poll from an agent in wait mode. Returns a dict for the key=value reply."""
    host, _ = upsert_host(conn, mac, ip)
    conn.execute("UPDATE hosts SET agent_last_seen=? WHERE id=?", (db.now(), host["id"]))
    reply = {"poll": config.AGENT_POLL_SECONDS}
    if not host["checked_in"]:
        reply["action"] = "checkin"
        return reply
    act = _next_queued(conn, host["id"])
    if act is not None and _dispatch(conn, act, "agent poll"):
        reply.update(action_params(act))
        return reply
    reply["action"] = "none"
    return reply


def agent_status(conn, mac, status, detail="", action_id=None, ip=""):
    host = conn.execute("SELECT * FROM hosts WHERE mac=?", (mac,)).fetchone()
    if host is None:
        raise NotFound("unknown host")
    status, detail = clean(status, 20), clean(detail, 400)
    if status not in STATUS_REPORTS:
        raise ValidationError(f"bad status '{status}'")
    ts = db.now()
    conn.execute("UPDATE hosts SET agent_last_seen=?, last_seen=?, last_ip=COALESCE(NULLIF(?,''), last_ip) WHERE id=?",
                 (ts, ts, clean(ip, 64), host["id"]))
    label = status
    level = "info"
    act = None
    if action_id:
        act = conn.execute("SELECT * FROM actions WHERE id=? AND host_id=?", (action_id, host["id"])).fetchone()
    if act is not None:
        label = f"{act['action']}#{act['id']} {status}"
        if status == "running" and act["status"] in ("queued", "dispatched"):
            conn.execute("UPDATE actions SET status='running' WHERE id=?", (act["id"],))
        elif status == "progress":
            conn.execute("UPDATE actions SET detail=? WHERE id=?", (detail, act["id"]))
        elif status in ("done", "failed") and act["status"] not in ("canceled", "missed"):
            conn.execute("UPDATE actions SET status=?, finished=?, detail=? WHERE id=?",
                         (status, ts, detail, act["id"]))
            if act["action"] == "multicast_download":
                from . import multicast as mcast_mod

                mcast_mod.on_multicast_agent_status(conn, act, status, ts)
    if status == "failed":
        level = "error"
    db.add_event(conn, host["id"], f"{label}: {detail}" if detail else label, level)
    return host
