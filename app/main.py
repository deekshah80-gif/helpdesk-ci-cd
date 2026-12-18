"""HelpDesk: a small support-ticket system used as the demo app for the CI/CD pipeline."""
import json
import os
import sqlite3
import urllib.request
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

from fastapi import BackgroundTasks, FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import db
from .db import CATEGORIES, PRIORITIES, STATUSES
from .security import hash_password, sign, unsign, verify_password

BASE_DIR = Path(__file__).parent
MAX_SCREENSHOT_BYTES = 5 * 1024 * 1024
MAX_SCREENSHOT_COUNT = 5
IMAGE_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
}

# Shown in the sidebar so every deployment is visible on screen.
BUILD = {
    "number": os.environ.get("BUILD_NUMBER", "dev"),
    "commit": os.environ.get("GIT_COMMIT", "local")[:7],
    "deployed": os.environ.get("DEPLOY_TIME")
    or datetime.now(timezone.utc).strftime("%d %b %Y, %H:%M UTC"),
}


@asynccontextmanager
async def lifespan(_app):
    db.init_db()
    yield


app = FastAPI(title="HelpDesk", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")
templates = Jinja2Templates(directory=BASE_DIR / "templates")


def _fmt(value):
    if not value:
        return ""
    return datetime.fromisoformat(value).strftime("%d %b, %H:%M")


templates.env.filters["fmt"] = _fmt


class NotAuthenticated(Exception):
    pass


def current_user(request):
    token = request.cookies.get("session")
    username = unsign(token) if token else None
    if not username:
        return None
    with db.connect() as conn:
        return conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()


def require_user(request):
    user = current_user(request)
    if user is None:
        raise NotAuthenticated()
    return user


def require_staff(request):
    user = require_user(request)
    if user["role"] not in ("agent", "admin"):
        raise HTTPException(403, "Only agents and admins can do that.")
    return user


def require_admin(request, detail="The dashboard is only available to admins."):
    user = require_user(request)
    if user["role"] != "admin":
        raise HTTPException(403, detail)
    return user


def render(request, name, user=None, status_code=200, **context):
    context.update(user=user, build=BUILD)
    return templates.TemplateResponse(request, name, context, status_code=status_code)


@app.exception_handler(NotAuthenticated)
async def not_authenticated(_request, _exc):
    return RedirectResponse("/login", status_code=303)


@app.exception_handler(StarletteHTTPException)
async def http_error(request, exc):
    titles = {403: "Access denied", 404: "Page not found"}
    title = titles.get(exc.status_code, "Something went wrong")
    return render(request, "error.html", user=current_user(request), status_code=exc.status_code,
                  title=title, detail=exc.detail)


# ---------------------------------------------------------------- health / auth

@app.get("/health")
def health():
    return {"status": "ok", "build": BUILD["number"], "commit": BUILD["commit"]}


@app.get("/")
def index(request: Request):
    return RedirectResponse("/tickets" if current_user(request) else "/login", status_code=303)


@app.get("/login")
def login_page(request: Request):
    if current_user(request):
        return RedirectResponse("/tickets", status_code=303)
    return render(request, "login.html")


@app.post("/login")
def login(request: Request, username: str = Form(""), password: str = Form("")):
    with db.connect() as conn:
        user = conn.execute("SELECT * FROM users WHERE username = ?",
                            (username.strip(),)).fetchone()
    if user is None or not verify_password(password, user["password_hash"]):
        return render(request, "login.html", status_code=401,
                      error="Wrong username or password. Check both and try again.")
    response = RedirectResponse("/tickets", status_code=303)
    response.set_cookie("session", sign(user["username"]), httponly=True, samesite="lax")
    return response


@app.post("/logout")
def logout():
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie("session")
    return response


# ---------------------------------------------------------------- tickets

PRIORITY_ORDER = (
    "CASE t.priority WHEN 'Urgent' THEN 0 WHEN 'High' THEN 1 WHEN 'Medium' THEN 2 ELSE 3 END"
)
ROLES = ["customer", "agent", "admin"]
TICKET_SELECT = (
    "SELECT t.*, u.full_name AS requester, a.full_name AS agent_name, "
    "(SELECT COUNT(*) FROM attachments att WHERE att.ticket_id = t.id) AS shots "
    "FROM tickets t JOIN users u ON u.id = t.created_by "
    "LEFT JOIN users a ON a.id = t.assigned_to"
)


def can_view(user, ticket):
    return user["role"] in ("agent", "admin") or ticket["created_by"] == user["id"]


def get_ticket(conn, ticket_id):
    ticket = conn.execute(TICKET_SELECT + " WHERE t.id = ?", (ticket_id,)).fetchone()
    if ticket is None:
        raise HTTPException(404, "That ticket does not exist.")
    return ticket


def _staff_users(conn):
    return conn.execute(
        "SELECT id, full_name, username, role FROM users "
        "WHERE role IN ('agent', 'admin') ORDER BY role, full_name"
    ).fetchall()


def add_comment(conn, ticket_id, user_id, body, kind="comment"):
    conn.execute(
        "INSERT INTO comments (ticket_id, user_id, kind, body, created_at) VALUES (?,?,?,?,?)",
        (ticket_id, user_id, kind, body, db.now()),
    )


def _detect_image_type(data, filename):
    ext = Path(filename).suffix.lower()
    if ext not in IMAGE_TYPES:
        return None, None
    if ext == ".png" and data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png", "image/png"
    if ext in (".jpg", ".jpeg") and data.startswith(b"\xff\xd8\xff"):
        return ext, "image/jpeg"
    if ext == ".gif" and (data.startswith(b"GIF87a") or data.startswith(b"GIF89a")):
        return ".gif", "image/gif"
    if ext == ".webp" and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp", "image/webp"
    return None, None


async def _read_screenshots(form):
    files = [
        item for item in form.getlist("screenshots")
        if isinstance(item, UploadFile) and item.filename
    ]
    if len(files) > MAX_SCREENSHOT_COUNT:
        return None, f"You can attach up to {MAX_SCREENSHOT_COUNT} screenshots per ticket."
    prepared = []
    for item in files:
        safe_name = Path(item.filename).name[:120]
        data = await item.read(MAX_SCREENSHOT_BYTES + 1)
        if not data:
            continue
        if len(data) > MAX_SCREENSHOT_BYTES:
            return None, f"{safe_name} is larger than 5 MB. Upload a smaller screenshot."
        ext, content_type = _detect_image_type(data, safe_name)
        if not ext:
            return None, (
                f"{safe_name} is not a supported image. Use PNG, JPG, GIF, or WebP."
            )
        prepared.append({
            "original_name": safe_name,
            "stored_name": f"{uuid.uuid4().hex}{ext}",
            "content_type": content_type,
            "size_bytes": len(data),
            "data": data,
        })
    return prepared, None


def notify_slack(ticket_id, title, priority, requester):
    """Post to a Slack incoming webhook when an urgent ticket arrives (optional)."""
    url = os.environ.get("SLACK_WEBHOOK_URL")
    if not url:
        return
    text = f":rotating_light: {priority} ticket #{ticket_id} from {requester}: {title}"
    payload = {"text": text}
    request = urllib.request.Request(url, json.dumps(payload).encode(),
                                     {"Content-Type": "application/json"})
    try:
        urllib.request.urlopen(request, timeout=5)
    except Exception:
        pass  # a Slack outage must never break ticket creation


@app.get("/tickets")
def ticket_list(
    request: Request,
    status: str = "",
    mine: str = "",
    unassigned: str = "",
    urgent: str = "",
):
    user = require_user(request)
    is_staff = user["role"] in ("agent", "admin")
    scope, scope_args = "", []
    if not is_staff:
        scope, scope_args = " WHERE t.created_by = ?", [user["id"]]
    where, args = [], list(scope_args)
    if status in STATUSES:
        where.append("t.status = ?")
        args.append(status)
    if is_staff and mine:
        where.append("t.assigned_to = ?")
        args.append(user["id"])
    elif is_staff and unassigned:
        where.append("t.assigned_to IS NULL")
    elif is_staff and urgent:
        where.append(
            "t.priority IN ('High', 'Urgent') AND t.status IN ('Open', 'In Progress')"
        )
    sql = TICKET_SELECT + (scope or " WHERE 1=1")
    for clause in where:
        sql += " AND " + clause
    sql += f" ORDER BY {PRIORITY_ORDER}, t.id DESC"
    with db.connect() as conn:
        tickets = conn.execute(sql, args).fetchall()
        counts = dict(conn.execute(
            "SELECT t.status, COUNT(*) FROM tickets t" + scope + " GROUP BY t.status",
            scope_args).fetchall())
        staff_counts = {}
        staff_users = []
        if is_staff:
            staff_counts["unassigned"] = conn.execute(
                "SELECT COUNT(*) FROM tickets WHERE assigned_to IS NULL"
            ).fetchone()[0]
            staff_counts["mine"] = conn.execute(
                "SELECT COUNT(*) FROM tickets WHERE assigned_to = ?",
                (user["id"],),
            ).fetchone()[0]
            staff_counts["urgent"] = conn.execute(
                "SELECT COUNT(*) FROM tickets "
                "WHERE priority IN ('High', 'Urgent') AND status IN ('Open', 'In Progress')"
            ).fetchone()[0]
        if user["role"] == "admin":
            staff_users = _staff_users(conn)
    template_name = "tickets_agent.html" if is_staff else "tickets_customer.html"
    return render(
        request, template_name, user=user, active="tickets", tickets=tickets,
        counts=counts, statuses=STATUSES, current_status=status,
        mine=bool(mine), unassigned=bool(unassigned), urgent=bool(urgent),
        staff_counts=staff_counts, staff_users=staff_users,
    )


@app.get("/tickets/new")
def new_ticket_page(request: Request):
    user = require_user(request)
    return render(request, "ticket_new.html", user=user, active="new",
                  priorities=PRIORITIES, categories=CATEGORIES, form={})


@app.post("/tickets/new")
async def create_ticket(request: Request, background: BackgroundTasks):
    user = require_user(request)
    form = await request.form()
    title = str(form.get("title", "")).strip()
    description = str(form.get("description", "")).strip()
    priority = str(form.get("priority", "Medium"))
    category = str(form.get("category", "Other"))
    error = None
    attachments = []
    if not title or len(title) > 120:
        error = "Give the ticket a title of up to 120 characters."
    elif not description:
        error = "Describe the problem so an agent can help."
    elif priority not in PRIORITIES or category not in CATEGORIES:
        error = "Choose a priority and a category from the lists."
    else:
        attachments, error = await _read_screenshots(form)
    if error:
        saved_form = {"title": title, "description": description, "priority": priority,
                      "category": category}
        return render(request, "ticket_new.html", user=user, active="new", status_code=400,
                      priorities=PRIORITIES, categories=CATEGORIES, form=saved_form, error=error)
    stamp = db.now()
    upload_root = db.upload_dir()
    written_paths = []
    try:
        if attachments:
            upload_root.mkdir(parents=True, exist_ok=True)
        with db.connect() as conn:
            cursor = conn.execute(
                "INSERT INTO tickets (title, description, priority, category, created_by, "
                "created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
                (title, description, priority, category, user["id"], stamp, stamp),
            )
            ticket_id = cursor.lastrowid
            for item in attachments:
                dest = upload_root / item["stored_name"]
                dest.write_bytes(item["data"])
                written_paths.append(dest)
                conn.execute(
                    "INSERT INTO attachments (ticket_id, uploaded_by, original_name, "
                    "stored_name, content_type, size_bytes, created_at) VALUES (?,?,?,?,?,?,?)",
                    (
                        ticket_id, user["id"], item["original_name"],
                        item["stored_name"], item["content_type"], item["size_bytes"], stamp,
                    ),
                )
    except Exception:
        for path in written_paths:
            path.unlink(missing_ok=True)
        raise
    if priority in ("High", "Urgent"):
        background.add_task(notify_slack, ticket_id, title, priority, user["full_name"])
    return RedirectResponse(f"/tickets/{ticket_id}", status_code=303)


@app.get("/tickets/{ticket_id}")
def ticket_detail(request: Request, ticket_id: int):
    user = require_user(request)
    is_staff = user["role"] in ("agent", "admin")
    with db.connect() as conn:
        ticket = get_ticket(conn, ticket_id)
        if not can_view(user, ticket):
            raise HTTPException(403, "You can only open tickets that you raised.")
        comment_sql = (
            "SELECT c.*, u.full_name, u.role FROM comments c "
            "JOIN users u ON u.id = c.user_id WHERE c.ticket_id = ?"
        )
        if not is_staff:
            comment_sql += " AND c.kind != 'internal'"
        comment_sql += " ORDER BY c.id"
        comments = conn.execute(comment_sql, (ticket_id,)).fetchall()
        attachments = conn.execute(
            "SELECT id, original_name, content_type, size_bytes, created_at "
            "FROM attachments WHERE ticket_id = ? ORDER BY id", (ticket_id,)
        ).fetchall()
        staff_users = _staff_users(conn) if user["role"] == "admin" else []
    template_name = "ticket_detail_agent.html" if is_staff else "ticket_detail_customer.html"
    return render(
        request, template_name, user=user, active="tickets", ticket=ticket,
        comments=comments, attachments=attachments, staff_users=staff_users,
        statuses=STATUSES, step=STATUSES.index(ticket["status"]),
    )


@app.get("/tickets/{ticket_id}/attachments/{attachment_id}")
def ticket_attachment(request: Request, ticket_id: int, attachment_id: int):
    user = require_user(request)
    with db.connect() as conn:
        ticket = get_ticket(conn, ticket_id)
        if not can_view(user, ticket):
            raise HTTPException(403, "You can only view screenshots for your own tickets.")
        row = conn.execute(
            "SELECT * FROM attachments WHERE id = ? AND ticket_id = ?",
            (attachment_id, ticket_id),
        ).fetchone()
    if row is None:
        raise HTTPException(404, "That screenshot does not exist.")
    upload_root = db.upload_dir().resolve()
    file_path = (upload_root / row["stored_name"]).resolve()
    if file_path.parent != upload_root or not file_path.is_file():
        raise HTTPException(404, "That screenshot file is missing.")
    return FileResponse(
        file_path,
        media_type=row["content_type"],
        headers={"X-Content-Type-Options": "nosniff"},
    )


@app.post("/tickets/{ticket_id}/status")
def change_status(request: Request, ticket_id: int, status: str = Form("")):
    user = require_staff(request)
    if status not in STATUSES:
        raise HTTPException(400, "Unknown status.")
    stamp = db.now()
    with db.connect() as conn:
        ticket = get_ticket(conn, ticket_id)
        if status == "Resolved":
            resolved_at = stamp
        elif status in ("Open", "In Progress"):
            resolved_at = None
        else:
            resolved_at = ticket["resolved_at"]
        conn.execute(
            "UPDATE tickets SET status = ?, updated_at = ?, resolved_at = ? WHERE id = ?",
            (status, stamp, resolved_at, ticket_id),
        )
        add_comment(
            conn, ticket_id, user["id"],
            f"{user['full_name']} changed status to {status}.", "event",
        )
    return RedirectResponse(f"/tickets/{ticket_id}", status_code=303)


@app.post("/tickets/{ticket_id}/assign")
def assign_ticket(request: Request, ticket_id: int, assigned_to: str = Form("")):
    user = require_admin(request, "Only admins can assign tickets.")
    try:
        assignee_id = int(assigned_to)
    except (TypeError, ValueError):
        raise HTTPException(400, "Choose an agent or admin to assign this ticket.")
    with db.connect() as conn:
        ticket = get_ticket(conn, ticket_id)
        assignee = conn.execute(
            "SELECT id, full_name, role FROM users WHERE id = ? AND role IN ('agent', 'admin')",
            (assignee_id,),
        ).fetchone()
        if assignee is None:
            raise HTTPException(400, "Tickets can only be assigned to an agent or admin.")
        status = "In Progress" if ticket["status"] == "Open" else ticket["status"]
        conn.execute(
            "UPDATE tickets SET assigned_to = ?, status = ?, updated_at = ? WHERE id = ?",
            (assignee["id"], status, db.now(), ticket_id),
        )
        add_comment(
            conn, ticket_id, user["id"],
            f"{user['full_name']} assigned this ticket to {assignee['full_name']}.", "event",
        )
    return RedirectResponse(f"/tickets/{ticket_id}", status_code=303)


@app.post("/tickets/{ticket_id}/comment")
def comment(request: Request, ticket_id: int, body: str = Form(""), kind: str = Form("comment")):
    user = require_user(request)
    is_staff = user["role"] in ("agent", "admin")
    body = body.strip()
    if kind not in ("comment", "internal"):
        raise HTTPException(400, "Invalid comment type.")
    if kind == "internal" and not is_staff:
        raise HTTPException(403, "Only agents and admins can post internal notes.")
    with db.connect() as conn:
        ticket = get_ticket(conn, ticket_id)
        if not can_view(user, ticket):
            raise HTTPException(403, "You can only comment on tickets that you raised.")
        if body:
            add_comment(conn, ticket_id, user["id"], body, kind=kind)
            conn.execute("UPDATE tickets SET updated_at = ? WHERE id = ?", (db.now(), ticket_id))
    return RedirectResponse(f"/tickets/{ticket_id}", status_code=303)


# ---------------------------------------------------------------- admin

def _bars(rows, order):
    counts = dict(rows)
    top = max(counts.values(), default=0) or 1
    return [{"label": name, "count": counts.get(name, 0),
             "pct": round(counts.get(name, 0) * 100 / top)} for name in order]


def _admin_context():
    with db.connect() as conn:
        by_status = conn.execute("SELECT status, COUNT(*) FROM tickets GROUP BY status").fetchall()
        by_category = conn.execute(
            "SELECT category, COUNT(*) FROM tickets GROUP BY category").fetchall()
        by_priority = conn.execute(
            "SELECT priority, COUNT(*) FROM tickets GROUP BY priority").fetchall()
        resolved = conn.execute(
            "SELECT created_at, resolved_at FROM tickets WHERE resolved_at IS NOT NULL").fetchall()
        users = conn.execute("SELECT username, full_name, role FROM users ORDER BY id").fetchall()
    status_counts = dict(by_status)
    hours = [(datetime.fromisoformat(r["resolved_at"]) - datetime.fromisoformat(r["created_at"]))
             .total_seconds() / 3600 for r in resolved]
    return {
        "total": sum(status_counts.values()),
        "status_counts": {s: status_counts.get(s, 0) for s in STATUSES},
        "avg_hours": round(sum(hours) / len(hours), 1) if hours else None,
        "category_bars": _bars(by_category, CATEGORIES),
        "priority_bars": _bars(by_priority, PRIORITIES),
        "users": users,
    }


@app.get("/admin")
def admin_dashboard(request: Request):
    user = require_admin(request)
    return render(request, "admin.html", user=user, active="admin", roles=ROLES,
                  **_admin_context())


@app.post("/admin/users")
def create_user(request: Request, username: str = Form(""), full_name: str = Form(""),
                password: str = Form(""), role: str = Form("customer")):
    user = require_admin(request)
    username, full_name = username.strip(), full_name.strip()
    error = None
    if not username or not full_name or len(password) < 6:
        error = "Fill in every field. The password needs at least 6 characters."
    elif role not in ROLES:
        error = "Choose a role from the list."
    if not error:
        try:
            with db.connect() as conn:
                conn.execute(
                    "INSERT INTO users (username, full_name, password_hash, role) "
                    "VALUES (?,?,?,?)",
                    (username, full_name, hash_password(password), role))
        except sqlite3.IntegrityError:
            error = f"The username {username} is already taken."
    if error:
        return render(request, "admin.html", user=user, active="admin", status_code=400,
                      roles=ROLES, error=error, **_admin_context())
    return RedirectResponse("/admin", status_code=303)
