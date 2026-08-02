"""模块化的数据上传 GUI。"""

from program.gui.upload.dialogs import CrossDiskDialog, DiskDetailDialog
from program.gui.upload.ntfs_dialog import NtfsRepairDialog
from program.gui.upload.page import UploadPage
from program.gui.upload.repair_worker import NtfsRepairWorker
from program.gui.upload.workers import (
    CrossDiskScanWorker,
    RecordingScanWorker,
    UploadQueueWorker,
)

__all__ = [
    "CrossDiskDialog",
    "CrossDiskScanWorker",
    "DiskDetailDialog",
    "NtfsRepairDialog",
    "NtfsRepairWorker",
    "RecordingScanWorker",
    "UploadPage",
    "UploadQueueWorker",
]
