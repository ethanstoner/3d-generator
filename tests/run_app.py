"""Run the real app in its own process against a throwaway jobs directory.
Usage: python tests/run_app.py <jobs_dir> <port>. A line on stdin (or closing
stdin) stops it the way Ctrl+C or a service manager would: gracefully."""
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

import uvicorn
from backend import main

jobs = Path(sys.argv[1])
main.JOBS_DIR = jobs
main.HISTORY_FILE = jobs / "history.json"
main.PENDING_FILE = jobs / "pending.json"
main.PROMPT_HISTORY_FILE = jobs / "prompt_history.json"
main.GPU_RETRY_SECONDS = 0.2

server = uvicorn.Server(uvicorn.Config(main.app, host="127.0.0.1", port=int(sys.argv[2]), log_level="warning"))


def wait_for_stop():
    sys.stdin.readline()
    server.should_exit = True


threading.Thread(target=wait_for_stop, daemon=True).start()
server.run()
