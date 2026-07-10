from __future__ import annotations

from pathlib import Path


def probe_media(path: Path) -> dict[str, int | str]:
    """读取本地媒体宽高、大小等元数据。"""
    path = path.resolve()
    info: dict[str, int | str] = {"size_bytes": path.stat().st_size if path.exists() else 0}
    if not path.exists():
        return info

    suffix = path.suffix.lower()
    if suffix in {".jpg", ".jpeg", ".png", ".webp", ".gif"}:
        try:
            from PIL import Image

            with Image.open(path) as im:
                info["width"] = im.width
                info["height"] = im.height
                info["format"] = im.format or suffix.lstrip(".")
        except Exception:
            pass
    elif suffix in {".mp4", ".mov", ".webm"}:
        try:
            import cv2

            cap = cv2.VideoCapture(str(path))
            info["width"] = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
            info["height"] = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
            fps = cap.get(cv2.CAP_PROP_FPS) or 0
            frames = cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0
            cap.release()
            if fps > 0 and frames > 0:
                info["duration_s"] = int(frames / fps)
        except Exception:
            pass
    return info
