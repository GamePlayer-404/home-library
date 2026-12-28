"""Dual-protocol (HTTP + HTTPS) portable launcher for 家藏书阁 (Home Library).

Runs HTTP (default 0.0.0.0:8765) and HTTPS (default 0.0.0.0:8766) concurrently
inside a single Python asyncio process with pre-warmed SQLite RAM caches.

Windows / pythonw.exe hardened:
- Redirects `sys.stdout` / `sys.stderr` to `<data_dir>/server.log` when running
  windowless under `pythonw.exe` (prevents `uvicorn` `isatty()` NoneType crash).
- Records startup status and full tracebacks to `<data_dir>/startup.log`.
- Detects an already-running instance on `http_port` and opens the browser
  instead of crashing with address-in-use.
- Gracefully degrades to HTTP-only if the HTTPS port is occupied or cert setup
  fails, so the desktop app always starts.
"""

from __future__ import annotations

import argparse
import asyncio
import atexit
import datetime
import json
import os
import signal
import socket
import subprocess
import sys
import time
import traceback
import urllib.request
import webbrowser
from pathlib import Path
from typing import TextIO

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))


def _early_resolve_data_dir(argv: list[str]) -> Path:
    for idx, arg in enumerate(argv):
        if arg == "--data-dir" and idx + 1 < len(argv):
            return Path(argv[idx + 1]).resolve()
        if arg.startswith("--data-dir="):
            return Path(arg.split("=", 1)[1]).resolve()
    env_dir = os.environ.get("HOME_LIBRARY_DATA_DIR", "").strip()
    if env_dir:
        return Path(env_dir).resolve()
    return (BASE_DIR / "data").resolve()


def _bootstrap_runtime_env(data_dir: Path) -> TextIO | None:
    """Ensure local TEMP fallback and valid stdout/stderr streams under pythonw.exe."""
    data_dir.mkdir(parents=True, exist_ok=True)
    local_tmp = data_dir / "tmp"
    local_tmp.mkdir(parents=True, exist_ok=True)
    if not os.environ.get("TEMP"):
        os.environ["TEMP"] = str(local_tmp)
        os.environ["TMP"] = str(local_tmp)

    log_handle: TextIO | None = None
    if sys.stdout is None or sys.stderr is None:
        log_path = data_dir / "server.log"
        log_handle = open(log_path, "a", encoding="utf-8", errors="replace", buffering=1)
        if sys.stdout is None:
            sys.stdout = log_handle
        if sys.stderr is None:
            sys.stderr = log_handle
    else:
        for stream in (sys.stdout, sys.stderr):
            try:
                if hasattr(stream, "reconfigure"):
                    stream.reconfigure(errors="replace")
            except Exception:
                pass
    return log_handle


def _log_startup(data_dir: Path, message: str) -> None:
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with open(data_dir / "startup.log", "a", encoding="utf-8", errors="replace") as fh:
            fh.write(f"[{ts}] [PID={os.getpid()}] {message}\n")
    except Exception:
        pass


def _is_stream_tty(stream: object) -> bool:
    try:
        return bool(stream is not None and hasattr(stream, "isatty") and stream.isatty())
    except Exception:
        return False


def _probe_local_health(http_port: int, timeout: float = 0.8) -> bool:
    """Check if 家藏书阁 is already serving on localhost (bypassing HTTP_PROXY)."""
    url = f"http://127.0.0.1:{http_port}/api/health"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url, timeout=timeout) as resp:
            if resp.status != 200:
                return False
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
            return isinstance(data, dict) and data.get("status") == "ok"
    except Exception:
        return False


def _can_bind_port(host: str, port: int) -> tuple[bool, str]:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        sock.bind((host, port))
        return True, ""
    except OSError as exc:
        return False, str(exc)
    finally:
        sock.close()


def _write_pid_file(data_dir: Path) -> Path:
    pid_path = data_dir / "server.pid"
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        pid_path.write_text(f"{os.getpid()}\n", encoding="ascii")
    except Exception:
        pass
    return pid_path


def _remove_own_pid_file(data_dir: Path) -> None:
    pid_path = data_dir / "server.pid"
    try:
        if pid_path.is_file():
            content = pid_path.read_text(encoding="ascii", errors="ignore").strip()
            if content == str(os.getpid()):
                pid_path.unlink(missing_ok=True)
    except Exception:
        pass


def _find_server_pids(
    data_dir: Path,
    http_port: int,
    https_port: int,
    *,
    include_cmdline: bool = True,
) -> list[int]:
    """Surgically locate ONLY Home Library Python server PIDs (never self/parent)."""
    my_pid = os.getpid()
    parent_pid = os.getppid()
    excluded = {my_pid, parent_pid}
    pid_file = data_dir / "server.pid"
    saved_pid = 0
    if pid_file.is_file():
        try:
            saved_pid = int(pid_file.read_text(encoding="ascii", errors="ignore").strip())
        except Exception:
            saved_pid = 0

    found: set[int] = set()
    base_dir_str = str(BASE_DIR).replace("'", "''")
    match_cmd_flag = "$true" if include_cmdline else "$false"

    if sys.platform == "win32":
        ps_script = (
            f"$myPid = {my_pid}; "
            f"$parentPid = {parent_pid}; "
            f"$savedPid = {saved_pid}; "
            f"$matchCmdEnabled = {match_cmd_flag}; "
            f"$baseDir = '{base_dir_str}'.ToLower(); "
            f"$portPids = @(Get-NetTCPConnection -LocalPort {http_port},{https_port} -State Listen -ErrorAction SilentlyContinue | Select-Object -ExpandProperty OwningProcess -Unique); "
            "$procs = Get-CimInstance Win32_Process -Filter \"Name='python.exe' OR Name='pythonw.exe'\" -ErrorAction SilentlyContinue; "
            "$targets = @(); "
            "foreach ($p in $procs) { "
            "  $pidVal = [int]$p.ProcessId; "
            "  if ($pidVal -eq $myPid -or $pidVal -eq $parentPid) { continue } "
            "  $cmd = ([string]$p.CommandLine).ToLower(); "
            "  $matchPid = ($savedPid -gt 0 -and $pidVal -eq $savedPid); "
            "  $matchPort = ($portPids -contains $pidVal); "
            "  $matchCmd = ($matchCmdEnabled -and $cmd.Contains('run.py') -and $cmd.Contains($baseDir) -and -not $cmd.Contains('--stop')); "
            "  if ($matchPid -or $matchPort -or $matchCmd) { $targets += $pidVal } "
            "} "
            "$targets | Select-Object -Unique | ConvertTo-Json -Compress"
        )
        try:
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            out = subprocess.check_output(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_script],
                stderr=subprocess.DEVNULL,
                timeout=8.0,
                creationflags=creationflags,
            ).decode("utf-8", errors="replace").strip()
            if out:
                parsed = json.loads(out)
                if isinstance(parsed, int):
                    found.add(parsed)
                elif isinstance(parsed, list):
                    for item in parsed:
                        if isinstance(item, int):
                            found.add(item)
        except Exception:
            if saved_pid > 0 and saved_pid not in excluded:
                found.add(saved_pid)
    else:
        if saved_pid > 0 and saved_pid not in excluded:
            found.add(saved_pid)

    found -= excluded
    return sorted(found)


def stop_server(
    *,
    data_dir: Path,
    http_port: int = 8765,
    https_port: int = 8766,
    wait_seconds: float = 5.0,
    quiet: bool = False,
    include_cmdline: bool = True,
) -> int:
    """Surgically stop any running Home Library server for this installation."""
    pids = _find_server_pids(
        data_dir, http_port, https_port, include_cmdline=include_cmdline
    )
    pid_file = data_dir / "server.pid"

    if not pids:
        pid_file.unlink(missing_ok=True)
        if not quiet:
            print("Home Library server is not running.")
        return 0

    killed: list[int] = []
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    for pid in pids:
        try:
            if sys.platform == "win32":
                subprocess.run(
                    ["taskkill", "/PID", str(pid), "/T", "/F"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=5.0,
                    creationflags=creationflags,
                )
            else:
                os.kill(pid, signal.SIGTERM)
            killed.append(pid)
        except Exception:
            pass

    deadline = time.monotonic() + max(0.5, wait_seconds)
    ports_free = False
    while time.monotonic() < deadline:
        ok_http, _ = _can_bind_port("0.0.0.0", http_port)
        ok_https, _ = _can_bind_port("0.0.0.0", https_port)
        if ok_http and ok_https:
            ports_free = True
            break
        time.sleep(0.2)

    pid_file.unlink(missing_ok=True)
    _log_startup(
        data_dir,
        f"Stopped Home Library server PIDs={killed} ports_released={ports_free}",
    )
    if not quiet:
        if ports_free:
            print(f"Stopped Home Library server (PID: {', '.join(map(str, killed))}). Ports {http_port}/{https_port} released.")
        else:
            print(f"Sent stop signal to PIDs {killed}, waiting for ports {http_port}/{https_port} timed out.")
    return 0 if ports_free else 1


def _handle_early_stop_cli(argv: list[str]) -> int | None:
    """Fast stdlib-only path for `run.py --stop` and `run.py --wait-ready`."""
    if "--stop" not in argv and "--wait-ready" not in argv:
        return None
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--stop", action="store_true")
    parser.add_argument("--wait-ready", action="store_true")
    parser.add_argument("--quiet", action="store_true")
    parser.add_argument("--data-dir", default="")
    parser.add_argument("--http-port", type=int, default=int(os.environ.get("HOME_LIBRARY_HTTP_PORT", "8765")))
    parser.add_argument("--https-port", type=int, default=int(os.environ.get("HOME_LIBRARY_HTTPS_PORT", "8766")))
    args, _ = parser.parse_known_args(argv)
    if args.wait_ready:
        deadline = time.monotonic() + 14.0
        while time.monotonic() < deadline:
            if _probe_local_health(args.http_port, timeout=0.6):
                return 0
            time.sleep(0.25)
        return 1
    target_dir = Path(args.data_dir).resolve() if args.data_dir else _early_resolve_data_dir(argv)
    return stop_server(
        data_dir=target_dir,
        http_port=args.http_port,
        https_port=args.https_port,
        quiet=args.quiet,
    )


if __name__ == "__main__":
    _stop_rc = _handle_early_stop_cli(sys.argv[1:])
    if _stop_rc is not None:
        sys.exit(_stop_rc)


_EARLY_DATA_DIR = _early_resolve_data_dir(sys.argv[1:])
_LOG_STREAM_HANDLE = _bootstrap_runtime_env(_EARLY_DATA_DIR)
_log_startup(
    _EARLY_DATA_DIR,
    f"Bootstrap: exe={sys.executable} cwd={os.getcwd()} argv={sys.argv[1:]}",
)

try:
    import uvicorn  # noqa: E402

    from backend import config, integrations  # noqa: E402
    from backend.app import create_app  # noqa: E402
except BaseException as _imp_exc:
    _tb = traceback.format_exc()
    _log_startup(_EARLY_DATA_DIR, f"FATAL import error: {_imp_exc}\n{_tb}")
    try:
        print(f"[错误] 依赖导入失败: {_imp_exc}", file=sys.stderr)
        print(f"详细日志: {_EARLY_DATA_DIR / 'startup.log'}", file=sys.stderr)
    except Exception:
        pass
    raise


async def _open_browser_when_ready(http_port: int, data_dir: Path) -> None:
    url = f"http://127.0.0.1:{http_port}"
    for _ in range(75):
        if await asyncio.to_thread(_probe_local_health, http_port, 0.5):
            break
        await asyncio.sleep(0.2)
    try:
        webbrowser.open(url)
        _log_startup(data_dir, f"Opened browser: {url}")
    except Exception as exc:
        _log_startup(data_dir, f"Failed to open browser ({url}): {exc}")


async def _serve_dual(
    *,
    host: str,
    http_port: int,
    https_port: int,
    data_dir: Path,
    enable_https: bool,
    open_browser: bool,
) -> None:
    if _probe_local_health(http_port):
        url = f"http://127.0.0.1:{http_port}"
        print(f"检测到 {config.APP_NAME} 已在 {url} 运行，直接打开浏览器。")
        _log_startup(data_dir, f"Already running on {url}; skipped duplicate bind.")
        if open_browser:
            try:
                webbrowser.open(url)
            except Exception:
                pass
        return

    http_ok, http_err = _can_bind_port(host, http_port)
    if not http_ok:
        raise RuntimeError(
            f"HTTP 端口 {http_port} 已被其他程序占用 ({http_err})。"
            f"请关闭占用该端口的程序，或使用 --http-port 指定其他端口。"
        )

    lan_ip = integrations.get_lan_ip()
    certs_dir = data_dir / "certs"
    certs_dir.mkdir(parents=True, exist_ok=True)

    cert_info = None
    https_active = False
    if enable_https:
        https_ok, https_err = _can_bind_port(host, https_port)
        if not https_ok:
            warn = f"[警告] HTTPS 端口 {https_port} 已被占用 ({https_err})，自动降级为仅启动 HTTP 服务。"
            print(warn)
            _log_startup(data_dir, warn)
        else:
            try:
                cert_info = integrations.ensure_local_certs(certs_dir, lan_ip)
                if (
                    cert_info
                    and Path(cert_info["server_cert"]).exists()
                    and Path(cert_info["server_key"]).exists()
                ):
                    https_active = True
            except Exception as exc:
                warn = f"[警告] 本地 HTTPS 证书初始化失败，自动降级为仅启动 HTTP 服务: {exc}"
                print(warn)
                _log_startup(data_dir, warn)
                https_active = False

    app = create_app(
        data_dir=data_dir,
        http_port=http_port,
        https_port=https_port,
        https_enabled=https_active,
    )

    use_colors = _is_stream_tty(sys.stderr)

    http_config = uvicorn.Config(
        app=app,
        host=host,
        port=http_port,
        log_level="info",
        lifespan="on",
        access_log=False,
        use_colors=use_colors,
    )
    http_server = uvicorn.Server(http_config)
    http_server.install_signal_handlers = lambda: None  # type: ignore[method-assign]

    servers = [http_server]
    https_server: uvicorn.Server | None = None

    if https_active and cert_info is not None:
        https_config = uvicorn.Config(
            app=app,
            host=host,
            port=https_port,
            ssl_certfile=str(cert_info["server_cert"]),
            ssl_keyfile=str(cert_info["server_key"]),
            log_level="info",
            lifespan="off",
            access_log=False,
            use_colors=use_colors,
        )
        https_server = uvicorn.Server(https_config)
        https_server.install_signal_handlers = lambda: None  # type: ignore[method-assign]
        servers.append(https_server)

    def _request_shutdown(*_args) -> None:
        for srv in servers:
            srv.should_exit = True

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _request_shutdown)
        except Exception:
            pass

    print("=" * 60)
    print(f"  {config.APP_NAME} v{config.APP_VERSION} 已启动")
    print("-" * 60)
    print(f"  电脑本机访问   : http://127.0.0.1:{http_port}")
    print(f"  局域网电脑访问 : http://{lan_ip}:{http_port}")
    if https_active:
        print(f"  手机实时扫码   : https://{lan_ip}:{https_port}/mobile")
        print(f"  手机免证书拍照 : http://{lan_ip}:{http_port}/mobile")
    else:
        print(f"  手机拍照扫码   : http://{lan_ip}:{http_port}/mobile")
    print(f"  数据存储目录   : {data_dir}")
    print("  按 Ctrl+C 安全停止服务并刷新数据库缓存")
    print("=" * 60)
    sys.stdout.flush()

    _log_startup(
        data_dir,
        f"Starting servers: http={host}:{http_port} https_active={https_active} "
        f"https_port={https_port} lan_ip={lan_ip} python={sys.executable}",
    )

    async def _run_https_safely(srv: uvicorn.Server) -> None:
        try:
            await srv.serve()
        except BaseException as exc:
            if isinstance(exc, asyncio.CancelledError):
                raise
            app.state.https_enabled = False
            msg = f"[警告] HTTPS 服务运行异常，已保持 HTTP 服务继续运行: {exc}"
            print(msg, file=sys.stderr)
            _log_startup(data_dir, msg)

    tasks: list[asyncio.Task] = [asyncio.create_task(http_server.serve())]
    if https_server is not None:
        tasks.append(asyncio.create_task(_run_https_safely(https_server)))
    if open_browser:
        tasks.append(asyncio.create_task(_open_browser_when_ready(http_port, data_dir)))

    _write_pid_file(data_dir)
    atexit.register(_remove_own_pid_file, data_dir)
    try:
        await asyncio.gather(*tasks)
    except asyncio.CancelledError:
        _request_shutdown()
        raise
    finally:
        _remove_own_pid_file(data_dir)


def main() -> None:
    parser = argparse.ArgumentParser(description="家藏书阁 (Home Library) 服务启动器")
    parser.add_argument("--host", default=config.HTTP_HOST, help="监听地址 (默认 0.0.0.0)")
    parser.add_argument("--http-port", type=int, default=config.HTTP_PORT, help="HTTP 端口 (默认 8765)")
    parser.add_argument("--https-port", type=int, default=config.HTTPS_PORT, help="HTTPS 端口 (默认 8766)")
    parser.add_argument("--data-dir", default="", help="可选数据目录路径 (默认 ./data)")
    parser.add_argument("--no-https", action="store_true", help="禁用局域网 HTTPS 端口")
    parser.add_argument("--open-browser", action="store_true", help="启动后自动打开浏览器")
    args = parser.parse_args()

    if args.data_dir:
        data_dir = Path(args.data_dir).resolve()
        os.environ["HOME_LIBRARY_DATA_DIR"] = str(data_dir)
    else:
        data_dir = config.get_data_dir()

    open_browser_flag = args.open_browser and os.environ.get("HOME_LIBRARY_NO_BROWSER", "").strip() not in ("1", "true", "TRUE")

    try:
        asyncio.run(
            _serve_dual(
                host=args.host,
                http_port=args.http_port,
                https_port=args.https_port,
                data_dir=data_dir,
                enable_https=not args.no_https,
                open_browser=open_browser_flag,
            )
        )
    except KeyboardInterrupt:
        print("\n[家藏书阁] 服务已安全停止。")
        _log_startup(data_dir, "Stopped cleanly via KeyboardInterrupt.")
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 1
        if code != 0:
            _log_startup(data_dir, f"Startup exited with SystemExit({exc.code})\n{traceback.format_exc()}")
        raise
    except Exception as exc:
        tb = traceback.format_exc()
        _log_startup(data_dir, f"FATAL startup error: {exc}\n{tb}")
        print(f"\n[错误] 启动失败: {exc}", file=sys.stderr)
        print(f"详细信息已写入日志: {data_dir / 'startup.log'}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
