"""End-to-end tests: a real browser drives the deployed HelpDesk container."""
import base64
import uuid

import pytest
from selenium.webdriver.common.by import By
from selenium.webdriver.remote.file_detector import LocalFileDetector
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import Select, WebDriverWait

PASSWORDS = {"customer": "customer123", "agent": "agent123", "admin": "admin123"}
PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJ"
    "AAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def sign_in(driver, base_url, username):
    driver.delete_all_cookies()
    driver.get(f"{base_url}/login")
    driver.find_element(By.ID, "username").send_keys(username)
    driver.find_element(By.ID, "password").send_keys(PASSWORDS[username])
    driver.find_element(By.ID, "login-btn").click()
    WebDriverWait(driver, 10).until(EC.presence_of_element_located((By.ID, "current-role")))


def raise_ticket(driver, base_url, title, priority="High", screenshot_path=None):
    driver.get(f"{base_url}/tickets/new")
    driver.find_element(By.ID, "title").send_keys(title)
    driver.find_element(By.ID, "description").send_keys("Started this morning, nothing helps.")
    Select(driver.find_element(By.ID, "priority")).select_by_visible_text(priority)
    Select(driver.find_element(By.ID, "category")).select_by_visible_text("Network")
    if screenshot_path is not None:
        old_detector = driver.file_detector
        driver.file_detector = LocalFileDetector()
        try:
            driver.find_element(By.ID, "screenshots").send_keys(str(screenshot_path))
            driver.find_element(By.ID, "submit-ticket").click()
            WebDriverWait(driver, 10).until(
                EC.presence_of_element_located((By.ID, "ticket-title"))
            )
        finally:
            driver.file_detector = old_detector
    else:
        driver.find_element(By.ID, "submit-ticket").click()
        WebDriverWait(driver, 10).until(EC.presence_of_element_located((By.ID, "ticket-title")))


def unique_title(prefix):
    return f"{prefix} {uuid.uuid4().hex[:6]}"


@pytest.mark.parametrize("username", ["customer", "agent", "admin"])
def test_each_role_can_sign_in(driver, base_url, username):
    sign_in(driver, base_url, username)
    assert driver.find_element(By.ID, "current-role").text == username


def test_wrong_password_is_rejected(driver, base_url):
    driver.get(f"{base_url}/login")
    driver.find_element(By.ID, "username").send_keys("agent")
    driver.find_element(By.ID, "password").send_keys("not-the-password")
    driver.find_element(By.ID, "login-btn").click()
    assert "Wrong username or password" in driver.find_element(By.ID, "login-error").text


def test_build_banner_is_visible_after_login(driver, base_url):
    sign_in(driver, base_url, "customer")
    assert driver.find_element(By.ID, "build-number").text != ""
    assert driver.find_element(By.ID, "build-commit").text != ""


def test_customer_raises_ticket_and_sees_it_in_the_list(driver, base_url):
    title = unique_title("VPN drops every hour")
    sign_in(driver, base_url, "customer")
    raise_ticket(driver, base_url, title)
    assert driver.find_element(By.ID, "ticket-title").text == title
    assert driver.find_element(By.ID, "ticket-status").text == "Open"
    driver.get(f"{base_url}/tickets")
    assert title in driver.find_element(By.ID, "ticket-table").text


def test_customer_uploads_screenshot(driver, base_url, tmp_path):
    shot = tmp_path / "screen.png"
    shot.write_bytes(PNG_BYTES)
    title = unique_title("Broken layout")
    sign_in(driver, base_url, "customer")
    raise_ticket(driver, base_url, title, screenshot_path=shot)
    assert "screen.png" in driver.find_element(By.ID, "screenshot-list").text


def test_admin_assigns_and_agent_resolves_a_ticket(driver, base_url):
    title = unique_title("Cannot reset password")
    sign_in(driver, base_url, "customer")
    raise_ticket(driver, base_url, title)

    sign_in(driver, base_url, "admin")
    driver.get(f"{base_url}/tickets")
    driver.find_element(By.LINK_TEXT, title).click()
    Select(driver.find_element(By.ID, "assign-select")).select_by_visible_text(
        "Alex Agent (agent)"
    )
    driver.find_element(By.ID, "assign-btn").click()
    WebDriverWait(driver, 10).until(
        EC.text_to_be_present_in_element((By.ID, "ticket-status"), "In Progress"))
    assert driver.find_element(By.ID, "ticket-agent").text == "Alex Agent"

    sign_in(driver, base_url, "agent")
    driver.get(f"{base_url}/tickets")
    driver.find_element(By.LINK_TEXT, title).click()
    assert len(driver.find_elements(By.ID, "assign-btn")) == 0
    driver.find_element(By.ID, "status-resolved").click()
    WebDriverWait(driver, 10).until(
        EC.text_to_be_present_in_element((By.ID, "ticket-status"), "Resolved"))


def test_admin_dashboard_totals_add_up(driver, base_url):
    sign_in(driver, base_url, "customer")
    raise_ticket(driver, base_url, unique_title("Monitor flickers"))

    sign_in(driver, base_url, "admin")
    driver.get(f"{base_url}/admin")
    total = int(driver.find_element(By.ID, "stat-total").text)
    by_status = sum(int(driver.find_element(By.ID, f"stat-{name}").text)
                    for name in ("open", "in-progress", "resolved", "closed"))
    assert total >= 1
    assert total == by_status


def test_customer_cannot_open_the_admin_dashboard(driver, base_url):
    sign_in(driver, base_url, "customer")
    driver.get(f"{base_url}/admin")
    assert driver.find_element(By.ID, "error-title").text == "Access denied"


def test_health_endpoint_reports_ok(driver, base_url):
    driver.get(f"{base_url}/health")
    assert '"status":"ok"' in driver.page_source.replace(" ", "")
