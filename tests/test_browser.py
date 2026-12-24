"""The page itself, in a real browser. Optional: skipped unless Playwright is
installed (pip install playwright, then playwright install chromium)."""
import base64
import json
import sys
import time
from pathlib import Path

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

sys.path.insert(0, str(Path(__file__).parent))
from test_audit import App, PASSWORD, PNG, app, comfy, wait_until  # noqa: F401  (fixtures)

# One red pixel. The page swaps out thumbnails it cannot decode, so this one is real.
PIXEL = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4z8AAAAMBAQDJ/pLvAAAAAElFTkSuQmCC")


@pytest.fixture(scope="module")
def browser():
    with sync_api.sync_playwright() as p:
        try:
            b = p.chromium.launch()
        except sync_api.Error:
            b = p.chromium.launch(channel="chrome")
        yield b
        b.close()


@pytest.fixture
def page(browser, app):
    context = browser.new_context(viewport={"width": 390, "height": 844})
    page = context.new_page()
    page.goto(f"http://127.0.0.1:{app.port}/")
    page.fill("#password-input", PASSWORD)
    page.click("#auth-btn")
    page.wait_for_selector("#gpu-status.online")
    yield page
    context.close()


def add_item(app, job_id, files, **fields):
    folder = app.jobs / job_id
    folder.mkdir()
    for f in files:
        (folder / f).write_bytes(PNG)
    path = app.jobs / "history.json"
    history = json.loads(path.read_text()) if path.exists() else []
    history.append({"job_id": job_id, "timestamp": int(time.time()), "filename": "a.png",
                    "files": files, "triangles": 4000, "size": 1000, "duration": 90, **fields})
    path.write_text(json.dumps(history))


def test_a_saved_name_cannot_run_script(app, page):
    """Names are shared: whatever one person saves, everyone's history renders."""
    add_item(app, "aaaaaaaa", ["texture.png"],
             name="x&quot;,z:(window.hacked=1),y:&quot;", description="")
    page.click(".history-icon")
    page.click(".history-item")
    page.wait_for_selector("#preview-section:not(.hidden)")
    assert page.evaluate("window.hacked") is None
    assert page.input_value("#item-name-input") == "x&quot;,z:(window.hacked=1),y:&quot;"


def test_an_item_never_shows_the_previous_items_files(app, page):
    add_item(app, "aaaaaaaa", ["textured.glb", "untextured.glb", "texture.png"], name="full")
    add_item(app, "bbbbbbbb", ["textured.glb"], name="partial")
    page.click(".history-icon")
    page.click(".history-item >> text=full")
    page.click(".tab[data-tab=texture]")
    page.click(".tab[data-tab=untextured]")
    page.click(".history-item >> text=partial")
    left = page.evaluate("""() => ['viewer-textured', 'viewer-untextured', 'texture-image']
        .map(id => document.getElementById(id).getAttribute('src') || '').join(' ')
        + ' ' + (document.getElementById('viewer-textured').getAttribute('poster') || '')""")
    assert "aaaaaaaa" not in left


def test_a_job_the_server_no_longer_has_ends_the_wait(app, comfy, page):
    comfy.mode = "slow"
    page.set_input_files("#file-input", {"name": "a.png", "mimeType": "image/png", "buffer": PNG})
    page.click("#generate-btn")
    wait_until(lambda: page.evaluate("activeJobId"), "job to be submitted")
    app.http.delete(f"/api/history/{page.evaluate('activeJobId')}")
    page.wait_for_selector("#error-section:not(.hidden)", timeout=8000)
    assert "NaN" not in page.inner_text("#app")


def test_an_expired_session_returns_to_the_password_page(app, page):
    page.context.clear_cookies()
    page.evaluate("checkGpuStatus()")
    page.wait_for_selector("#auth-gate:not(.hidden)", timeout=5000)


def test_too_many_wrong_passwords_says_so(browser, app):
    page = browser.new_page()
    page.goto(f"http://127.0.0.1:{app.port}/")
    for i in range(11):
        page.fill("#password-input", f"guess{i}")
        with page.expect_response("**/api/auth"):
            page.click("#auth-btn")
    page.wait_for_selector("#auth-error:has-text('too many')", timeout=3000)
    page.close()


def test_two_files_with_one_name_keep_their_own_pictures(app, comfy, page):
    comfy.mode = "slow"
    page.set_input_files("#file-input", [
        {"name": "image.png", "mimeType": "image/png", "buffer": PIXEL},
        {"name": "image.png", "mimeType": "image/png", "buffer": PIXEL + b"2"}])
    page.click("#generate-btn")
    page.wait_for_selector(".batch-item")
    shown = page.eval_on_selector_all(".batch-thumb", "els => els.map(e => e.getAttribute('src'))")
    assert len(shown) == 2 and len(set(shown)) == 2


@pytest.mark.parametrize("width", [320, 390])
def test_no_sideways_scroll_on_a_phone(app, page, width):
    page.set_viewport_size({"width": width, "height": 800})
    add_item(app, "aaaaaaaa", ["texture.png"], name="averyveryverylongnamewithoutanyspaces" * 3, uploaded=True)
    page.click(".history-icon")
    page.click(".history-item")
    page.click("[onclick='openPromptHelper()']")
    assert page.evaluate("document.documentElement.scrollWidth") <= width
