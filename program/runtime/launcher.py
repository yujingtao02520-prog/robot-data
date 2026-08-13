"""统一启动器守护进程。

监管 upload-daemon 与 gui 子进程的生命周期，并通过 UDS JSON-line 与各
client 通信。launcher 本身不做任何业务（不碰 rsync、台账、UI）。

职责：
- 单例：fcntl 文件锁 + socket probe（见 :class:`LauncherInstanceLock`）；
- 接受 client 连接，每连接一个读线程，按消息类型路由/中继；
- :class:`ModuleSupervisor` 负责子进程的 spawn / poll / 退避重启 / 杀进程组；
- 看门狗线程：心跳超时清理、模块退避重启触发；
- 向 gui 提供 ``module_status``。

模块（upload-daemon 等）的实际 spawn 在后续步骤接入；阶段 4 先把通信骨架
与监管类做完整并可独立验证（不强制启动真模块）。
"""
from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from program.runtime.ipc import (
    bind_server,
    close_socket,
    new_msg_id,
    probe,
    recv_messages,
    send_ack,
    send_message,
    socket_path,
)

try:
    import fcntl
except ImportError:  # pragma: no cover - 非 POSIX
    fcntl = None


MODULE_UPLOAD = "upload"
MODULE_GUI = "gui"

# 退避重启策略
MAX_RESTARTS_PER_WINDOW = 5
RESTART_WINDOW_SEC = 300.0
RESTART_BASE_DELAY = 2.0
RESTART_MAX_DELAY = 30.0

# 心跳
HEARTBEAT_TIMEOUT_SEC = 15.0
WATCHDOG_INTERVAL_SEC = 1.0


# --------------------------------------------------------------------------- #
# 单例锁
# --------------------------------------------------------------------------- #
class LauncherInstanceLock:
    """launcher 单例锁，照搬 :class:`UploadInstanceLock` 的 fcntl 模式。"""

    def __init__(self, path: Path | None = None) -> None:
        runtime = os.environ.get("XDG_RUNTIME_DIR") or "/tmp"
        uid = os.getuid() if hasattr(os, "getuid") else 1000
        self.path = Path(path) if path else Path(runtime) / f"camera_dataset_launcher_{uid}.lock"
        self._stream: Any = None

    def acquire(self) -> bool:
        if fcntl is None:
            return True
        self.path.parent.mkdir(parents=True, exist_ok=True)
        stream = self.path.open("w", encoding="utf-8")
        try:
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            stream.close()
            return False
        self._stream = stream
        return True

    def release(self) -> None:
        stream, self._stream = self._stream, None
        if stream is None:
            return
        if fcntl is not None:
            try:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
        stream.close()


# --------------------------------------------------------------------------- #
# 模块监管
# --------------------------------------------------------------------------- #
class ModuleSupervisor:
    """单个子进程模块的 spawn / poll / 退避重启。"""

    def __init__(
        self,
        name: str,
        argv: list[str],
        on_status: Callable[["ModuleSupervisor"], None],
        *,
        auto_restart: bool = True,
    ) -> None:
        self.name = name
        self.argv = argv
        self._on_status = on_status
        self.auto_restart = auto_restart
        self.proc: subprocess.Popen | None = None
        self.generation: str | None = None
        self.status: str = "stopped"  # starting/running/stopped/crashed
        self.last_error: str = ""
        self.restart_count: int = 0
        self.first_crash_ts: float = 0.0
        self.started_at: float = 0.0
        self.last_exit_code: int | None = None
        self._restart_at: float = 0.0
        self._lock = threading.Lock()

    def start(self) -> None:
        with self._lock:
            try:
                self.proc = subprocess.Popen(self.argv, start_new_session=True)
            except OSError as exc:
                self.status = "crashed"
                self.last_error = f"启动失败：{exc}"
                self.proc = None
            else:
                self.generation = uuid.uuid4().hex[:8]
                self.status = "running"
                self.started_at = time.time()
                self.last_error = ""
        self._on_status(self)

    def poll(self) -> bool:
        """返回 True 表示仍在运行；False 表示已退出（并更新状态/安排重启）。"""
        with self._lock:
            proc = self.proc
            if proc is None:
                # 处于 starting（等待退避）时，看门狗会触发 start
                return False
            rc = proc.poll()
            if rc is None:
                return True
            self.last_exit_code = rc
            self._schedule_restart_or_stop(rc)
            return False

    def _schedule_restart_or_stop(self, rc: int) -> None:
        """退出后决定：gui 不自动重启；其余按窗口内次数退避。"""
        now = time.time()
        if not self.auto_restart:
            self.status = "stopped"
            self.proc = None
            self.last_error = f"已退出（code={rc}）"
            return
        if now - self.first_crash_ts > RESTART_WINDOW_SEC:
            self.first_crash_ts = now
            self.restart_count = 0
        if self.restart_count >= MAX_RESTARTS_PER_WINDOW:
            self.status = "crashed"
            self.last_error = (
                f"{int(RESTART_WINDOW_SEC)}s 内崩溃 {self.restart_count} 次，停止自动重启"
            )
            self.proc = None
            return
        self.restart_count += 1
        delay = min(RESTART_BASE_DELAY * (2 ** (self.restart_count - 1)), RESTART_MAX_DELAY)
        self.status = "starting"
        self.last_error = f"退出 code={rc}，{delay:.0f}s 后重启（第 {self.restart_count} 次）"
        self._restart_at = now + delay
        self.proc = None

    def tick(self) -> None:
        """看门狗周期调用：触发到期重启。"""
        with self._lock:
            if self.status == "starting" and time.time() >= self._restart_at:
                pass  # 落到 start()，但 start 会再抢锁
            else:
                return
        self.start()

    def restart(self) -> None:
        """外部请求立即重启（restart_module 命令）。"""
        self.kill()
        with self._lock:
            self.proc = None
            self.status = "starting"
            self._restart_at = time.time()
        self.tick()

    def kill(self) -> None:
        with self._lock:
            proc = self.proc
        if proc is None:
            return
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        except (OSError, ProcessLookupError):
            pass

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "name": self.name,
                "status": self.status,
                "pid": self.proc.pid if self.proc else None,
                "generation": self.generation,
                "restart_count": self.restart_count,
                "last_error": self.last_error,
                "uptime_sec": round(time.time() - self.started_at, 1) if self.started_at else 0,
            }


# --------------------------------------------------------------------------- #
# Server
# --------------------------------------------------------------------------- #
class LauncherServer:
    """accept 循环 + client 路由中继 + 看门狗。"""

    def __init__(
        self,
        sock: socket.socket,
        modules: dict[str, ModuleSupervisor] | None = None,
    ) -> None:
        self._sock = sock
        self._modules = modules or {}
        self._lock = threading.RLock()
        self._clients: dict[socket.socket, dict[str, Any]] = {}
        self._stop = threading.Event()

    def run(self) -> None:
        watchdog = threading.Thread(target=self._watchdog, daemon=True)
        watchdog.start()
        self._sock.settimeout(0.5)
        try:
            while not self._stop.is_set():
                try:
                    conn, _ = self._sock.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break
                threading.Thread(target=self._handle_client, args=(conn,), daemon=True).start()
        finally:
            self._shutdown_clients()

    def stop(self) -> None:
        self._stop.set()

    # ---- client 处理 ----
    def _handle_client(self, conn: socket.socket) -> None:
        role = "unknown"
        try:
            for msg in recv_messages(conn):
                role = self._dispatch(conn, msg, role)
        except OSError:
            pass
        finally:
            self._unregister(conn)
            close_socket(conn)

    def _register(self, conn: socket.socket, role: str, pid: int | None) -> None:
        with self._lock:
            self._clients[conn] = {
                "role": role,
                "pid": pid,
                "last_hb": time.time(),
            }

    def _unregister(self, conn: socket.socket) -> None:
        with self._lock:
            self._clients.pop(conn, None)

    def _dispatch(self, conn: socket.socket, msg: dict[str, Any], role: str) -> str:
        typ = msg.get("type", "")
        data = msg.get("data") or {}
        msg_id = msg.get("msg_id")
        if typ == "hello":
            role = data.get("client", msg.get("from", "unknown"))
            self._register(conn, role, data.get("pid"))
            self._send(conn, "welcome", {"modules": self._module_snapshots(), "launcher_pid": os.getpid()}, in_reply_to=msg_id)
            return role
        if typ == "ping":
            self._send(conn, "pong", {}, in_reply_to=msg_id)
            return role
        if typ == "heartbeat":
            with self._lock:
                info = self._clients.get(conn)
                if info is not None:
                    info["last_hb"] = time.time()
                    info["role"] = data.get("from", info["role"])
            return role
        if typ == "module_status_query":
            self._send(conn, "module_status", {"modules": self._module_snapshots(), "launcher_pid": os.getpid()}, in_reply_to=msg_id)
            return role
        if typ == "restart_module":
            name = data.get("module")
            ok = self._restart_module(name)
            send_ack(conn, "launcher", msg_id or "", ok=ok, error=None if ok else f"未知模块：{name}")
            return role
        if typ == "shutdown_launcher":
            self.stop()
            return role
        # 其余（upload.* 等）与 ack：按角色中继
        if "." in typ or typ == "ack":
            self._relay(conn, msg, role)
        return role

    def _relay(self, from_conn: socket.socket, msg: dict[str, Any], from_role: str) -> None:
        typ = msg.get("type", "")
        with self._lock:
            if typ == "ack" or typ.startswith("upload.") or typ.startswith("scheduler."):
                if from_role == MODULE_GUI:
                    targets = [c for c, r in self._clients.items() if r["role"] == MODULE_UPLOAD]
                else:
                    targets = [c for c, r in self._clients.items() if r["role"] == MODULE_GUI]
            else:
                targets = [c for c in self._clients if c is not from_conn]
        line = (json.dumps(msg, ensure_ascii=False) + "\n").encode("utf-8")
        dead: list[socket.socket] = []
        for target in targets:
            try:
                target.sendall(line)
            except OSError:
                dead.append(target)
        if dead:
            with self._lock:
                for target in dead:
                    self._clients.pop(target, None)

    # ---- 看门狗 ----
    def _watchdog(self) -> None:
        while not self._stop.wait(WATCHDOG_INTERVAL_SEC):
            now = time.time()
            # 模块退避重启触发
            for sup in list(self._modules.values()):
                sup.poll()
                if sup.status == "starting":
                    sup.tick()
            # 心跳超时清理
            with self._lock:
                stale = [c for c, r in self._clients.items() if now - r["last_hb"] > HEARTBEAT_TIMEOUT_SEC]
            for c in stale:
                try:
                    c.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

    # ---- 辅助 ----
    def _send(self, conn: socket.socket, typ: str, data: dict[str, Any], *, in_reply_to: str | None) -> None:
        try:
            send_message(conn, typ, "launcher", data, in_reply_to=in_reply_to)
        except OSError:
            self._unregister(conn)

    def _module_snapshots(self) -> list[dict[str, Any]]:
        return [sup.snapshot() for sup in self._modules.values()]

    def _restart_module(self, name: str | None) -> bool:
        if not name:
            return False
        sup = self._modules.get(name)
        if sup is None:
            return False
        sup.restart()
        return True

    def _shutdown_clients(self) -> None:
        with self._lock:
            clients = list(self._clients.keys())
            self._clients.clear()
        for conn in clients:
            close_socket(conn)


# --------------------------------------------------------------------------- #
# 入口
# --------------------------------------------------------------------------- #
def run_launcher(
    *,
    module_specs: list[tuple[str, list[str], bool]] | None = None,
    path: Path | None = None,
) -> int:
    """启动 launcher 守护进程。返回 0 表示被请求停止/异常退出。

    ``module_specs`` 为 ``(name, argv, auto_restart)`` 列表；阶段 4 默认为空
    （不 spawn 真模块），由 Step 5 接入 upload-daemon。
    """
    lock = LauncherInstanceLock()
    if not lock.acquire():
        # 已有实例在跑（ensure_launcher 应已 probe 到它；这里 defensively 退出）
        return 0
    sock = bind_server(path)
    modules: dict[str, ModuleSupervisor] = {}

    if module_specs is None:
        sock_path = path or socket_path()
        module_specs = [(
            MODULE_UPLOAD,
            [sys.executable, "-m", "program", "upload-daemon", "--socket", str(sock_path)],
            True,
        )]

    # module_status 变化由 client 主动 query 获取（见 module_status_query）。
    for name, argv, auto_restart in module_specs:
        modules[name] = ModuleSupervisor(name, argv, on_status=lambda s: None, auto_restart=auto_restart)
        modules[name].start()

    server = LauncherServer(sock, modules)

    def _on_signal(signum: int, _frame: Any) -> None:
        server.stop()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _on_signal)
        except (ValueError, OSError):
            pass

    try:
        server.run()
    finally:
        for sup in modules.values():
            sup.kill()
        close_socket(sock)
        try:
            (path or socket_path()).unlink()
        except OSError:
            pass
        lock.release()
    return 0


def probe_socket(path: Path | None = None, *, timeout: float = 0.3) -> bool:
    """探测 launcher 是否在监听。"""
    return probe(path, timeout=timeout)


def ensure_launcher(
    *,
    timeout: float = 8.0,
    path: Path | None = None,
    python_executable: str | None = None,
) -> bool:
    """确保 launcher 在跑：先 probe，不可达则 detached 拉起并轮询。

    供 GUI 启动时调用。返回是否在 ``timeout`` 内连上。失败不抛，调用方进降级模式。
    """
    if probe_socket(path):
        return True
    executable = python_executable or sys.executable
    argv = [executable, "-m", "program", "launcher"]
    project_root = Path(__file__).resolve().parents[2]  # program/runtime/launcher.py → 仓库根
    try:
        subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            cwd=str(project_root),
        )
    except OSError:
        return False
    deadline = time.time() + timeout
    while time.time() < deadline:
        if probe_socket(path):
            return True
        time.sleep(0.2)
    return probe_socket(path)
