"""Unix domain socket + JSON-line 进程间通信基础。

一条消息 = 一行 UTF-8 JSON，以 ``\\n`` 分隔。信封字段::

    {"v": 1, "type": "<msg-type>", "from": "gui|upload|launcher",
     "msg_id": "<hex>",            # 请求/事件标识，便于 ack 关联与日志
     "in_reply_to": "<hex>|省略",  # 应答消息指向的请求 msg_id
     "ts": "<iso8601 utc>", "data": {...}}

设计要点：
- launcher 作唯一 server，upload-daemon 与 gui 都作 client，星型拓扑；
  upload↔gui 的事件由 launcher 中继。
- 事件载荷尽量是“整条快照”（如 ``upload.task_updated`` 带整条 task snapshot），
  丢失单条可由下一条或下次 ``query_state`` 自愈。
- 命令带 ``msg_id``，接收方回 ack（``in_reply_to`` 指向该 msg_id）。
"""
from __future__ import annotations

import json
import os
import socket
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

PROTOCOL_VERSION = 1
DEFAULT_TIMEOUT = 5.0
READ_CHUNK = 65536


# --------------------------------------------------------------------------- #
# Socket 路径
# --------------------------------------------------------------------------- #
def socket_path() -> Path:
    """launcher 监听的 UDS 路径，与 UploadInstanceLock/ssh_control_path 同目录约定。"""
    runtime = os.environ.get("XDG_RUNTIME_DIR") or "/tmp"
    uid = os.getuid() if hasattr(os, "getuid") else 1000
    return Path(runtime) / f"camera_dataset_launcher_{uid}.sock"


# --------------------------------------------------------------------------- #
# 信封
# --------------------------------------------------------------------------- #
def new_msg_id() -> str:
    return uuid.uuid4().hex


def make_envelope(
    type_: str,
    source: str,
    data: dict[str, Any] | None = None,
    *,
    msg_id: str | None = None,
    in_reply_to: str | None = None,
) -> dict[str, Any]:
    env: dict[str, Any] = {
        "v": PROTOCOL_VERSION,
        "type": type_,
        "from": source,
        "ts": datetime.now(timezone.utc).isoformat(),
        "data": data or {},
    }
    if msg_id is not None:
        env["msg_id"] = msg_id
    if in_reply_to is not None:
        env["in_reply_to"] = in_reply_to
    return env


def is_envelope(obj: Any) -> bool:
    return isinstance(obj, dict) and obj.get("v") == PROTOCOL_VERSION and "type" in obj


# --------------------------------------------------------------------------- #
# 发送 / 接收
# --------------------------------------------------------------------------- #
def send_message(
    sock: socket.socket,
    type_: str,
    source: str,
    data: dict[str, Any] | None = None,
    *,
    msg_id: str | None = None,
    in_reply_to: str | None = None,
) -> str:
    """序列化一条消息并以 ``\\n`` 结尾发送。

    返回该消息的 ``msg_id``：请求（无 ``in_reply_to``）自动生成一个，便于等 ack；
    应答消息若未显式传 ``msg_id`` 则不带（仅靠 ``in_reply_to`` 关联）。
    """
    if msg_id is None and in_reply_to is None:
        msg_id = new_msg_id()
    env = make_envelope(type_, source, data, msg_id=msg_id, in_reply_to=in_reply_to)
    line = (json.dumps(env, ensure_ascii=False) + "\n").encode("utf-8")
    sock.sendall(line)
    return env.get("msg_id") or ""


def recv_messages(sock: socket.socket) -> Iterator[dict[str, Any]]:
    """阻塞迭代入站消息，按 ``\\n`` 切分，自动处理半包与坏行。

    对端正常关闭或出错时迭代结束。半行残留（无结尾 ``\\n``）会被丢弃。
    """
    buffer = bytearray()
    while True:
        try:
            chunk = sock.recv(READ_CHUNK)
        except OSError:
            break
        if not chunk:
            break
        buffer.extend(chunk)
        while True:
            nl = buffer.find(b"\n")
            if nl < 0:
                break
            raw = bytes(buffer[:nl])
            del buffer[: nl + 1]
            raw = raw.strip()
            if not raw:
                continue
            try:
                yield json.loads(raw.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                continue  # 跳过无法解析的行，保持流不间断


def send_ack(
    sock: socket.socket,
    source: str,
    in_reply_to: str,
    *,
    ok: bool = True,
    error: str | None = None,
    data: dict[str, Any] | None = None,
) -> None:
    payload: dict[str, Any] = {"ok": ok}
    if error is not None:
        payload["error"] = error
    if data:
        payload.update(data)
    send_message(sock, "ack", source, payload, in_reply_to=in_reply_to)


# --------------------------------------------------------------------------- #
# Server / Client
# --------------------------------------------------------------------------- #
def bind_server(path: Path | None = None, *, backlog: int = 16) -> socket.socket:
    """绑定 UDS 并监听。若残留 socket 文件且无 server 在听，先清理。"""
    path = path or socket_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and not probe(path, timeout=0.2):
        try:
            path.unlink()
        except OSError:
            pass
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.bind(str(path))
        sock.listen(backlog)
    except OSError:
        sock.close()
        raise
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return sock


def connect_client(
    path: Path | None = None,
    *,
    timeout: float = DEFAULT_TIMEOUT,
) -> socket.socket:
    """连到 launcher socket。连接成功后恢复阻塞无超时，长连由调用方管理。"""
    path = path or socket_path()
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect(str(path))
    except OSError:
        sock.close()
        raise
    sock.settimeout(None)
    return sock


def probe(path: Path | None = None, *, timeout: float = 0.3) -> bool:
    """快速探测 launcher socket 是否可达（有 server 在监听）。"""
    path = path or socket_path()
    if not path.exists():
        return False
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect(str(path))
    except OSError:
        sock.close()
        return False
    close_socket(sock)
    return True


def close_socket(sock: socket.socket | None) -> None:
    if sock is None:
        return
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass
    try:
        sock.close()
    except OSError:
        pass
