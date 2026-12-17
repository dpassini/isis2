"""Deploy groups and multicast download sessions."""
from __future__ import annotations

import json
import secrets
import sqlite3

from . import core, db
from .core import DISK_RE, IMAGE_RE, ValidationError, NotFound, clean

MISSED_DETAIL = "missed multicast deploy (did not join before sender finished)"
SENDER_FAILED_DETAIL = "multicast deploy failed (sender aborted)"


def list_groups(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        "SELECT g.*, (SELECT COUNT(*) FROM deploy_group_members m WHERE m.group_id=g.id) AS n_members "
        "FROM deploy_groups g ORDER BY g.name"
    ).fetchall()
    return [dict(r) for r in rows]


def get_group(conn: sqlite3.Connection, group_id: int) -> dict:
    row = conn.execute("SELECT * FROM deploy_groups WHERE id=?", (group_id,)).fetchone()
    if row is None:
        raise NotFound(f"group {group_id}")
    g = dict(row)
    members = conn.execute(
        "SELECT m.role, h.id AS host_id, h.name, h.mac "
        "FROM deploy_group_members m JOIN hosts h ON h.id=m.host_id "
        "WHERE m.group_id=? ORDER BY m.role DESC, h.name",
        (group_id,),
    ).fetchall()
    g["members"] = [dict(r) for r in members]
    return g


def create_group(conn: sqlite3.Connection, name: str, notes: str = "", user: str = "") -> int:
    name = clean(name, 63)
    if not name or not core.NAME_RE.match(name):
        raise ValidationError("Group name: letters, digits, '.', '_' or '-' (max 63).")
    cur = conn.execute(
        "INSERT INTO deploy_groups(name, notes, created) VALUES (?,?,?)",
        (name, clean(notes, 500), db.now()),
    )
    return cur.lastrowid


def delete_group(conn: sqlite3.Connection, group_id: int) -> None:
    if conn.execute("SELECT id FROM deploy_groups WHERE id=?", (group_id,)).fetchone() is None:
        raise NotFound(f"group {group_id}")
    conn.execute("DELETE FROM deploy_groups WHERE id=?", (group_id,))


def set_member(conn: sqlite3.Connection, group_id: int, host_id: int, role: str) -> None:
    get_group(conn, group_id)
    core.get_host(conn, host_id)
    role = clean(role, 10)
    if role not in ("sender", "receiver"):
        raise ValidationError("Role must be sender or receiver.")
    if role == "sender":
        other = conn.execute(
            "SELECT host_id FROM deploy_group_members WHERE group_id=? AND role='sender' AND host_id!=?",
            (group_id, host_id),
        ).fetchone()
        if other:
            raise ValidationError("Group already has a sender; change that host to receiver first.")
    conn.execute(
        "INSERT INTO deploy_group_members(group_id, host_id, role) VALUES (?,?,?) "
        "ON CONFLICT(group_id, host_id) DO UPDATE SET role=excluded.role",
        (group_id, host_id, role),
    )


def remove_member(conn: sqlite3.Connection, group_id: int, host_id: int) -> None:
    conn.execute(
        "DELETE FROM deploy_group_members WHERE group_id=? AND host_id=?",
        (group_id, host_id),
    )


def queue_action_on_group(
    conn: sqlite3.Connection,
    group_id: int,
    action: str,
    disk: str = "",
    image: str = "",
    after: str = "wait",
    user: str = "",
) -> list[int]:
    """Queue the same action on every member (e.g. wipe entire lab)."""
    g = get_group(conn, group_id)
    if not g["members"]:
        raise ValidationError("Group has no members.")
    aids: list[int] = []
    for m in g["members"]:
        aids.append(
            core.queue_action(conn, m["host_id"], action, disk, image, after=after, user=user)
        )
    return aids


def start_multicast_deploy(
    conn: sqlite3.Connection,
    group_id: int,
    image: str,
    disk: str,
    after: str = "reboot",
    min_wait: int = 20,
    max_wait: int = 80,
    sender_delay: int = 120,
    mcast_broadcast: bool = False,
    user: str = "",
) -> int:
    """Queue multicast_download on every group member; returns session id."""
    g = get_group(conn, group_id)
    if not g["members"]:
        raise ValidationError("Group has no members.")
    senders = [m for m in g["members"] if m["role"] == "sender"]
    if len(senders) != 1:
        raise ValidationError("Group needs exactly one sender.")
    if len(g["members"]) < 2:
        raise ValidationError("Need at least one receiver besides the sender.")
    if not DISK_RE.match(disk) or ".." in disk:
        raise ValidationError("A valid disk like /dev/sda is required.")
    if not IMAGE_RE.match(image):
        raise ValidationError("A valid image name is required.")
    min_wait = max(0, min(int(min_wait), 600))
    max_wait = max(min_wait, min(int(max_wait), 3600))
    sender_delay = max(0, min(int(sender_delay), 3600))
    mcast_pass = secrets.token_urlsafe(18)

    cur = conn.execute(
        "INSERT INTO multicast_sessions(group_id, image, disk, status, created, created_by) "
        "VALUES (?,?,?,?,?,?)",
        (group_id, image, disk, "running", db.now(), clean(user, 60)),
    )
    session_id = cur.lastrowid

    for m in g["members"]:
        args = {
            "role": m["role"],
            "session_id": session_id,
            "image": image,
            "disk": disk,
            "mcast_pass": mcast_pass,
            "min_wait": min_wait,
            "max_wait": max_wait,
        }
        if mcast_broadcast:
            args["mcast_broadcast"] = 1
        if m["role"] == "sender" and sender_delay:
            args["sender_delay"] = sender_delay
        aid = core.queue_action_with_args(
            conn, m["host_id"], "multicast_download", args, after=after, user=user
        )
        conn.execute(
            "INSERT INTO multicast_session_actions(session_id, action_id, host_id, role) "
            "VALUES (?,?,?,?)",
            (session_id, aid, m["host_id"], m["role"]),
        )
        db.add_event(
            conn,
            m["host_id"],
            f"Multicast session #{session_id} queued ({m['role']}, action #{aid})",
        )

    db.add_event(
        conn,
        senders[0]["host_id"],
        f"Multicast deploy #{session_id} started for image {image} "
        f"({len(g['members'])} host(s); passphrase set for udpcast stream)",
    )
    return session_id


def session_actions(conn: sqlite3.Connection, session_id: int) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT a.*, m.role AS mcast_role FROM multicast_session_actions m "
        "JOIN actions a ON a.id=m.action_id WHERE m.session_id=? ORDER BY a.id",
        (session_id,),
    ).fetchall()


def _mark_missed(conn: sqlite3.Connection, act: sqlite3.Row, ts: int, detail: str) -> None:
    if act["status"] not in ("queued", "dispatched"):
        return
    conn.execute(
        "UPDATE actions SET status='missed', finished=?, detail=? WHERE id=?",
        (ts, detail, act["id"]),
    )
    db.add_event(
        conn,
        act["host_id"],
        f"multicast_download#{act['id']} missed: {detail}",
        "warn",
    )


def _mark_failed(conn: sqlite3.Connection, act: sqlite3.Row, ts: int, detail: str) -> None:
    if act["status"] not in ("queued", "dispatched", "running"):
        return
    conn.execute(
        "UPDATE actions SET status='failed', finished=?, detail=? WHERE id=?",
        (ts, detail, act["id"]),
    )
    db.add_event(conn, act["host_id"], f"multicast_download#{act['id']} failed: {detail}", "error")


def finalize_after_sender(conn: sqlite3.Connection, session_id: int, sender_action_id: int, ts: int) -> None:
    """Sender finished OK: hosts that never started are missed; cast already proceeded."""
    for row in session_actions(conn, session_id):
        if row["id"] == sender_action_id:
            continue
        _mark_missed(conn, row, ts, MISSED_DETAIL)
    recompute_session_status(conn, session_id)


def finalize_sender_failed(conn: sqlite3.Connection, session_id: int, sender_action_id: int, ts: int) -> None:
    for row in session_actions(conn, session_id):
        if row["id"] == sender_action_id:
            continue
        if row["status"] in ("queued", "dispatched"):
            _mark_missed(conn, row, ts, MISSED_DETAIL)
        elif row["status"] == "running":
            _mark_failed(conn, row, ts, SENDER_FAILED_DETAIL)
    conn.execute("UPDATE multicast_sessions SET status='failed' WHERE id=?", (session_id,))


def _prefer_local_boot_after_deploy(conn: sqlite3.Connection, session_id: int) -> None:
    """Next PXE (if any) should sanboot the restored disk, not wait in the agent."""
    for row in conn.execute(
        "SELECT host_id FROM multicast_session_actions WHERE session_id=?", (session_id,)
    ):
        hid = int(row["host_id"])
        cur = conn.execute(
            "UPDATE hosts SET default_boot='local' WHERE id=? AND default_boot='agent'",
            (hid,),
        )
        if cur.rowcount:
            db.add_event(conn, hid, "Multicast session done: default boot set to local disk")


def recompute_session_status(conn: sqlite3.Connection, session_id: int) -> None:
    rows = session_actions(conn, session_id)
    if not rows:
        return
    statuses = [r["status"] for r in rows]
    if any(s in ("queued", "dispatched", "running") for s in statuses):
        conn.execute(
            "UPDATE multicast_sessions SET status='running' WHERE id=? AND status!='failed'",
            (session_id,),
        )
        return
    if any(s == "failed" for s in statuses):
        sess = "failed"
    elif any(s == "missed" for s in statuses):
        sess = "partial"
    else:
        sess = "done"
    conn.execute("UPDATE multicast_sessions SET status=? WHERE id=?", (sess, session_id))
    if sess == "done":
        _prefer_local_boot_after_deploy(conn, session_id)


def on_multicast_agent_status(
    conn: sqlite3.Connection, act: sqlite3.Row, status: str, ts: int
) -> None:
    try:
        args = json.loads(act["args"] or "{}")
    except ValueError:
        return
    session_id = args.get("session_id")
    role = args.get("role")
    if session_id is None:
        return
    try:
        session_id = int(session_id)
    except (TypeError, ValueError):
        return
    if status == "done" and role == "sender":
        finalize_after_sender(conn, session_id, act["id"], ts)
    elif status == "failed" and role == "sender":
        finalize_sender_failed(conn, session_id, act["id"], ts)
    else:
        recompute_session_status(conn, session_id)