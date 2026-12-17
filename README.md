# HelpDesk: a zero-touch CI/CD pipeline

A support-ticket web app (customers raise tickets, agents work a queue, admins get a dashboard) and
a pipeline around it. After `git push`, nobody clicks anything: the code is linted, tested, scanned,
built, browser-tested with Selenium and deployed with **zero downtime**. A failed deploy rolls back by itself,
and Slack reports every step.

```
git push ─► GitHub webhook ─► Jenkins ─┬─ lint + unit tests (parallel)
                                       ├─ Docker build  (tag = build number + commit)
                                       ├─ Trivy security scan
                                       ├─ Selenium UI tests (headless Chrome in a throwaway Docker network)
                                       ├─ pull request?  → preview container + link commented on the PR
                                       └─ main branch?   → push image → blue-green deploy behind Nginx
                                                              ├─ health check passes → traffic switches
                                                              └─ health check fails  → traffic stays on the old version
Slack ◄── a message at every stage          /deploy  /rollback  /status ──► Slack bridge ──► Jenkins
```

## Tools and what each one does

| Tool | Role |
|---|---|
| GitHub | Source code. Its webhook starts the pipeline on every push and pull request. |
| Jenkins | Runs the pipeline defined in `Jenkinsfile` (pipeline as code). |
| Docker | Builds the image, runs the test environment, runs every deployed version. |
| Selenium | Drives a real browser through login, ticket creation, status changes and role checks. |
| Slack | Stage-by-stage notifications and `/deploy`, `/rollback`, `/status` commands. |
| Nginx | Switches live traffic between the blue and green containers. |
| Trivy | Fails the build if the image has fixable CRITICAL vulnerabilities. |
| pytest, flake8 | Unit tests and style checks. |
| FastAPI + SQLite | The HelpDesk app itself. |

## Repository layout

```
app/                  FastAPI app, Jinja templates, CSS
tests/unit/           pytest tests (run in the pipeline, inside Docker)
tests/selenium/       browser tests (run against the freshly built container)
Dockerfile            3 stages: base -> test -> runtime
docker-compose.test.yml   app + Chrome + test runner (the Selenium stage)
nginx/                proxy whose upstream file is rewritten to switch colours
scripts/              deploy.sh, rollback.sh, preview.sh, cleanup_previews.sh, lib.sh
Jenkinsfile           the main pipeline
Jenkinsfile.rollback  the job behind /rollback
slack_bridge/         tiny service that turns Slack slash commands into Jenkins calls
jenkins/, docker-compose.jenkins.yml   Jenkins (with Docker CLI + plugins) and the bridge
```

## 1. Run the app on its own (2 minutes)

```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements-dev.txt
uvicorn app.main:app --reload          # http://localhost:8000
pytest tests/unit -q                   # 16 tests
```

Demo accounts: `customer / customer123`, `agent / agent123`, `admin / admin123` (also `customer2`).
The sidebar footer shows **Build, Commit and Deployed time**. That is what changes on screen after each deploy.

## 2. One-time pipeline setup

1. **Docker Desktop** (WSL2 backend). To keep images off a full C: drive:
   Settings → Resources → Advanced → *Disk image location* → a folder on D:.
2. **Start Jenkins and the Slack bridge**
   ```powershell
   copy .env.example .env
   docker compose -f docker-compose.jenkins.yml up -d --build
   docker compose -f docker-compose.jenkins.yml exec jenkins cat /var/jenkins_home/secrets/initialAdminPassword
   ```
   Open http://localhost:8081, paste the password, install the suggested plugins, create your admin user.
3. **Credentials** (Manage Jenkins → Credentials → Global):

   | ID | Type | Value |
   |---|---|---|
   | `dockerhub` | Username with password | Docker Hub login |
   | `github-token` | Secret text | GitHub token with `repo` scope (for PR comments) |
   | `slack-token` | Secret text | Slack bot token (`xoxb-...`) |

   Then edit `IMAGE_NAME` at the top of `Jenkinsfile` to your Docker Hub repo.
4. **Jobs**
   - *Multibranch Pipeline* named **`helpdesk`**, source = your GitHub repo (discover branches and pull requests).
   - *Pipeline* named **`helpdesk-rollback`**, "Pipeline script from SCM", Script Path `Jenkinsfile.rollback`.
5. **Webhook** (so GitHub can reach Jenkins on your laptop):
   ```powershell
   ngrok http 8081
   ```
   GitHub repo → Settings → Webhooks → Add webhook:
   Payload URL `https://<your-id>.ngrok-free.app/github-webhook/`, content type `application/json`,
   events *Push* and *Pull requests*.
6. **Slack**
   - Create an app at api.slack.com with the `chat:write` scope, install it, invite it to `#ci-cd`.
   - Manage Jenkins → System → *Slack*: workspace + the `slack-token` credential, default channel `#ci-cd`.
   - Slash commands `/deploy`, `/rollback`, `/status` → Request URL `https://<tunnel-to-port-3000>/slack/command`
     (a second tunnel: `ngrok http 3000`).
   - Put the app's *Signing Secret* and a Jenkins API token (your user → Security → API Token) in `.env`,
     then `docker compose -f docker-compose.jenkins.yml up -d`.
   - Optional: a Slack *incoming webhook* URL in `SLACK_WEBHOOK_URL` makes the deployed app post High/Urgent tickets.

The live app is served at **http://localhost:8080** (Nginx). Pull request previews use ports `9000 + PR number`.

## 3. Five-minute demo

1. Open the live app (`:8080`), the Jenkins job and `#ci-cd` side by side. Point at the build number in the footer.
2. Change something visible (for example the Urgent colour `--p-urgent` in `app/static/style.css`), commit, `git push`.
3. Nothing else to touch: the webhook fires, the stages go green in Jenkins, Slack posts each step,
   and the live page changes to the new build with no downtime.
4. Push a deliberately broken change (for example make `/tickets/new` return an error). Selenium fails,
   Slack goes red, the Selenium report shows a screenshot, and the live site is untouched.
5. Open a pull request: a preview container appears and the link is commented on the PR.
6. Type `/rollback` in Slack: traffic switches back to the previous version.

## 4. How to explain it (viva questions)

- **CI vs CD?** CI merges and tests every change automatically (lint, unit, UI tests, scan). CD takes a build that passed and releases it automatically (deploy).
- **How does the webhook work?** GitHub sends an HTTP POST to Jenkins on each push or PR. ngrok exposes the laptop's Jenkins to the internet.
- **Blue-green?** Two identical environments. The new version starts on the idle colour, is health-checked, then Nginx is reloaded to point at it. Reloading does not drop connections, so there is no downtime.
- **What if the new version is broken?** The health check or the post-switch check fails, Nginx points back at the old container and the new one is removed.
- **Why Selenium in Docker?** The browser and the app live in a throwaway network, so the test is identical on any machine and leaves nothing behind.
- **Why tag images with build number and commit?** Every running version can be traced to exact code, and old versions can be redeployed.
- **What is pipeline as code?** The `Jenkinsfile` is versioned in the repo, so the pipeline is reviewed and changed like any other code.

## 5. Notes and honest limits

- Blue and green share one SQLite volume, which is fine for a demo. In production you would use a real database and backward-compatible migrations.
- Jenkins runs as root with the Docker socket mounted. That is acceptable for a local demo, not for a shared server.
- PR previews are removed when `main` next deploys, not the moment a PR closes.
- The test report is pytest-html plus JUnit results. Allure can be added later with `allure-pytest` and the Jenkins Allure plugin.
- Windows: `.gitattributes` forces LF endings on `*.sh`; CRLF endings break the scripts inside Linux containers.

## 6. What was verified before handing this over

- Unit tests: 16 passing, lint clean.
- `deploy.sh`, `rollback.sh` and the failed-deploy path were exercised against a simulated Docker CLI (deploy, swap colours, rollback, unhealthy new version stays off the live path).
- Slack signature verification was checked with valid, forged and stale requests.
- **Not run yet:** the Docker build, the Selenium tests, the Jenkinsfile and the real Nginx switch. They need Docker, Chrome and Jenkins, so expect a small fix or two on the first real run. The console log will show exactly where.
