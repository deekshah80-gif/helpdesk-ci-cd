"""Slack slash commands (/deploy, /rollback, /status) -> Jenkins and the live app.

Slack -> (ngrok) -> this service -> Jenkins REST API. Requests are verified with Slack's
signing secret, so only your Slack workspace can trigger a deploy.
"""
import base64
import hashlib
import hmac
import json
import os
import time
import urllib.request
from urllib.parse import parse_qs

from fastapi import FastAPI, HTTPException, Request

app = FastAPI(title="HelpDesk Slack bridge")

JENKINS_URL = os.environ.get("JENKINS_URL", "http://jenkins:8080").rstrip("/")
JENKINS_USER = os.environ.get("JENKINS_USER", "admin")
JENKINS_TOKEN = os.environ.get("JENKINS_TOKEN", "")
DEPLOY_JOB = os.environ.get("DEPLOY_JOB_PATH", "job/helpdesk/job/main")
ROLLBACK_JOB = os.environ.get("ROLLBACK_JOB_PATH", "job/helpdesk-rollback")
APP_URL = os.environ.get("APP_URL", "http://helpdesk-nginx").rstrip("/")


def verify_slack(secret, timestamp, body, signature):
    """Check Slack's v0 request signature and reject anything older than 5 minutes."""
    try:
        if abs(time.time() - int(timestamp)) > 300:
            return False
    except (TypeError, ValueError):
        return False
    base = f"v0:{timestamp}:{body.decode()}"
    expected = "v0=" + hmac.new(secret.encode(), base.encode(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature or "")


def trigger_jenkins(job_path):
    credentials = base64.b64encode(f"{JENKINS_USER}:{JENKINS_TOKEN}".encode()).decode()
    request = urllib.request.Request(f"{JENKINS_URL}/{job_path}/build", method="POST",
                                     headers={"Authorization": f"Basic {credentials}"})
    urllib.request.urlopen(request, timeout=5)


def live_version():
    with urllib.request.urlopen(f"{APP_URL}/health", timeout=3) as response:
        data = json.load(response)
    return f"Live now: build {data['build']} (commit {data['commit']})."


def reply(text):
    return {"response_type": "in_channel", "text": text}


@app.post("/slack/command")
async def slash_command(request: Request):
    secret = os.environ.get("SLACK_SIGNING_SECRET", "")
    body = await request.body()
    if not secret or not verify_slack(secret, request.headers.get("X-Slack-Request-Timestamp"),
                                      body, request.headers.get("X-Slack-Signature")):
        raise HTTPException(401, "Bad Slack signature")
    form = {key: values[0] for key, values in parse_qs(body.decode()).items()}
    command, user = form.get("command", ""), form.get("user_name", "someone")
    try:
        if command == "/deploy":
            trigger_jenkins(DEPLOY_JOB)
            return reply(f"@{user} started a deploy of main. Progress will appear here.")
        if command == "/rollback":
            trigger_jenkins(ROLLBACK_JOB)
            return reply(f"@{user} requested a rollback to the previous version.")
        if command == "/status":
            return reply(live_version())
    except Exception as error:  # noqa: BLE001 - tell the user instead of a bare 500
        return reply(f"Could not complete {command}: {error}")
    return reply(f"Unknown command {command}. Try /deploy, /rollback or /status.")


@app.get("/health")
def health():
    return {"status": "ok"}
