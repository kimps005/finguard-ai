"""Start the local FinGuard development stack with one command.

    .venv\\Scripts\\python.exe scripts/dev.py          (Windows)
    ./.venv/bin/python scripts/dev.py                 (Linux, macOS)

Steps: load .env -> start db/redis in Docker on loopback -> apply migrations ->
sync stock_master when empty -> run FastAPI (auto-reload), Next.js dev and the bot worker together.
Ctrl+C stops them all; db/redis keep running for the next start.
"""

import argparse
import os
from pathlib import Path
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
FRONTEND = ROOT / "frontend"
MIN_INTERNAL_TOKEN_LENGTH = 32
COMPOSE = ["docker", "compose", "-f", "docker-compose.yml", "-f", "docker-compose.dev.yml"]


def parse_env_file(path: Path) -> dict[str, str]:
    """Read KEY=VALUE lines. Comments, blank lines and malformed lines are ignored."""
    values = {}
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip().removeprefix("export ").strip()
        if not key.isidentifier():
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        values[key] = value
    return values


def build_env(file_values: dict[str, str], base: dict[str, str]) -> dict[str, str]:
    """Variables already set in the shell win over .env, like docker compose."""
    env = {**file_values, **base}
    for pg, postgres in (("PGDATABASE", "POSTGRES_DB"), ("PGUSER", "POSTGRES_USER"),
                         ("PGPASSWORD", "POSTGRES_PASSWORD")):
        if not env.get(pg) and env.get(postgres):
            env[pg] = env[postgres]
    env.setdefault("PGHOST", "127.0.0.1")
    env.setdefault("PGPORT", "55432")
    env.setdefault("PGCONNECT_TIMEOUT", "5")
    env.setdefault("REDIS_URL", "redis://127.0.0.1:56379/0")
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def ensure_internal_token(env: dict[str, str]) -> str | None:
    """Create a per-run BACKEND_INTERNAL_TOKEN when unset; return an error text if too short."""
    token = env.get("BACKEND_INTERNAL_TOKEN", "").strip()
    if not token:
        env["BACKEND_INTERNAL_TOKEN"] = secrets.token_urlsafe(32)
        return None
    if len(token) < MIN_INTERNAL_TOKEN_LENGTH:
        return (f"BACKEND_INTERNAL_TOKEN은 {MIN_INTERNAL_TOKEN_LENGTH}자 이상이어야 합니다. "
                "비워 두면 실행마다 자동 생성합니다. 직접 만들려면: "
                'python -c "import secrets; print(secrets.token_urlsafe(32))"')
    return None


def port_in_use(port: int) -> bool:
    with socket.socket() as sock:
        return sock.connect_ex(("127.0.0.1", port)) == 0


def step(message: str) -> None:
    print(f"\n==> {message}", flush=True)


def run(cmd: list[str], env: dict[str, str], cwd: Path = ROOT) -> int:
    return subprocess.run(cmd, cwd=cwd, env=env).returncode


def needs_npm_install() -> bool:
    marker = FRONTEND / "node_modules" / ".package-lock.json"
    lock = FRONTEND / "package-lock.json"
    return not marker.exists() or lock.stat().st_mtime > marker.stat().st_mtime


def stream(name: str, proc: subprocess.Popen) -> None:
    for line in proc.stdout:
        sys.stdout.write(f"[{name}] {line}")
        sys.stdout.flush()


def stop(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    if os.name == "nt":
        # npm.cmd and uvicorn --reload both spawn children; kill the whole tree.
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        os.killpg(proc.pid, signal.SIGTERM)
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()


def source_snapshot(root: Path) -> dict[Path, int]:
    """Modification times of the backend's Python sources; any difference means restart."""
    snapshot = {}
    for path in root.rglob("*.py"):
        if "__pycache__" in path.parts:
            continue
        try:
            snapshot[path] = path.stat().st_mtime_ns
        except FileNotFoundError:  # Deleted between listing and stat.
            continue
    return snapshot


def spawn(name: str, cmd: list[str], env: dict[str, str], cwd: Path) -> subprocess.Popen:
    options = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" \
        else {"start_new_session": True}
    proc = subprocess.Popen(cmd, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, encoding="utf-8", errors="replace", bufsize=1, **options)
    threading.Thread(target=stream, args=(name, proc), daemon=True).start()
    return proc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the FinGuard dev stack.")
    parser.add_argument("--api-port", type=int, default=8000)
    parser.add_argument("--web-port", type=int, default=3000)
    parser.add_argument("--no-infra", action="store_true", help="skip starting db/redis in Docker")
    parser.add_argument("--sync", action="store_true", help="refresh stock_master even if populated")
    parser.add_argument("--no-reload", action="store_true", help="disable backend auto-reload")
    parser.add_argument("--api-only", action="store_true", help="run only the FastAPI server")
    args = parser.parse_args(argv)
    # Child output is UTF-8; a cp949 Windows console must not crash the log relay.
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    env_file = ROOT / ".env"
    if not env_file.exists():
        print("Missing .env. Copy .env.example to .env and fill in the keys.", file=sys.stderr)
        return 2
    env = build_env(parse_env_file(env_file), dict(os.environ))
    token_was_missing = not env.get("BACKEND_INTERNAL_TOKEN", "").strip()
    token_error = ensure_internal_token(env)
    if token_error:
        print(token_error, file=sys.stderr)
        return 2
    if token_was_missing:
        print("BACKEND_INTERNAL_TOKEN이 없어 이번 실행용 토큰을 만들었습니다 (실행마다 새로 만들어집니다).")
    env["BACKEND_INTERNAL_URL"] = f"http://127.0.0.1:{args.api_port}"
    if ".venv" not in Path(sys.executable).parts:
        print(f"warning: not running from .venv ({sys.executable})", file=sys.stderr)

    busy = [p for p in (args.api_port, None if args.api_only else args.web_port) if p and port_in_use(p)]
    if busy:
        print(f"Port {', '.join(map(str, busy))} is already in use. Stop that process "
              "(e.g. `docker compose stop frontend`) or pass --api-port/--web-port.", file=sys.stderr)
        return 2

    if not args.no_infra:
        step("Starting db and redis")
        if run([*COMPOSE, "up", "-d", "--wait", "db", "redis"], env):
            return 1

    step("Applying migrations")
    if run([sys.executable, "-m", "backend.dart_etl", "--migrate"], env):
        return 1

    if env.get("DART_API_KEY") and env.get("FSC_SERVICE_KEY"):
        populated = run([sys.executable, "-m", "backend.sync_stock_master", "--check-populated"], env) == 0
        if args.sync or not populated:
            step("Syncing stock_master")
            if run([sys.executable, "-m", "backend.sync_stock_master"], env):
                print("warning: stock_master sync failed; continuing", file=sys.stderr)
    else:
        print("warning: DART_API_KEY and FSC_SERVICE_KEY are needed to sync stock_master", file=sys.stderr)

    npm = shutil.which("npm")
    if not args.api_only:
        if not npm:
            print("npm not found. Install Node.js 22.18+.", file=sys.stderr)
            return 2
        if needs_npm_install():
            step("Installing frontend dependencies")
            if run([npm, "ci"], env, FRONTEND):
                return 1

    step(f"API http://127.0.0.1:{args.api_port}" +
         ("" if args.api_only else f"   Web http://127.0.0.1:{args.web_port}") + "   (Ctrl+C to stop)")
    # This runner restarts the API itself. Uvicorn's --reload restarts its worker with
    # CTRL_C_EVENT on Windows, which reaches every process on the console and stopped
    # this runner, and with it the web server, on the first backend edit.
    api_cmd = [sys.executable, "-m", "backend.server", "--port", str(args.api_port)]
    backend = ROOT / "backend"
    watched = None if args.no_reload else source_snapshot(backend)
    procs = [spawn("api", api_cmd, env, ROOT)]
    if not args.api_only:
        procs.append(spawn("web", [npm, "run", "dev", "--", "--hostname", "127.0.0.1",
                                   "--port", str(args.web_port)], env, FRONTEND))
    # The bot worker idles until its switch is on. If it stops, the site keeps running and says so on the bot screen.
    helpers = [] if args.api_only else [spawn("bot", [sys.executable, "scripts/bot_worker.py"], env, ROOT)]

    exit_code = 0
    api_reported = False
    try:
        # With reload on, a crashed API (e.g. a syntax error) waits for the next edit.
        while all(p.poll() is None for p in (procs[1:] if watched is not None else procs)):
            try:
                procs[0].wait(timeout=0.5)
            except subprocess.TimeoutExpired:
                pass
            if watched is None:
                continue
            if procs[0].poll() is not None and not api_reported:
                print(f"\n[api] exited with code {procs[0].returncode}; waiting for a backend change",
                      file=sys.stderr, flush=True)
                api_reported = True
            current = source_snapshot(backend)
            if current != watched:
                time.sleep(0.3)  # Let editors finish multi-step saves.
                watched = source_snapshot(backend)
                step("Backend changed; restarting API")
                stop(procs[0])
                procs[0] = spawn("api", api_cmd, env, ROOT)
                api_reported = False
        exited = next(p for p in procs if p.poll() is not None)
        exit_code = exited.returncode or 1
        print(f"\nA server exited with code {exited.returncode}; stopping the rest.", file=sys.stderr)
    except KeyboardInterrupt:
        print("\nStopping...", flush=True)
    finally:
        for proc in [*procs, *helpers]:
            stop(proc)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
