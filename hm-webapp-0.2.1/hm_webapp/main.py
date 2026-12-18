"""hm-webapp: web UI + PXE boot/agent API.

Exposed to the PXE network (via nginx):  GET /boot, POST /api/agent/*
Everything else is the admin UI (HTTP basic auth, listens on the management side).
"""
import json
import secrets
from contextlib import asynccontextmanager
from urllib.parse import quote, urlparse

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool

from . import config, core, db, filters, ipxe, multicast, uploads


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init_db()
    yield


app = FastAPI(title="hm-webapp", version=config.VERSION, lifespan=lifespan,
              docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=str(config.APP_DIR / "static")), name="static")
templates = Jinja2Templates(directory=str(config.APP_DIR / "templates"))
filters.register(templates.env)
templates.env.globals["version"] = config.VERSION
templates.env.globals["ACTIONS"] = core.ACTIONS
templates.env.globals["HOST_QUEUE_ACTIONS"] = tuple(
    a for a in core.ACTIONS if a != "multicast_download"
)
templates.env.globals["NEEDS_DISK"] = core.NEEDS_DISK
templates.env.globals["NEEDS_IMAGE"] = core.NEEDS_IMAGE
templates.env.globals["AFTER_CHOICES"] = core.AFTER_CHOICES

security = HTTPBasic(auto_error=False)


# ------------------------------------------------------------------ dependencies
def get_conn():
    conn = db.connect()
    try:
        yield conn
    finally:
        conn.close()


def require_ui(request: Request, creds: HTTPBasicCredentials = Depends(security)) -> str:
    """Basic auth + same-origin check for POSTs (basic auth is sent cross-site by browsers)."""
    user = "anonymous"
    if config.UI_PASSWORD:
        ok = (
            creds is not None
            and secrets.compare_digest(creds.username.encode(), config.UI_USER.encode())
            and secrets.compare_digest(creds.password.encode(), config.UI_PASSWORD.encode())
        )
        if not ok:
            raise HTTPException(401, "Login required",
                                headers={"WWW-Authenticate": 'Basic realm="Host Manager"'})
        user = creds.username
    if request.method == "POST":
        host = request.headers.get("host", "")
        for header in ("origin", "referer"):
            value = request.headers.get(header)
            if value and urlparse(value).netloc != host:
                raise HTTPException(403, "Cross-site request blocked")
    return user


def client_ip(request: Request) -> str:
    return request.headers.get("x-real-ip") or (request.client.host if request.client else "")


def mac_or_400(mac: str) -> str:
    m = core.norm_mac(mac)
    if not m:
        raise HTTPException(400, "bad mac")
    return m


def kv(**items) -> PlainTextResponse:
    """key=value lines: trivially parseable from bash on the agent side."""
    lines = []
    for k, v in items.items():
        v = str(v)
        if "\n" in v or "\r" in v:
            raise ValueError("newline in agent reply")
        lines.append(f"{k}={v}")
    return PlainTextResponse("\n".join(lines) + "\n")


def ctx(request: Request, **extra) -> dict:
    extra.setdefault("msg", request.query_params.get("msg", ""))
    extra.setdefault("err", request.query_params.get("err", ""))
    return extra


def back(url: str, msg: str = "", err: str = "") -> RedirectResponse:
    sep = "&" if "?" in url else "?"
    if err:
        url += f"{sep}err={quote(err)}"
    elif msg:
        url += f"{sep}msg={quote(msg)}"
    return RedirectResponse(url, status_code=303)


# ------------------------------------------------------------------ PXE / agent API (no auth)
@app.get("/boot", response_class=PlainTextResponse)
def boot(request: Request, mac: str, uuid: str = "", serial: str = "",
         manufacturer: str = "", product: str = "", conn=Depends(get_conn)):
    m = mac_or_400(mac)
    with db.tx(conn):
        host, _ = core.upsert_host(conn, m, client_ip(request), uuid, serial, manufacturer, product)
        decision = core.decide_boot(conn, host)
    if decision["kind"] == "agent":
        script = ipxe.agent_script(host["name"], decision["params"], decision["reason"])
    else:
        script = ipxe.local_script(host["name"])
    return PlainTextResponse(script)


@app.post("/api/agent/checkin", response_class=PlainTextResponse)
def agent_checkin(request: Request, mac: str = Form(...), manufacturer: str = Form(""),
                  product: str = Form(""), serial: str = Form(""), uuid: str = Form(""),
                  cpu_model: str = Form(""), cpu_count: str = Form("0"), mem_bytes: str = Form("0"),
                  disks: str = Form(""), nics: str = Form(""), agent_version: str = Form(""),
                  conn=Depends(get_conn)):
    m = mac_or_400(mac)
    form = dict(manufacturer=manufacturer, product=product, serial=serial, uuid=uuid,
                cpu_model=cpu_model, cpu_count=cpu_count, mem_bytes=mem_bytes,
                disks=disks, nics=nics, agent_version=agent_version)
    with db.tx(conn):
        host = core.agent_checkin(conn, m, client_ip(request), form)
    return kv(host_id=host["id"], name=host["name"], poll=config.AGENT_POLL_SECONDS)


@app.post("/api/agent/next", response_class=PlainTextResponse)
def agent_next(request: Request, mac: str = Form(...), conn=Depends(get_conn)):
    m = mac_or_400(mac)
    with db.tx(conn):
        reply = core.agent_next(conn, m, client_ip(request))
    return kv(**reply)


async def _agent_upload(artifact: str, request: Request, mac: str, image: str):
    """Receive one manifest or partclone artifact (raw body, streamed to disk)."""
    try:
        await run_in_threadpool(
            uploads.check_upload_request, mac, image, artifact, client_ip(request)
        )
    except uploads.ValidationError as e:
        raise HTTPException(400, str(e))
    try:
        nbytes = await uploads.save_artifact(image, artifact, request.stream())
    except uploads.ValidationError as e:
        raise HTTPException(400, str(e))
    except OSError as e:
        raise HTTPException(
            503,
            f"cannot write image store ({config.IMAGES_DIR}): {e}. "
            "Check HM_IMAGES_DIR, ownership, and systemd ReadWritePaths.",
        )
    except Exception as e:
        raise HTTPException(500, f"upload write failed: {type(e).__name__}: {e}")
    return PlainTextResponse(f"ok bytes={nbytes}\n")


@app.post("/api/agent/upload/{artifact}")
async def agent_upload_post(artifact: str, request: Request, mac: str, image: str):
    return await _agent_upload(artifact, request, mac, image)


@app.put("/api/agent/upload/{artifact}")
async def agent_upload_put(artifact: str, request: Request, mac: str, image: str):
    """PUT + curl -T streams large partclone uploads without buffering in RAM."""
    return await _agent_upload(artifact, request, mac, image)


@app.get("/api/agent/download/{image}/{artifact}")
async def agent_download(image: str, artifact: str, mac: str, request: Request):
    """Stream one manifest or artifact file to the agent (GET, no body buffering)."""
    try:
        await run_in_threadpool(
            uploads.check_download_request, mac, image, artifact, client_ip(request)
        )
    except uploads.ValidationError as e:
        raise HTTPException(400, str(e))
    except uploads.NotFound as e:
        raise HTTPException(404, str(e))
    path = uploads.artifact_path(image, artifact)
    return FileResponse(path, media_type="application/octet-stream", filename=artifact)


@app.post("/api/agent/status", response_class=PlainTextResponse)
def agent_status(request: Request, mac: str = Form(...), status: str = Form(...),
                 detail: str = Form(""), action_id: str = Form(""), conn=Depends(get_conn)):
    m = mac_or_400(mac)
    aid = int(action_id) if action_id.strip().isdigit() else None
    try:
        with db.tx(conn):
            core.agent_status(conn, m, status, detail, aid, client_ip(request))
    except core.NotFound:
        raise HTTPException(404, "unknown host")
    except core.ValidationError as e:
        raise HTTPException(400, str(e))
    return PlainTextResponse("ok\n")


# ------------------------------------------------------------------ public bits
@app.get("/healthz", response_class=PlainTextResponse)
def healthz():
    return PlainTextResponse("ok\n")


@app.get("/api/version")
def api_version():
    return {"version": config.VERSION}


# ------------------------------------------------------------------ admin UI
def host_page_data(conn, host_id):
    try:
        host = core.decorate_host(conn, core.get_host(conn, host_id))
    except core.NotFound:
        raise HTTPException(404, "No such host")
    return dict(
        h=host, inv=host["inv"],
        actions=core.list_actions(conn, host_id),
        events=core.list_events(conn, host_id),
    )


@app.get("/", response_class=HTMLResponse)
def index(request: Request, conn=Depends(get_conn), user: str = Depends(require_ui)):
    rows = conn.execute("SELECT * FROM hosts ORDER BY last_seen DESC").fetchall()
    hosts = [core.decorate_host(conn, r) for r in rows]
    return templates.TemplateResponse(request, "hosts.html", ctx(request, hosts=hosts))


@app.get("/hosts/{host_id}", response_class=HTMLResponse)
def host_detail(request: Request, host_id: int, conn=Depends(get_conn), user: str = Depends(require_ui)):
    return templates.TemplateResponse(request, "host.html", ctx(request, **host_page_data(conn, host_id)))


@app.get("/hosts/{host_id}/panel", response_class=HTMLResponse)
def host_panel(request: Request, host_id: int, conn=Depends(get_conn), user: str = Depends(require_ui)):
    return templates.TemplateResponse(request, "_panel.html", ctx(request, **host_page_data(conn, host_id)))


@app.post("/hosts/{host_id}/settings")
def host_settings(host_id: int, name: str = Form(...), default_boot: str = Form("local"),
                  notes: str = Form(""), conn=Depends(get_conn), user: str = Depends(require_ui)):
    try:
        with db.tx(conn):
            core.update_host_settings(conn, host_id, name, default_boot, notes)
    except core.ValidationError as e:
        return back(f"/hosts/{host_id}", err=str(e))
    except core.NotFound:
        raise HTTPException(404, "No such host")
    return back(f"/hosts/{host_id}", msg="Settings saved")


@app.post("/hosts/{host_id}/actions")
def host_queue_action(host_id: int, action: str = Form(...), disk: str = Form(""),
                      image: str = Form(""), after: str = Form("wait"),
                      conn=Depends(get_conn), user: str = Depends(require_ui)):
    try:
        with db.tx(conn):
            core.queue_action(conn, host_id, action, disk, image, after, user)
    except core.ValidationError as e:
        return back(f"/hosts/{host_id}", err=str(e))
    except core.NotFound:
        raise HTTPException(404, "No such host")
    return back(f"/hosts/{host_id}", msg=f"Queued {action}")


@app.post("/actions/{action_id}/cancel")
def action_cancel(action_id: int, next: str = Form("/"),
                 conn=Depends(get_conn), user: str = Depends(require_ui)):
    dest = next if next.startswith("/") else "/"
    try:
        with db.tx(conn):
            host_id = core.cancel_action(conn, action_id, user)
    except core.NotFound:
        raise HTTPException(404, "No such action")
    if dest.startswith("/tasks"):
        return back(dest, msg="Action updated")
    return back(f"/hosts/{host_id}", msg="Action updated")


@app.get("/tasks", response_class=HTMLResponse)
def tasks_list(request: Request, filter: str = "all", conn=Depends(get_conn),
               user: str = Depends(require_ui)):
    if filter not in ("all", "active", "done"):
        filter = "all"
    actions = core.list_all_actions(conn, filter=filter)
    return templates.TemplateResponse(
        request,
        "tasks.html",
        ctx(request, actions=actions, task_filter=filter),
    )


@app.post("/actions/{action_id}/delete")
def action_delete(action_id: int, conn=Depends(get_conn), user: str = Depends(require_ui)):
    try:
        with db.tx(conn):
            core.delete_action(conn, action_id, user)
    except core.NotFound:
        raise HTTPException(404, "No such action")
    return back("/tasks", msg=f"Deleted task #{action_id}")


@app.post("/hosts/{host_id}/delete")
def host_delete(host_id: int, conn=Depends(get_conn), user: str = Depends(require_ui)):
    try:
        with db.tx(conn):
            host = core.delete_host(conn, host_id)
    except core.NotFound:
        raise HTTPException(404, "No such host")
    return back("/", msg=f"Deleted {host['name']}")


@app.get("/groups", response_class=HTMLResponse)
def groups_list(request: Request, conn=Depends(get_conn), user: str = Depends(require_ui)):
    return templates.TemplateResponse(
        request, "groups.html", ctx(request, groups=multicast.list_groups(conn))
    )


@app.post("/groups")
def groups_create(name: str = Form(...), notes: str = Form(""),
                  conn=Depends(get_conn), user: str = Depends(require_ui)):
    try:
        with db.tx(conn):
            gid = multicast.create_group(conn, name, notes, user)
    except core.ValidationError as e:
        return back("/groups", err=str(e))
    return back(f"/groups/{gid}", msg="Group created")


@app.get("/groups/{group_id}", response_class=HTMLResponse)
def group_detail(request: Request, group_id: int, conn=Depends(get_conn),
                 user: str = Depends(require_ui)):
    try:
        g = multicast.get_group(conn, group_id)
    except core.NotFound:
        raise HTTPException(404, "No such group")
    hosts = conn.execute("SELECT id, name, mac FROM hosts ORDER BY name").fetchall()
    return templates.TemplateResponse(
        request,
        "group.html",
        ctx(request, g=g, all_hosts=hosts, AFTER_CHOICES=core.AFTER_CHOICES),
    )


@app.post("/groups/{group_id}/members")
def group_add_member(group_id: int, host_id: int = Form(...), role: str = Form("receiver"),
                     conn=Depends(get_conn), user: str = Depends(require_ui)):
    try:
        with db.tx(conn):
            multicast.set_member(conn, group_id, host_id, role)
    except (core.ValidationError, core.NotFound) as e:
        return back(f"/groups/{group_id}", err=str(e))
    return back(f"/groups/{group_id}", msg="Member updated")


@app.post("/groups/{group_id}/members/{host_id}/remove")
def group_remove_member(group_id: int, host_id: int, conn=Depends(get_conn),
                        user: str = Depends(require_ui)):
    with db.tx(conn):
        multicast.remove_member(conn, group_id, host_id)
    return back(f"/groups/{group_id}", msg="Member removed")


@app.post("/groups/{group_id}/actions")
def group_queue_action(
    group_id: int,
    action: str = Form(...),
    disk: str = Form(""),
    image: str = Form(""),
    after: str = Form("wait"),
    conn=Depends(get_conn),
    user: str = Depends(require_ui),
):
    try:
        with db.tx(conn):
            aids = multicast.queue_action_on_group(
                conn, group_id, action, disk=disk, image=image, after=after, user=user
            )
    except (core.ValidationError, core.NotFound) as e:
        return back(f"/groups/{group_id}", err=str(e))
    return back(
        f"/groups/{group_id}",
        msg=f"Queued {action} on {len(aids)} host(s) (after: {after})",
    )


@app.post("/groups/{group_id}/deploy")
def group_deploy(group_id: int, image: str = Form(...), disk: str = Form(...),
                 after: str = Form("reboot"), min_wait: int = Form(20), max_wait: int = Form(80),
                 sender_delay: int = Form(120),
                 mcast_broadcast: str = Form(""),
                 conn=Depends(get_conn), user: str = Depends(require_ui)):
    try:
        with db.tx(conn):
            sid = multicast.start_multicast_deploy(
                conn,
                group_id,
                image,
                disk,
                after=after,
                min_wait=min_wait,
                max_wait=max_wait,
                sender_delay=sender_delay,
                mcast_broadcast=bool(mcast_broadcast),
                user=user,
            )
    except (core.ValidationError, core.NotFound) as e:
        return back(f"/groups/{group_id}", err=str(e))
    return back(f"/groups/{group_id}", msg=f"Multicast deploy session #{sid} queued on all members")


@app.post("/groups/{group_id}/delete")
def group_delete(group_id: int, conn=Depends(get_conn), user: str = Depends(require_ui)):
    with db.tx(conn):
        multicast.delete_group(conn, group_id)
    return back("/groups", msg="Group deleted")


@app.get("/api/hosts")
def api_hosts(conn=Depends(get_conn), user: str = Depends(require_ui)):
    rows = conn.execute("SELECT * FROM hosts ORDER BY id").fetchall()
    out = []
    for r in rows:
        h = core.decorate_host(conn, r)
        h.pop("inventory", None)
        out.append(h)
    return JSONResponse(out)
