# 上传运行时架构（launcher / daemon / IPC / scheduler）

- 版本：V1.0
- 适用模块：`program/runtime/`、`program/uploading/scheduler.py`
- 编制日期：2026-08-08
- 状态：IPC 主干 + scheduler 行为 + 恢复路径已验证；Step 9（rsync 孤儿清理）与真上传联调待办

> 本文档描述「00 数据上传」从进程内 QThread worker 改造为**独立 daemon + IPC 星型拓扑**后的运行时结构，供后续维护与干净 context 续作参考。

## 1. 改造目标

旧实现把上传逻辑塞在 GUI 进程的 `UploadQueueWorker`（QThread）里：GUI 崩溃/重启即打断在途 rsync，rsync 子进程随 GUI 一起死。改造后：

- **rsync 子进程句柄锁在 daemon 进程内**，GUI 重启不影响在途上传；
- **daemon 是上传台账的唯一写入者**，避免 GUI/daemon 双写竞争；
- daemon 崩溃可由 launcher 退避重启，重启后按台账恢复在途任务状态。

## 2. 进程拓扑（星型）

```
                 ┌─────────────────┐
                 │   launcher      │  UDS server（唯一）
                 │   (supervisor)  │  bind camera_dataset_launcher_<uid>.sock
                 └────────┬────────┘
            UDS JSON-line  │  relay (upload.* / ack / scheduler.* / module_status)
            ┌──────────────┴──────────────┐
            ▼                              ▼
   ┌────────────────┐            ┌──────────────────┐
   │ upload-daemon  │            │   gui            │
   │ UploadScheduler│            │  RuntimeClient   │
   │ = 台账唯一写者 │            │  (Qt signals)    │
   └────────────────┘            └──────────────────┘
```

- launcher 是唯一 server，**只做监管与中继**，不碰 rsync/台账/UI；
- upload-daemon 与 gui 都是 client；`upload.*` 事件经 launcher 中继到对端；
- 事件载荷尽量是「整条 task snapshot」，丢单条可由下一条或下次 `query_state` 自愈。

## 3. 模块职责

| 路径 | 角色 | 要点 |
| --- | --- | --- |
| `program/runtime/ipc.py` | IPC 基础 | UDS + JSON-line；信封 `{v,type,from,msg_id,in_reply_to,ts,data}`；`send_ack` 按 `in_reply_to` 关联 |
| `program/runtime/launcher.py` | 监管 server | 单例锁（fcntl）；`ModuleSupervisor` 做 spawn/poll/退避重启/杀进程组；看门狗做心跳超时清理与到期重启 |
| `program/runtime/upload_daemon.py` | 上传 daemon | 持 `UploadScheduler`；收 `upload.*` 命令、回 `upload.task_updated`/`queue_done`/`scheduler_finished` 事件；**台账唯一写者** |
| `program/uploading/scheduler.py` | 调度内核 | 从旧 QThread worker 抽离的框架无关核心；Qt 信号换成注入回调；并发/控制逻辑与原 worker 逐行对应 |
| `program/runtime/gui_runtime.py` | GUI 侧客户端 | `RuntimeClient` 在后台线程读 socket，按消息 re-emit 与旧 worker 同构的 Qt 信号；命令带 `msg_id` 等 ack；断线指数退避重连 |
| `program/uploading/persistence.py` | 台账 | `UploadLedger`（CSV，原子写）；`mark_unfinished_interrupted` 把上轮残留标 interrupted；`reload` 供 GUI 在 daemon 单写后去 stale |

## 4. 关键数据流

**开始上传**：GUI `RuntimeClient.send_command("upload.start_queue", {settings, tasks, approved_ids})`
→ launcher 中继 → daemon `_cmd_start_queue`：建 `UploadLedger`、首跑 `mark_unfinished_interrupted()`、构造 `UploadScheduler`、起线程 `scheduler.run()` → 回 ack。

**进度/完成**：scheduler `_update` → daemon `on_update` 回调 → `_send_event("upload.task_updated", {task: snapshot, message})`
→ launcher 中继 → GUI `task_updated` 信号 → 页面刷新。`queue_done`/`scheduler_finished` 同路。

**状态重建**：连上/重连后 `RuntimeClient._sync_state` 发 `upload.query_state` → daemon 返回 `{tasks:[snapshots], worker_alive, scheduling_paused, ...}` → GUI `snapshot_ready` 重建表格。重建是**合并**语义：daemon 已知的任务以其为准；本地已加入但未送入 daemon 的任务保留（早期全量覆盖会把未开始的队列清空，已修复，`tests/test_upload_snapshot_merge.py` 守回归）。GUI 侧 `RuntimeClient` 每 5s 向 launcher 上报心跳（`GUI_HEARTBEAT_INTERVAL_SEC` < launcher 的 15s 剔除阈值），避免被看门狗周期性踢掉重连。

## 5. 恢复模型

- daemon 启动拿到台账后调用 `UploadLedger.mark_unfinished_interrupted()`：把上轮残留的 `pending/running/paused` 标 `interrupted`（粗粒度，已实现）。
- `UploadScheduler.safe_stop()`：未完成任务标 `interrupted`、置取消事件、`stop_process` 终止 rsync 子进程、结束调度器。
- 精细的 **rsync state 文件孤儿清理（`/proc` 校验 + 残留 state 文件回收）= Step 9，未实现**（见第 7 节）。

## 6. 改造步骤映射（代码内注释引用）

| Step | 内容 | 状态 |
| --- | --- | --- |
| 4 | launcher 通信骨架 + 监管类（不强制启真模块） | 完成 |
| 5 | launcher spawn upload-daemon | 完成 |
| 6 | scheduler 从 worker 抽离为框架无关内核 | 完成 |
| 7 | `UploadPage` 切换信号源到 `RuntimeClient` | 完成 |
| 8 | daemon 单写台账 + IPC 事件贯通 | 完成 |
| 9 | rsync 孤儿清理（state 文件 + /proc 校验 + 启动清理） | **待办** |

## 7. 待办与已知问题（干净 context 续作）

1. **Step 9 — rsync 孤儿清理（生产代码，有回归风险）**
   daemon 崩溃时残留的 rsync state 文件追踪与启动清理；需改 `scheduler.py` + `upload_daemon.py`。

2. **【新发现】daemon 偶发不随 launcher 关停退出（约 1/8）**
   多数情况下 launcher 关停会关掉 daemon 的 IPC socket → daemon recv 收到 EOF 自然退出；但偶发 daemon 卡进**忽略 SIGTERM** 的状态，只能 SIGKILL。
   - 复现：`tests/test_runtime_integration.py::test_daemon_torn_down_on_launcher_shutdown`（已 skip，附复现脚本思路）；早期诊断见 `/tmp/cc_diag3.py`（8 轮 1 轮孤儿，且对直接 SIGTERM 6s 无反应）。
   - 疑点：daemon 多线程（`Ssl`）下 SIGTERM 到主线程的投递/`_send_lock`+`sock.sendall` 阻塞/GIL 交互；需 py-spy/gdb 抓卡死栈定位。
   - 影响：launcher 异常退出时偶发遗留 upload-daemon 进程（与 Step 9 同属「孤儿」类）。修好后去掉测试上的 `@unittest.skip`。

3. **真上传端到端联调（对外动作，需选目标）**
   `build_rsync_command` 恒走 SSH `user@host:path`（默认生产机 `192.168.10.59`）。本机免密 localhost SSH 未配，故本轮**未跑真上传**。续作时需确认目标（localhost SSH / 生产机 / 仅 mock）。
   - 已用 mock transport 确定性验证了 scheduler 并发、事件、台账落盘、运行中追加任务、`safe_stop` 中断、台账恢复（见第 8 节）。
   - 真实 pause/cancel 对 rsync 子进程的语义、ControlMaster 复用、断点续传（`--partial --append-verify`）需在真目标上验。

## 8. 已验证内容

| 项 | 方式 | 结果 |
| --- | --- | --- |
| IPC 主干（launcher↔daemon↔client） | `tests/test_runtime_integration.py::IPCSpineTest`，真起子进程、隔离 `XDG_RUNTIME_DIR` | hello/welcome、`upload.query_state` 往返 ack、心跳保活、SIGTERM 清理、socket 回收：**通过** |
| scheduler 真上传穿透（mock transport） | `SchedulerBehaviorTest::test_upload_completion_emits_events_and_persists` 等 | task_updated/queue_done/scheduler_finished 事件、台账落盘、运行中追加任务：**通过** |
| 崩溃/重启恢复 | `test_safe_stop_marks_inflight_interrupted`、`test_ledger_mark_unfinished_interrupted` | `safe_stop` 标 interrupted、台账把残留标 interrupted：**通过** |
| 既有回归 | `python -m unittest tests.test_extractor` | 结构/逻辑用例通过；4 个 cv2 相关用例因本机缺 `cv2` 报 `ModuleNotFoundError`，**与本次改造无关** |

运行：`python -m unittest tests.test_runtime_integration -v`（约 4–5s，6 用例，1 skip）。
