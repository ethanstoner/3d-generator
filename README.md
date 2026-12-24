# 3d generator (Qorlyt)

A web app that turns one image into a textured 3D model (GLB) in about 90 seconds, on my own GPU. Friends use it as **Qorlyt** to make models for Blender, Unity and Roblox Studio.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/architecture-dark.png">
  <img src="docs/architecture-light.png" alt="An image goes from the browser to a FastAPI backend, into a queue that survives restarts, then to ComfyUI running Hunyuan3D 2.1 on my own GPU. The finished 3D model comes back to the browser to view and download.">
</picture>

### Highlights

- **About 90 seconds per model:** median 91s over the 64 Hunyuan3D 2.1 generations in the app's own history (range 80–150s, 4k triangles, RTX 4090).
- **A queue that survives restarts:** jobs run one at a time on the GPU. Work is saved to disk and replayed on startup, and if ComfyUI goes down the queue waits for it.
- **Live progress:** ComfyUI's per-node WebSocket events become a percentage and a stage in the browser.
- **Bulk upload of up to 50 images,** where one bad file is skipped and reported instead of failing the batch.

**Python · FastAPI · ComfyUI · Hunyuan3D 2.1 · Ollama · WebSockets · JavaScript · Cloudflare Tunnel**

## What it does

- **Image → 3D model** — upload PNG / JPG / WEBP (or paste from clipboard), get back a textured GLB, an untextured GLB, and the raw texture map (PNG)
- **Prompt helper** — describe a rough idea and get a polished name / description / image-generation prompt back from a local Ollama model, built to the project's backpack/UGC generation rules; plus a one-click "research prompt" preset to paste into Claude / ChatGPT / Gemini with web search. Past results are saved to a shared, browsable history.
- **AI item naming** — one click runs the input image through a local vision model (`llama3.2-vision:11b`) and returns a ready-to-paste Roblox marketplace name + description
- **Triangle count presets** — pick mesh density (4k / 10k / 20k / 40k); the choice persists and shows as a badge in history
- **Model stats** — every result shows triangle count, file size, and generation time
- **Live GPU status** — the frontend pings the backend, which pings the GPU host; the dot in the header goes green when the rig is reachable, red when it's offline (powered down, network issue, ComfyUI restarting). The Generate button auto-disables when offline so users don't queue jobs that can't run.
- **Bulk upload** — drop in up to 50 images at once; they queue and generate one after another, with a batch tray showing what is waiting, rendering and done. Selected results come down as a single zip. An unusable file is skipped and reported rather than failing the batch.
- **Async job queue** — multiple friends can submit at once. Jobs run one at a time on the GPU; everyone else sees their queue position and an ETA computed from a ~90s per-job estimate. Queued work is mirrored to disk and replayed on startup, so a restart doesn't drop a batch left running. If ComfyUI is unreachable, waiting jobs hold until it is back.
- **Item metadata** — name and description are editable and persist per item (AI naming is one source, not the only one); items can be flagged "uploaded to Roblox" so a shared group doesn't upload the same thing twice.
- **Real-time progress** — the backend holds a persistent WebSocket to ComfyUI, mapping per-node progress events back to the user's job and pushing percentage + current stage to the browser (polled every 2s).
- **Persistent history** — every generation is stored on disk; users can re-open any past result in the 3D viewer or download the zip later without re-running the workflow.
- **Three preview tabs** — textured model, untextured mesh, and the standalone texture map, all rendered in-browser with Google's `<model-viewer>` web component.
- **Shared-password auth** — signed cookie via `itsdangerous`, 7-day session that ends early if the password changes, and a limit of 10 wrong passwords per address in 5 minutes.

| password gate | prompt helper (local LLM) | finished model, 100 s |
| --- | --- | --- |
| ![password gate](docs/screenshots/homepage.png) | ![prompt helper](docs/screenshots/prompt-helper.png) | ![A finished guitar model in the browser viewer, with its name, stats and download button](docs/screenshots/past-generation.png) |

## Architecture

The picture at the top is the whole path. The browser polls every 2 seconds, and
the backend turns ComfyUI's per-node events into the percentage it shows.

- **Backend** — FastAPI, async queue worker (`asyncio.Queue`), a `gpu_lock` that serializes ComfyUI jobs and Ollama prompt-help calls so they never compete for VRAM, `httpx` for ComfyUI REST, `websockets` for live progress, `itsdangerous` for cookie signing
- **Frontend** — single-file vanilla HTML/CSS/JS, no build step, Google `<model-viewer>` (self-hosted, not CDN) for GLB rendering
- **3D pipeline** — ComfyUI workflow (`backend/workflows/image_to_3d.json`) running Hunyuan3D 2.1 image-to-3D on a separate GPU box
- **Prompt helper** — local Ollama (`llama3.2:3b`) on the same GPU host, called with `format: json` and `keep_alive: 0` so the model unloads after responding
- **Storage** — per-job directory on disk (`jobs/<id>/`), `history.json` as the index
- **Deploy** — Cloudflare Tunnel fronts the FastAPI app; no inbound ports exposed

## Project layout

```
backend/
  main.py              # FastAPI app, queue worker, all endpoints
  comfyui.py           # ComfyUI client: upload, submit, listen, download
  llm.py               # Ollama client, rules loader, research-prompt builder
  rules/
    backpack_rules.md  # prompt-authoring rules injected into the LLM prompts
  workflows/
    image_to_3d.json   # Hunyuan3D workflow template
tests/
  test_smoke.py        # auth, validation, helpers, pending queue
  test_audit.py        # the real app against a stand-in ComfyUI: restarts, outages, sessions
  test_browser.py      # the page in a real browser (skipped without Playwright)
  fake_comfyui.py      # the stand-in: same routes and WebSocket events, no GPU
frontend/
  index.html
  app.js               # auth, upload, polling, history, model-viewer wiring
  style.css
  vendor/
    model-viewer.min.js  # self-hosted, version-pinned
```

## What you need

This repo is only the web app. The heavy lifting happens in a **separate ComfyUI
install with the Hunyuan3D 2.1 nodes and model weights**, which you must set up
yourself — none of it is vendored here, and the app is useless without it.

**Hardware** — an NVIDIA GPU with a working CUDA build of PyTorch. Developed and
measured on a 24GB RTX 4090. The textured pipeline (multi-view generation, baking,
inpainting) is the VRAM-hungry part; the backend holds a single `gpu_lock` so 3D
jobs and Ollama calls can never run concurrently on the same card. CPU-only will
not work.

**ComfyUI** with custom nodes providing these classes — the workflow in
`backend/workflows/image_to_3d.json` fails to load without every one of them:

| Node classes | Provided by |
| --- | --- |
| `Hy3DMeshGenerator`, `Hy3DMultiViewsGenerator`, `Hy3DBakeMultiViews`, `Hy3DInPaint`, `Hy3D21VAELoader`, `Hy3D21VAEDecode`, `Hy3D21CameraConfig`, `Hy3D21MeshUVWrap`, `Hy3D21PostprocessMesh`, `Hy3D21ExportMesh`, `Hy3D21LoadImageWithTransparency` | a ComfyUI Hunyuan3D 2.1 wrapper node pack |
| `Image Remove Background (rembg)` | a rembg background-removal node pack |
| `INTConstant` | ComfyUI-KJNodes |

**Model weights** (Hunyuan3D 2.1, downloaded into your ComfyUI install, not here):

- `hunyuan3d-dit-v2-1.ckpt`
- `hunyuan3d-vae-v2-1.ckpt`

**Ollama** (optional) — only the prompt helper and AI item naming need it. Pull
`llama3.2:3b` and `llama3.2-vision:11b`. Everything else works without it.

## Run it locally

```bash
python -m venv venv
# Linux/macOS: venv/bin/pip     Windows: venv\Scripts\pip
venv/bin/pip install -r backend/requirements.txt

venv/bin/python -m uvicorn backend.main:app --host 0.0.0.0 --port 8090
```

Open `http://localhost:8090`. On Windows, `start_all.bat` brings up Ollama,
ComfyUI and the backend together, with the backend on port 8080 (set
`COMFYUI_BAT` to your ComfyUI launcher first); `stop_all.bat` tears them down.

### Configuration

`.env` at the project root (gitignored):

| Variable | Default | Purpose |
| --- | --- | --- |
| `SITE_PASSWORD` | `change-me` | Shared password for the gate. **Change it.** |
| `SECRET_KEY` | random at each start | Signs the session cookie. Set it to any long random string, or everyone is logged out when the server restarts. |
| `COMFYUI_URL` | `http://127.0.0.1:8188` | Where ComfyUI is reachable |
| `COMFYUI_OUTPUT_DIR` | unset | ComfyUI's output dir, if the app can see it on disk. When unset the exported GLB is fetched over HTTP instead |
| `OLLAMA_URL` | `http://127.0.0.1:11435` | Ollama endpoint (note: not the default 11434) |
| `OLLAMA_MODEL` | `llama3.2:3b` | Prompt-helper model |
| `OLLAMA_VISION_MODEL` | `llama3.2-vision:11b` | Item-naming vision model |

## Tests

```bash
venv/bin/pip install -r backend/requirements-dev.txt
venv/bin/python -m pytest tests/
```

72 tests, no GPU, ComfyUI or Ollama needed. Most run the real app in its own
process against a stand-in ComfyUI that speaks the same HTTP and WebSocket
protocol: a clean shutdown mid-job, ComfyUI going down with a queue waiting, a
rejected workflow, job ids that try to leave the jobs folder, expired and forged
sessions. The suite takes a few minutes, since it restarts servers for real.

Eight of the 72 drive the page in a browser and are skipped unless Playwright is
there (`pip install playwright`, then `playwright install chromium`). The 3D
pipeline itself, and the Ollama models, are not covered by automated tests.

## API

| Method | Path | Description |
| --- | --- | --- |
| `POST` | `/api/auth` | Validate password, set signed cookie |
| `GET` | `/api/check-auth` | Check existing session |
| `GET` | `/api/status` | ComfyUI online check |
| `POST` | `/api/prompt-help` | Refine a rough idea into name / description / image prompt (Ollama) |
| `GET` `DELETE` | `/api/prompt-history` `/api/prompt-history/{id}` | Shared prompt-help history |
| `POST` | `/api/jobs/{id}/name` | Name + describe an item from its input image (Ollama vision) |
| `GET` | `/api/research-prompt` | Static research-prompt preset to paste into an LLM |
| `POST` | `/api/generate` | Submit image + triangle count, returns `job_id` |
| `POST` | `/api/generate-batch` | Queue up to 50 images at once; unusable files are skipped and reported |
| `GET` | `/api/queue` | Poll a whole batch in one request |
| `GET` | `/api/jobs/{id}` | Poll status, progress, stage, queue position, model stats |
| `GET` | `/api/jobs/{id}/files/{name}` | Serve `textured.glb` / `untextured.glb` / `texture.png` |
| `GET` | `/api/jobs/{id}/thumb` | Input-image thumbnail for history rows |
| `POST` | `/api/jobs/{id}/meta` | Save a user-edited name / description |
| `POST` | `/api/jobs/{id}/uploaded` | Toggle the shared "uploaded to Roblox" flag |
| `GET` | `/api/jobs/{id}/download` | Zip of all outputs, named after the item |
| `POST` | `/api/download-multi` | One zip for many items, a folder per item |
| `GET` | `/api/history` | List past generations |
| `DELETE` | `/api/history/{id}` | Delete a past generation |

## Notes

- The live queue is in-memory, but queued work is mirrored to `jobs/pending.json` and replayed in order on startup, so a restart no longer drops a batch that was left to run. A job's pending record is only cleared once it reaches a terminal state, so one interrupted mid-generation is re-queued and re-run from the start rather than lost — its partial progress is discarded. Fine for a few friends, would swap to Redis/SQLite for anything bigger.
- GLB files for the untextured mesh are written directly to ComfyUI's output folder (not the history API), so the backend snapshots the directory before submission and diffs after to find the new file — with an HTTP fallback when the filesystem isn't reachable.
- App `.html`/`.js`/`.css` responses send `Cache-Control: no-cache` so users behind the Cloudflare tunnel pick up frontend updates immediately; version-pinned vendor libs (`/vendor/`) and immutable per-job files are cached hard instead.
- The backend reaches the GPU host by **hostname**, not a DHCP-assigned IP: the GPU box's lease can change and silently break the deployment, while the router's DNS keeps the hostname pointing at the right machine.
- See [`CHANGELOG.md`](CHANGELOG.md) for the release history.
