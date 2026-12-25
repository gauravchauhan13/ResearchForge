"""Launch the local API and web UI together. Research MCP runs inside the API."""
import os
from pathlib import Path
import socket
import subprocess
import sys
import time

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parent
WEB = ROOT / "apps" / "web"
NEXT = ["node", "node_modules/next/dist/bin/next"]


def main():
    # Never load the linked deployment's .env.local or send API secrets to Next.
    web_env = {k: v for k, v in os.environ.items()
               if not k.startswith("RESEARCH_LLM_") and k not in {"DATABASE_URL", "POSTGRES_URL"}}
    api_env = os.environ.copy()
    for key, value in dotenv_values(ROOT / ".env", interpolate=False, encoding="utf-8-sig").items():
        if key in {"RESEARCH_LLM_URL", "RESEARCH_LLM_MODEL", "RESEARCH_LLM_KEY"} and value:
            api_env.setdefault(key, value)
    if not api_env.get("RESEARCH_LLM_KEY") and api_env.get("RESEARCH_LLM_URL", "").startswith(
            "https://generativelanguage.googleapis.com/"):
        print("Gemini requires RESEARCH_LLM_KEY in the root .env. Restart after saving.", flush=True)

    for port in (8000, 3000):
        with socket.socket() as probe:
            try:
                probe.bind(("127.0.0.1", port))
            except OSError:
                sys.exit(f"Port {port} is in use. Stop the existing service and retry.")

    if not (WEB / ".next" / "BUILD_ID").exists():
        subprocess.run([*NEXT, "build", "--webpack"], cwd=WEB, env=web_env, check=True)
    processes = []
    try:
        api = subprocess.Popen([sys.executable, "-m", "uvicorn", "apps.api.main:app",
                                "--host", "127.0.0.1", "--port", "8000", "--no-access-log"],
                               cwd=ROOT, env=api_env)
        processes.append(api)
        for _ in range(150):
            if api.poll() is not None:
                sys.exit("API startup failed.")
            try:
                with socket.create_connection(("127.0.0.1", 8000), timeout=1):
                    break
            except OSError:
                time.sleep(0.2)
        else:
            sys.exit("API startup timed out.")
        processes.append(subprocess.Popen([*NEXT, "start", "-H", "127.0.0.1", "-p", "3000"],
                                          cwd=WEB, env=web_env))
        while all(process.poll() is None for process in processes):
            time.sleep(0.5)
        sys.exit("A service stopped. See the startup output above.")
    except KeyboardInterrupt:
        pass
    finally:
        for process in reversed(processes):
            if process.poll() is None:
                process.terminate()
            process.wait()


if __name__ == "__main__":
    main()
