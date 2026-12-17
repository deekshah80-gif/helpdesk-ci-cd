"""Selenium fixtures: headless Chrome locally, or a remote Selenium container in CI."""
import os
import pathlib
import time

import pytest
from selenium import webdriver
from selenium.webdriver.chrome.options import Options

BASE_URL = os.environ.get("BASE_URL", "http://localhost:8000")
REMOTE_URL = os.environ.get("SELENIUM_REMOTE_URL")
SCREENSHOT_DIR = pathlib.Path(os.environ.get("SCREENSHOT_DIR", "reports/screenshots"))


def _chrome_options():
    options = Options()
    for arg in ("--headless=new", "--no-sandbox", "--disable-dev-shm-usage",
                "--window-size=1366,900"):
        options.add_argument(arg)
    return options


def _remote_driver(options):
    # The Selenium container needs a few seconds to accept sessions after it starts.
    last_error = None
    for _ in range(30):
        try:
            return webdriver.Remote(command_executor=REMOTE_URL, options=options)
        except Exception as error:  # noqa: BLE001 - retry on any connection problem
            last_error = error
            time.sleep(2)
    raise last_error


@pytest.fixture(scope="session")
def base_url():
    return BASE_URL.rstrip("/")


@pytest.fixture
def driver():
    options = _chrome_options()
    browser = _remote_driver(options) if REMOTE_URL else webdriver.Chrome(options=options)
    browser.implicitly_wait(5)
    yield browser
    browser.quit()


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    """Save a screenshot whenever a UI test fails, so the pipeline can archive it."""
    outcome = yield
    report = outcome.get_result()
    browser = item.funcargs.get("driver")
    if report.when == "call" and report.failed and browser is not None:
        SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
        browser.save_screenshot(str(SCREENSHOT_DIR / f"{item.name}.png"))
