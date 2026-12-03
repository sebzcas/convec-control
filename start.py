import os
import subprocess
import sys
import time
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent
PYTHON = sys.executable

SERVER_HOST = "127.0.0.1"
SERVER_PORT = 8000
CONTROL_INTERVAL = 2.0

CONTROL_COMMAND = "run_control_loop"


def start_process(name: str, command: list[str]) -> subprocess.Popen:
    print(f"[START] {name}: {' '.join(command)}")

    return subprocess.Popen(
        command,
        cwd=BASE_DIR,
        env=os.environ.copy(),
    )


def stop_process(name: str, process: subprocess.Popen):
    if process.poll() is not None:
        return

    print(f"[STOP] Stopping {name}...")

    process.terminate()

    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        print(f"[WARN] Force killing {name}...")
        process.kill()
        process.wait()

    print(f"[STOP] {name} stopped.")


def main():
    server_process = None
    control_process = None

    try:
        server_process = start_process(
            "Django Server",
            [
                PYTHON, "manage.py", "runserver",
                f"{SERVER_HOST}:{SERVER_PORT}",
                "--noreload",
            ],
        )

        # Wait for the Django Server to start.
        time.sleep(2)

        if server_process.poll() is not None:
            raise RuntimeError("Django Server failed to start")

        control_process = start_process(
            "Control Loop",
            [
                PYTHON, "manage.py",
                CONTROL_COMMAND,
                "--interval", str(CONTROL_INTERVAL),
            ],
        )

        print("\nCloudConvection started.")
        print(f"Server: http://{SERVER_HOST}:{SERVER_PORT}")
        print(f"Control Loop interval: {CONTROL_INTERVAL}s")
        print("Press Ctrl+C to stop all processes.\n")

        while True:
            if server_process.poll() is not None:
                raise RuntimeError("Django Server exited unexpectedly")

            if control_process.poll() is not None:
                raise RuntimeError("Control Loop exited unexpectedly")

            time.sleep(1)

    except KeyboardInterrupt:
        print("\nReceived shutdown signal.")

    except Exception as e:
        print(f"\n[ERROR] {e}")

    finally:
        if control_process is not None:
            stop_process("Control Loop", control_process)

        if server_process is not None:
            stop_process("Django Server", server_process)

        print("CloudConvection stopped.")


if __name__ == "__main__":
    main()
