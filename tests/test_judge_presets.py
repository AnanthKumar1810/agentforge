import shutil
import subprocess
import sys
from html.parser import HTMLParser
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from agentforge.api import app
from agentforge.validation import validate_workspace

ROOT = Path(__file__).resolve().parents[1]
# Known source-only repairs. Never modify the checked-in fixture or its tests.
REPAIRS = {
    "Invoice total": ("invoice.py", "tax = subtotal * tax_rate", "tax = discounted * tax_rate"),
    "Duplicate order retry": ("orders.py", "order.order_id == payment_key", "order.payment_key == payment_key"),
    "CSV final row": ("importer.py", 'text[:text.rfind("\\n") + 1]', "text"),
    "Optional API field": ("profiles.py", 'payload["phone_number"]', 'payload.get("phone_number")'),
    "Bounded network retry": ("client.py", "range(max_attempts + 1)", "range(max_attempts)"),
}


class PresetOptions(HTMLParser):
    def __init__(self):
        super().__init__()
        self.paths = {}
        self.current_path = None

    def handle_starttag(self, tag, attrs):
        if tag == "option":
            self.current_path = dict(attrs).get("value")

    def handle_data(self, data):
        if self.current_path:
            self.paths[data.strip()] = ROOT / self.current_path

    def handle_endtag(self, tag):
        if tag == "option":
            self.current_path = None


@pytest.fixture(scope="module")
def presets():
    page = TestClient(app).get("/")
    assert page.status_code == 200
    options = PresetOptions()
    options.feed(page.text)
    assert options.paths.keys() == REPAIRS.keys()
    return options.paths


def test_dashboard_presets_have_distinct_fixtures_and_tests(presets):
    roots = [path.resolve(strict=True) for path in presets.values()]
    assert len(set(roots)) == len(REPAIRS)
    test_files = set()
    for root in roots:
        found = {p.resolve(strict=True) for p in (root / "tests").glob("test_*.py")}
        assert found and test_files.isdisjoint(found)
        test_files.update(found)


@pytest.mark.parametrize("label", REPAIRS)
def test_preset_requires_its_own_repair(label, presets, tmp_path):
    source = tmp_path / "source"
    shutil.copytree(presets[label], source)
    before = validate_workspace(source, evidence_dir=tmp_path / "before")
    assert before.status == "failed" and before.checks[-1].test_outcomes.failed > 0

    # The exact unrelated change from the audit cannot turn a judge case green.
    (source / "sample.py").write_text("def value(): return 2\n", encoding="utf-8")
    unrelated = validate_workspace(source)
    assert unrelated.status == "failed" and unrelated.checks[-1].test_outcomes.failed > 0

    filename, old, new = REPAIRS[label]
    target = source / filename
    buggy = target.read_text(encoding="utf-8")
    assert buggy.count(old) == 1
    target.write_text(buggy.replace(old, new), encoding="utf-8")
    after = validate_workspace(source, evidence_dir=tmp_path / "after", failed_baseline=before)
    assert after.status == "verified", after.issues
    assert after.checks[-1].test_outcomes.passed >= 2


def test_duplicate_judge_fixture_rejected_at_startup():
    # Import the app in a fresh interpreter just as uvicorn does on startup.
    import_with_duplicate = (
        "import agentforge.judge_presets as catalog\n"
        "catalog.PRESETS += (catalog.PRESETS[0],)\n"
        "import agentforge.api"
    )
    startup = subprocess.run(
        [sys.executable, "-c", import_with_duplicate],
        capture_output=True, text=True, cwd=ROOT, timeout=20, check=False,
    )
    assert startup.returncode != 0
    assert "ValueError: Duplicate judge fixture examples/invoice_total" in startup.stderr
