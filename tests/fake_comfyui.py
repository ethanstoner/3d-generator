"""A stand-in ComfyUI: the same HTTP routes and WebSocket events the backend
uses, with no nodes, models or GPU behind them. It lets the queue, restart and
offline paths run end to end on a clean clone.

`mode` picks what the next prompt does:
  ok           progress events, then a texture and both GLBs
  slow         like ok, but holds the job at the first node until release()
  reject       HTTP 400 from /prompt, as when a custom node is not installed
  interrupted  the run is cancelled from ComfyUI's own page
  no_output    finishes without writing a model
"""
import asyncio
import socket
import threading

import uvicorn
from fastapi import FastAPI, Request, UploadFile, File, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, Response


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class FakeComfyUI:
    def __init__(self):
        self.port = free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self.mode = "ok"
        self.uploads: list[str] = []
        self.prompts: list[dict] = []
        self.outputs: dict[str, bytes] = {}
        self.next_index = 1          # the counter in Untextured_NNNNN_.glb
        self._release = threading.Event()
        self._server = None
        self._thread = None

    # --- lifecycle ---
    def start(self):
        config = uvicorn.Config(self._app(), host="127.0.0.1", port=self.port, log_level="critical")
        self._server = uvicorn.Server(config)
        self._thread = threading.Thread(target=self._server.run, daemon=True)
        self._thread.start()
        while not self._server.started:
            threading.Event().wait(0.02)
        return self

    def stop(self):
        if self._server:
            self._server.should_exit = True
            self._server.force_exit = True
            self._thread.join(10)
            self._server = None

    def release(self):
        self._release.set()

    # --- the app ---
    def _app(self) -> FastAPI:
        app = FastAPI()
        sockets: list[WebSocket] = []

        async def send(kind, **data):
            for ws in list(sockets):
                try:
                    await ws.send_json({"type": kind, "data": data})
                except Exception:
                    sockets.remove(ws)

        async def run(pid: str, mode: str):
            await asyncio.sleep(0.05)
            await send("executing", node="37", prompt_id=pid)
            await send("progress", value=15, max=30, prompt_id=pid)
            if mode == "slow":
                while not self._release.is_set():
                    await asyncio.sleep(0.02)
            if mode == "interrupted":
                await send("execution_interrupted", prompt_id=pid, node_id="37")
                return
            if mode != "no_output":
                self.outputs["Textured.glb"] = b"glTF textured " + pid.encode()
                self.outputs[f"Untextured_{self.next_index:05d}_.glb"] = b"glTF untextured " + pid.encode()
                self.outputs["Texture_00001_.png"] = b"\x89PNG texture"
                self.next_index += 1
            await send("executing", node=None, prompt_id=pid)

        @app.get("/system_stats")
        async def stats():
            return {"system": {}}

        @app.post("/upload/image")
        async def upload(image: UploadFile = File(...)):
            self.uploads.append(image.filename)
            return {"name": image.filename, "subfolder": "", "type": "input"}

        @app.post("/prompt")
        async def prompt(request: Request):
            body = await request.json()
            if self.mode == "reject":
                return JSONResponse(status_code=400, content={
                    "error": {"type": "missing_node_type",
                              "message": "Cannot execute because node Hy3DMeshGenerator does not exist.",
                              "details": "", "extra_info": {}},
                    "node_errors": {}})
            self.prompts.append(body["prompt"])
            pid = f"prompt-{len(self.prompts)}"
            asyncio.create_task(run(pid, self.mode))
            return {"prompt_id": pid}

        @app.get("/history/{pid}")
        async def history(pid: str):
            images = [{"filename": "Texture_00001_.png", "subfolder": "", "type": "output"}]
            done = "Texture_00001_.png" in self.outputs and self.mode != "no_output"
            return {pid: {"outputs": {"55": {"images": images}} if done else {}}}

        @app.api_route("/view", methods=["GET", "HEAD"])
        async def view(filename: str, subfolder: str = "", type: str = "output"):
            if filename not in self.outputs:
                return Response(status_code=404)
            return Response(self.outputs[filename], media_type="application/octet-stream")

        @app.websocket("/ws")
        async def ws(socket: WebSocket):
            await socket.accept()
            sockets.append(socket)
            await socket.send_json({"type": "status", "data": {}})
            try:
                while True:
                    await socket.receive_text()
            except WebSocketDisconnect:
                if socket in sockets:
                    sockets.remove(socket)

        return app
