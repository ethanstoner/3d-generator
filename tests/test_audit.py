"""Regression tests for the December 2026 audit. The app runs in its own process
(tests/run_app.py) and talks to a stand-in ComfyUI (tests/fake_comfyui.py), so
restarts, outages and path handling are exercised for real, without a GPU."""
import http.client
import io
import json
import os
import subprocess
import sys
import time
import zipfile
from pathlib import Path
from urllib.parse import quote

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).parent))
from fake_comfyui import FakeComfyUI, free_port

ROOT = Path(__file__).parent.parent
PASSWORD = "audit-pw"
PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 64


class App:
    def __init__(self, base: Path, comfy_url: str, **env):
        # One level down, so a request that climbs out of jobs/ lands in base/
        # and not in anything real.
        self.base, self.jobs = base, base / "jobs"
        self.jobs.mkdir(parents=True, exist_ok=True)
        self.env = {**os.environ, "SITE_PASSWORD": PASSWORD, "SECRET_KEY": "audit-key",
                    "COMFYUI_URL": comfy_url, "COMFYUI_OUTPUT_DIR": "",
                    "OLLAMA_URL": "http://127.0.0.1:59998", **env}
        self.proc = self.http = None

    def start(self, login=True):
        self.port = free_port()
        self.proc = subprocess.Popen(
            [sys.executable, str(ROOT / "tests" / "run_app.py"), str(self.jobs), str(self.port)],
            stdin=subprocess.PIPE, env=self.env, cwd=ROOT)
        self.http = httpx.Client(base_url=f"http://127.0.0.1:{self.port}", timeout=20)
        wait_until(lambda: self._up(), "app start")
        if login:
            assert self.http.post("/api/auth", json={"password": PASSWORD}).status_code == 200
        return self

    def _up(self):
        try:
            return self.http.get("/api/check-auth").status_code == 200
        except httpx.TransportError:
            return False

    def stop(self):
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.stdin.write(b"stop\n")
                self.proc.stdin.flush()
                self.proc.wait(15)
            except (OSError, subprocess.TimeoutExpired):
                self.proc.kill()
                self.proc.wait(5)

    def raw(self, method, path):
        """Send the path exactly as written; httpx would tidy up the dots."""
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        cookie = "; ".join(f"{k}={v}" for k, v in self.http.cookies.items())
        c.request(method, path, headers={"Cookie": cookie})
        r = c.getresponse()
        return r.status, r.read()

    def generate(self, name="a.png", data=PNG):
        return self.http.post("/api/generate", data={"mode": "image", "triangles": 4000},
                              files={"file": (name, data, "image/png")})

    def batch(self, names, data=PNG):
        r = self.http.post("/api/generate-batch", data={"triangles": 4000},
                           files=[("files", (n, data, "image/png")) for n in names])
        assert r.status_code == 200, r.text
        return r.json()

    def job(self, job_id):
        return self.http.get(f"/api/jobs/{job_id}").json()

    def wait_done(self, job_id, seconds=20):
        wait_until(lambda: self.job(job_id).get("status") in ("completed", "failed"), "job end", seconds)
        return self.job(job_id)

    def pending(self):
        f = self.jobs / "pending.json"
        return [r["job_id"] for r in json.loads(f.read_text())] if f.exists() else []


def wait_until(check, what, seconds=20):
    deadline = time.time() + seconds
    while time.time() < deadline:
        if check():
            return
        time.sleep(0.05)
    raise AssertionError(f"timed out waiting for {what}")


@pytest.fixture
def comfy():
    c = FakeComfyUI().start()
    yield c
    c.release()
    c.stop()


@pytest.fixture
def app(tmp_path, comfy):
    a = App(tmp_path / "site", comfy.url).start()
    yield a
    a.stop()


# --- the happy path, so the rest means something ---

def test_image_becomes_a_model(app, comfy):
    done = app.wait_done(app.generate("chair.png").json()["job_id"])
    assert done["status"] == "completed", done
    assert sorted(done["files"]) == ["texture.png", "textured.glb", "untextured.glb"]
    assert comfy.prompts[0]["30"]["inputs"]["value"] == 4000


# --- job ids must not climb out of jobs/ ---

@pytest.mark.parametrize("bad", ["%2e%2e", "%2e"])
def test_delete_cannot_leave_the_jobs_dir(app, bad):
    (app.base / "keep.txt").write_text("x")
    (app.jobs / "0123abcd").mkdir()
    status, _ = app.raw("DELETE", f"/api/history/{bad}")
    assert (app.base / "keep.txt").exists() and (app.jobs / "0123abcd").exists()
    assert status == 404


def test_zip_downloads_cannot_read_outside_the_jobs_dir(app, tmp_path):
    (app.base / ".env").write_text("SITE_PASSWORD=hunter2")
    other = tmp_path / "elsewhere"
    other.mkdir()
    (other / "private.txt").write_text("private")
    status, body = app.raw("GET", "/api/jobs/%2e%2e/download")
    assert status == 404 and b"hunter2" not in body
    r = app.http.post("/api/download-multi", json={"job_ids": ["..", str(other)]})
    assert zipfile.ZipFile(io.BytesIO(r.content)).namelist() == []


# --- queue and restarts ---

def test_clean_shutdown_keeps_the_running_job(app, comfy):
    comfy.mode = "slow"
    ids = [j["job_id"] for j in app.batch(["a.png", "b.png"])["jobs"]]
    wait_until(lambda: app.job(ids[0])["status"] == "running", "first job to start")
    app.stop()
    assert app.pending() == ids
    comfy.release()
    app.start()
    for i in ids:
        assert app.wait_done(i)["status"] == "completed"


def test_queue_waits_while_comfyui_is_down(app, comfy):
    """Jobs restored after a reboot, or queued when ComfyUI drops, used to fail
    one after another within seconds, and failing deletes the upload."""
    comfy.mode = "slow"
    ids = [j["job_id"] for j in app.batch(["a.png", "b.png", "c.png"])["jobs"]]
    wait_until(lambda: app.job(ids[0])["status"] == "running", "first job to start")
    comfy.stop()
    first = app.wait_done(ids[0])
    assert first["status"] == "failed" and "gpu" in first["error"]
    time.sleep(8)       # Windows takes about 2 s to refuse each connection
    assert [app.job(i)["status"] for i in ids[1:]] == ["queued", "queued"]
    assert all(list((app.jobs / i).glob("input.*")) for i in ids[1:])
    assert app.pending() == ids[1:]
    comfy.mode = "ok"
    comfy.start()
    for i in ids[1:]:
        assert app.wait_done(i)["status"] == "completed"


def test_queue_position_does_not_depend_on_arrival_time(app, comfy):
    comfy.mode = "slow"
    first, second = [j["job_id"] for j in app.batch(["a.png", "b.png"])["jobs"]]
    wait_until(lambda: app.job(first)["status"] == "running", "first job to start")
    third = app.generate("c.png").json()["job_id"]
    assert app.job(second)["queue_position"] == 1
    assert app.job(third)["queue_position"] == 2


def test_batch_still_lists_finished_items_after_a_restart(app, comfy):
    batch = app.batch(["a.png", "b.png"])
    ids = [j["job_id"] for j in batch["jobs"]]
    for i in ids:
        app.wait_done(i)
    app.stop()
    app.start()
    jobs = app.http.get("/api/queue", params={"batch_id": batch["batch_id"]}).json()["jobs"]
    assert sorted(j["job_id"] for j in jobs) == sorted(ids)
    assert {j["status"] for j in jobs} == {"completed"}


def test_unreadable_history_is_set_aside_not_overwritten(app):
    broken = '[{"job_id": "0123abcd", "name": "Old mod'     # power cut mid-write
    (app.jobs / "history.json").write_text(broken)
    app.wait_done(app.generate().json()["job_id"])
    kept = [f.read_text() for f in app.jobs.glob("history.json*")]
    assert broken in kept


def test_name_saved_while_generating_survives(app, comfy):
    comfy.mode = "slow"
    job = app.generate().json()["job_id"]
    wait_until(lambda: app.job(job)["status"] == "running", "job to start")
    app.http.post(f"/api/jobs/{job}/meta", json={"name": "Chair", "description": "d"})
    comfy.release()
    app.wait_done(job)
    assert app.http.get("/api/history").json()[0].get("name") == "Chair"


# --- what comes back from ComfyUI ---

def test_untextured_model_is_the_new_one_past_200_generations(app, comfy):
    comfy.outputs.update({f"Untextured_{i:05d}_.glb": b"old" for i in range(1, 451)})
    comfy.next_index = 451
    job = app.generate().json()["job_id"]
    app.wait_done(job)
    assert (app.jobs / job / "untextured.glb").read_bytes().startswith(b"glTF")


def test_run_without_a_model_is_a_failure(app, comfy):
    comfy.mode = "no_output"
    done = app.wait_done(app.generate().json()["job_id"])
    assert done["status"] == "failed" and done["error"]


def test_interrupted_run_does_not_block_the_queue(app, comfy):
    comfy.mode = "interrupted"
    done = app.wait_done(app.generate().json()["job_id"], 10)
    assert done["status"] == "failed" and "cancelled" in done["error"]


def test_rejected_workflow_says_which_node_is_missing(app, comfy):
    comfy.mode = "reject"
    done = app.wait_done(app.generate().json()["job_id"])
    assert "Hy3DMeshGenerator" in done["error"]
    assert "127.0.0.1" not in done["error"]


def test_upload_does_not_use_the_visitors_filename_in_comfyui(app, comfy):
    app.wait_done(app.generate("example.png").json()["job_id"])
    assert comfy.uploads and "example.png" not in comfy.uploads


@pytest.mark.parametrize("suffix", ["/"])
def test_comfyui_url_may_end_in_a_slash(tmp_path, comfy, suffix):
    a = App(tmp_path / "site", comfy.url + suffix).start()
    try:
        assert a.wait_done(a.generate().json()["job_id"])["status"] == "completed"
    finally:
        a.stop()


# --- uploads and downloads ---

def test_a_file_that_is_not_an_image_is_skipped(app):
    r = app.http.post("/api/generate-batch", data={"triangles": 4000}, files=[
        ("files", ("good.png", PNG, "image/png")),
        ("files", ("page.png", b"<html><script>1</script>", "image/png"))]).json()
    assert [j["filename"] for j in r["jobs"]] == ["good.png"]
    assert [s["filename"] for s in r["skipped"]] == ["page.png"]


def test_zip_download_works_for_a_name_outside_latin1(app):
    job = app.generate().json()["job_id"]
    app.wait_done(job)
    app.http.post(f"/api/jobs/{job}/meta", json={"name": "カピバラ", "description": ""})
    r = app.http.get(f"/api/jobs/{job}/download")
    assert r.status_code == 200
    assert quote("カピバラ.zip") in r.headers["content-disposition"]


def test_private_files_are_not_cacheable_by_the_cdn(app):
    job = app.generate().json()["job_id"]
    app.wait_done(job)
    for path in ("files/texture.png", "thumb"):
        cache = app.http.get(f"/api/jobs/{job}/{path}").headers["cache-control"]
        assert "private" in cache and "public" not in cache


# --- sessions ---

def test_session_expires_on_the_server_too(monkeypatch):
    from backend import main
    from itsdangerous import SignatureExpired
    token = main.signer.dumps({"ok": True})
    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() + main.SESSION_SECONDS + 5)
    with pytest.raises(SignatureExpired):
        main.signer.loads(token, max_age=main.SESSION_SECONDS)


def test_changing_the_password_ends_old_sessions(app):
    app.stop()
    app.env["SITE_PASSWORD"] = "a-new-one"
    cookies = dict(app.http.cookies)
    app.start(login=False)
    app.http.cookies.update(cookies)
    assert app.http.get("/api/history").status_code == 401


def test_default_secret_key_cannot_forge_a_session(tmp_path, comfy):
    """The repo is public, so a cookie signed with its placeholder key must not
    open an install that forgot to set SECRET_KEY."""
    from itsdangerous import URLSafeSerializer, URLSafeTimedSerializer
    a = App(tmp_path / "site", comfy.url, SECRET_KEY="change-me").start(login=False)
    try:
        for forged in (URLSafeSerializer("change-me").dumps({"ok": True}),
                       URLSafeTimedSerializer("change-me").dumps({"ok": True})):
            r = httpx.get(f"{a.http.base_url}/api/history", cookies={"session": forged})
            assert r.status_code == 401
    finally:
        a.stop()


def test_password_guessing_is_slowed_down(app):
    codes = [app.http.post("/api/auth", json={"password": f"guess{i}"}).status_code for i in range(15)]
    assert codes[0] == 401 and codes[-1] == 429
    # Someone else behind the same tunnel is not locked out with them.
    r = app.http.post("/api/auth", json={"password": PASSWORD}, headers={"X-Forwarded-For": "203.0.113.9"})
    assert r.status_code == 200


@pytest.mark.parametrize("body", ["[]", "nonsense", "{}"])
def test_malformed_login_is_a_client_error(app, body):
    r = app.http.post("/api/auth", content=body, headers={"content-type": "application/json"})
    assert 400 <= r.status_code < 500


# --- Ollama ---

def test_slow_ollama_is_reported_not_a_500(monkeypatch):
    import asyncio
    from backend import llm

    async def slow(*a, **k):
        raise httpx.ReadTimeout("")
    monkeypatch.setattr(httpx.AsyncClient, "post", slow)
    for call in (llm.refine_idea("cat"), llm.describe_image("aGk=")):
        with pytest.raises(RuntimeError, match="ollama"):
            asyncio.run(call)
