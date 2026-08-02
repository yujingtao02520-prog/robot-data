"""数据上传 GUI 的兼容入口。

实现已拆分到 :mod:`program.gui.upload`；保留本模块避免旧导入失效。
"""

from program.gui.upload import (
    CrossDiskDialog,
    CrossDiskScanWorker,
    DiskDetailDialog,
    RecordingScanWorker,
    UploadPage,
    UploadQueueWorker,
)

__all__ = [
    "CrossDiskDialog",
    "CrossDiskScanWorker",
    "DiskDetailDialog",
    "RecordingScanWorker",
    "UploadPage",
    "UploadQueueWorker",
]
