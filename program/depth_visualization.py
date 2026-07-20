"""RGB-D 可视化工具。

只处理已经对齐到 RGB 像素网格的 Depth，不参与几何配准。
"""
from __future__ import annotations

from typing import Any


DEFAULT_MIN_DEPTH_MM = 20.0
DEFAULT_MAX_DEPTH_MM = 5000.0
DEFAULT_OVERLAY_ALPHA = 0.45


def depth_colormap(
    depth_raw: Any,
    depth_scale: float,
    min_depth_mm: float,
    max_depth_mm: float,
    cv2: Any,
    np: Any,
) -> tuple[Any, Any]:
    """把 uint16 Depth 映射为 TURBO 伪彩，并返回有效像素掩码。"""
    depth_mm = depth_raw.astype(np.float32) * depth_scale
    valid = (
        (depth_raw > 0)
        & (depth_mm >= min_depth_mm)
        & (depth_mm <= max_depth_mm)
    )
    visual_min = max(float(min_depth_mm), 1.0)
    visual_max = max(float(max_depth_mm), visual_min + 1.0)
    clipped = np.clip(depth_mm, visual_min, visual_max)
    normalized = (
        np.log(clipped) - np.log(visual_min)
    ) / (
        np.log(visual_max) - np.log(visual_min)
    )
    depth_8 = (np.clip(normalized, 0.0, 1.0) * 255.0).astype(np.uint8)
    preview = cv2.applyColorMap(depth_8, cv2.COLORMAP_TURBO)
    preview[~valid] = 0
    return preview, valid


def blend_rgb_depth(
    rgb_bgr: Any,
    depth_raw: Any,
    depth_scale: float,
    *,
    alpha: float = DEFAULT_OVERLAY_ALPHA,
    min_depth_mm: float = DEFAULT_MIN_DEPTH_MM,
    max_depth_mm: float = DEFAULT_MAX_DEPTH_MM,
    cv2: Any,
    np: Any,
) -> tuple[Any, Any]:
    """在有效 Depth 像素上混合伪彩；无效像素保持原 RGB。"""
    if rgb_bgr.shape[:2] != depth_raw.shape[:2]:
        raise ValueError(
            "RGB/Depth 尺寸不一致："
            f"RGB={rgb_bgr.shape[1]}x{rgb_bgr.shape[0]}，"
            f"Depth={depth_raw.shape[1]}x{depth_raw.shape[0]}"
        )
    if not 0.0 <= alpha <= 1.0:
        raise ValueError("alpha 必须在 0..1")
    depth_color, valid = depth_colormap(
        depth_raw,
        depth_scale,
        min_depth_mm,
        max_depth_mm,
        cv2,
        np,
    )
    blended = cv2.addWeighted(
        rgb_bgr,
        1.0 - alpha,
        depth_color,
        alpha,
        0.0,
    )
    overlay = rgb_bgr.copy()
    overlay[valid] = blended[valid]
    return overlay, valid
