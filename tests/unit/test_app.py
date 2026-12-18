import base64
import re

import pytest
from fastapi.testclient import TestClient

from app import db
from app.main import app
from app.security import hash_password, sign, unsign, verify_password

PASSWORDS = {"customer": "customer123", "customer2": "customer123",
             "agent": "agent123", "admin": "admin123"}
PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJ"
    "AAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "test.db"))
    with TestClient(app, follow_redirects=False) as test_client:
        yield test_client


def login(client, username):
    client.cookies.clear()
    response = client.post("/login", data={"username": username, "password": PASSWORDS[username]})
    assert response.status_code == 303
    return client


def user_id_for(username):
    with db.connect() as conn:
        return conn.execute(
            "SELECT id FROM users WHERE username = ?", (username,)
        ).fetchone()["id"]


def raise_ticket(client, title="Printer is offline", priority="Medium", files=None):
    response = client.post(
        "/tickets/new",
        data={
            "title": title, "description": "It shows an error.", "priority": priority,
            "category": "Hardware",
        },
        files=files,
    )
    assert response.status_code == 303
    return int(response.headers["location"].rsplit("/", 1)[1])


# ---- security helpers

def test_password_hash_roundtrip():
    stored = hash_password("s3cret")
    assert verify_password("s3cret", stored)
    assert not verify_password("wrong", stored)


def test_tampered_session_is_rejected():
    token = sign("admin")
    assert unsign(token) == "admin"
    forged = sign("agent").split(".")[0] + "." + token.split(".")[1]
    assert unsign(forged) is None
    assert unsign("garbage") is None


# ---- health and auth

def test_health_reports_build_info(client, monkeypatch):
    body = client.get("/health").json()
    assert body["status"] == "ok"
    assert "build" in body and "commit" in body


def test_unauthenticated_user_is_sent_to_login(client):
    response = client.get("/tickets")
    assert response.status_code == 303
    assert response.headers["location"] == "/login"


def test_login_success_sets_session_cookie(client):
    response = client.post("/login", data={"username": "agent", "password": "agent123"})
    assert response.status_code == 303
    assert "session" in response.cookies


def test_login_with_wrong_password_is_rejected(client):
    response = client.post("/login", data={"username": "agent", "password": "nope"})
    assert response.status_code == 401
    assert "Wrong username or password" in response.text


def test_build_banner_is_rendered(client):
    assert 'id="build-banner"' in client.get("/login").text


# ---- tickets, assignment, resolution, screenshots

def test_customer_raises_ticket_and_sees_it(client):
    login(client, "customer")
    ticket_id = raise_ticket(client, "VPN will not connect")
    assert "VPN will not connect" in client.get("/tickets").text
    assert client.get(f"/tickets/{ticket_id}").status_code == 200


def test_invalid_priority_is_rejected(client):
    login(client, "customer")
    response = client.post("/tickets/new", data={
        "title": "x", "description": "y", "priority": "Whenever", "category": "Other"})
    assert response.status_code == 400


def test_customer_cannot_open_someone_elses_ticket(client):
    login(client, "customer2")
    ticket_id = raise_ticket(client, "Private ticket")
    login(client, "customer")
    assert client.get(f"/tickets/{ticket_id}").status_code == 403
    assert "Private ticket" not in client.get("/tickets").text


def test_admin_assigns_and_agent_resolves_ticket(client):
    login(client, "customer")
    ticket_id = raise_ticket(client)
    agent_id = user_id_for("agent")

    login(client, "customer")
    assert client.post(
        f"/tickets/{ticket_id}/assign", data={"assigned_to": str(agent_id)}
    ).status_code == 403

    login(client, "agent")
    assert client.post(
        f"/tickets/{ticket_id}/assign", data={"assigned_to": str(agent_id)}
    ).status_code == 403

    login(client, "admin")
    assert client.post(
        f"/tickets/{ticket_id}/assign", data={"assigned_to": str(agent_id)}
    ).status_code == 303
    page = client.get(f"/tickets/{ticket_id}").text
    assert "In Progress" in page and "Alex Agent" in page

    login(client, "agent")
    assert client.post(
        f"/tickets/{ticket_id}/status", data={"status": "Resolved"}
    ).status_code == 303
    assert 'id="ticket-status">Resolved' in client.get(f"/tickets/{ticket_id}").text


def test_admin_can_resolve_ticket(client):
    login(client, "customer")
    ticket_id = raise_ticket(client, "Admin resolve check")
    login(client, "admin")
    assert client.post(
        f"/tickets/{ticket_id}/status", data={"status": "Resolved"}
    ).status_code == 303
    assert 'id="ticket-status">Resolved' in client.get(f"/tickets/{ticket_id}").text


def test_customer_cannot_change_status(client):
    login(client, "customer")
    ticket_id = raise_ticket(client)
    response = client.post(f"/tickets/{ticket_id}/status", data={"status": "Closed"})
    assert response.status_code == 403


def test_customer_uploads_screenshot_and_other_customer_blocked(client):
    login(client, "customer")
    ticket_id = raise_ticket(
        client,
        "Blue screen error",
        files=[("screenshots", ("error.png", PNG_BYTES, "image/png"))],
    )
    page = client.get(f"/tickets/{ticket_id}").text
    assert "error.png" in page
    match = re.search(r"/tickets/\d+/attachments/\d+", page)
    assert match is not None
    shot_url = match.group(0)

    shot = client.get(shot_url)
    assert shot.status_code == 200
    assert shot.headers["content-type"] == "image/png"

    login(client, "agent")
    assert client.get(shot_url).status_code == 200

    login(client, "admin")
    assert client.get(shot_url).status_code == 200

    login(client, "customer2")
    assert client.get(shot_url).status_code == 403


def test_invalid_screenshot_file_is_rejected(client):
    login(client, "customer")
    response = client.post(
        "/tickets/new",
        data={
            "title": "Bad upload", "description": "Testing validation",
            "priority": "Low", "category": "Other",
        },
        files=[("screenshots", ("fake.png", b"not-a-real-png", "image/png"))],
    )
    assert response.status_code == 400
    assert "not a supported image" in response.text


def test_comments_are_added_to_the_activity_feed(client):
    login(client, "customer")
    ticket_id = raise_ticket(client)
    client.post(f"/tickets/{ticket_id}/comment", data={"body": "Still broken after reboot"})
    assert "Still broken after reboot" in client.get(f"/tickets/{ticket_id}").text


# ---- role views & internal notes

def test_roles_receive_different_ticket_views(client):
    login(client, "customer")
    customer_page = client.get("/tickets").text
    assert "hd-customer-hero" in customer_page
    assert "hd-agent-kpis" not in customer_page

    login(client, "agent")
    agent_page = client.get("/tickets").text
    assert "hd-agent-kpis" in agent_page
    assert "hd-customer-hero" not in agent_page


def test_agent_urgent_queue_filter(client):
    login(client, "customer")
    raise_ticket(client, "Low priority task", priority="Low")
    raise_ticket(client, "Server down now", priority="Urgent")

    login(client, "agent")
    filtered = client.get("/tickets?urgent=1").text
    assert "Server down now" in filtered
    assert "Low priority task" not in filtered


def test_internal_notes_are_hidden_from_customers(client):
    login(client, "customer")
    ticket_id = raise_ticket(client, "Internal note check")

    login(client, "agent")
    resp = client.post(
        f"/tickets/{ticket_id}/comment",
        data={"body": "Escalated to network team", "kind": "internal"},
    )
    assert resp.status_code == 303
    assert "Escalated to network team" in client.get(f"/tickets/{ticket_id}").text

    login(client, "customer")
    assert "Escalated to network team" not in client.get(f"/tickets/{ticket_id}").text


def test_customer_cannot_post_internal_note(client):
    login(client, "customer")
    ticket_id = raise_ticket(client)
    resp = client.post(
        f"/tickets/{ticket_id}/comment",
        data={"body": "Trying internal", "kind": "internal"},
    )
    assert resp.status_code == 403


# ---- admin

def test_customer_cannot_open_admin_dashboard(client):
    login(client, "customer")
    response = client.get("/admin")
    assert response.status_code == 403
    assert "Access denied" in response.text


def test_admin_dashboard_counts_tickets(client):
    login(client, "customer")
    first = raise_ticket(client, "One")
    raise_ticket(client, "Two", priority="Urgent")
    login(client, "agent")
    client.post(f"/tickets/{first}/status", data={"status": "Resolved"})
    login(client, "admin")
    page = client.get("/admin").text
    assert 'id="stat-total">2<' in page
    assert 'id="stat-resolved">1<' in page
    assert 'id="stat-open">1<' in page


def test_admin_can_add_user_and_duplicates_are_refused(client):
    login(client, "admin")
    data = {"full_name": "New Agent", "username": "newagent", "password": "secret1",
            "role": "agent"}
    assert client.post("/admin/users", data=data).status_code == 303
    assert client.post("/admin/users", data=data).status_code == 400
    assert "newagent" in client.get("/admin").text
