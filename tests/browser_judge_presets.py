"""Exercise the actual dashboard JS up to the outgoing job request in Chromium."""

import argparse
import re

from fastapi.testclient import TestClient
from playwright.sync_api import sync_playwright

from agentforge.api import app


def check_submissions(executable_path=None):
    html = TestClient(app).get("/").text
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=executable_path)
        page = browser.new_page()
        origin = "http://127.0.0.1:8080"
        page.route(origin + "/", lambda route: route.fulfill(content_type="text/html", body=html))
        page.route(origin + "/configuration", lambda route: route.fulfill(json={
            "provider": "ollama", "model": "fixture", "validator": "local",
            "planning_experiment_configured": False,
        }))
        page.route(origin + "/history", lambda route: route.fulfill(json=[]))
        # Record the request without starting a model or modifying a workspace.
        page.route(origin + "/jobs", lambda route: route.fulfill(status=422, json={"detail": "probe"}))
        page.goto(origin)
        page.locator("#token").fill("fixture")
        page.locator("#trusted").check()

        cases = {
            "Invoice total": "examples/invoice_total",
            "Duplicate order retry": "examples/duplicate_order",
            "CSV final row": "examples/csv_final_row",
            "Optional API field": "examples/optional_api_field",
            "Bounded network retry": "examples/bounded_retry",
        }
        select = page.get_by_role("combobox")
        assert select.locator("option").count() == len(cases) + 1
        for label, expected in cases.items():
            option = select.locator("option").filter(has_text=re.compile(re.escape(label) + "$"))
            select.select_option(value=option.get_attribute("value"))
            prompt = page.locator("#prompt").input_value()
            with page.expect_request(lambda req: req.url == origin + "/jobs" and req.method == "POST") as event:
                page.locator("#start").click()
            job = event.value.post_data_json
            assert job["source_repo"] == expected, f"{label} submitted {job['source_repo']}, expected {expected}"
            assert job["request"] == prompt
            print(f"{label} -> POST /jobs -> {expected}")
        browser.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chromium", help="use an existing Chromium executable")
    check_submissions(parser.parse_args().chromium)
