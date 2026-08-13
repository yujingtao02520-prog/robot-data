"""统一启动器运行时：launcher 守护进程、上传 daemon 与 GUI 之间的进程间通信。

阶段 1 把上传从 GUI 内的 QThread 抽成 launcher 监管的独立子进程，
本包提供 Unix domain socket + JSON-line 的 IPC 基础与各角色入口。
"""
