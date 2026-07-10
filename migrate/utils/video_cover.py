from __future__ import annotations

import logging
import shutil
import subprocess
from pathlib import Path

logger = logging.getLogger(__name__)


def extract_cover_from_video(video_path: Path, output: Path, *, timestamp_ms: int = 1000) -> bool:
    """从本地视频截取一帧作为封面（优先 OpenCV，其次 ffmpeg）。"""
    video_path = video_path.resolve()
    output = output.resolve()
    if not video_path.exists():
        return False
    output.parent.mkdir(parents=True, exist_ok=True)

    if _extract_with_opencv(video_path, output, timestamp_ms=timestamp_ms):
        return True
    return _extract_with_ffmpeg(video_path, output, timestamp_ms=timestamp_ms)


def _extract_with_opencv(video_path: Path, output: Path, *, timestamp_ms: int) -> bool:
    try:
        import cv2
    except ImportError:
        return False
    try:
        cap = cv2.VideoCapture(str(video_path))
        cap.set(cv2.CAP_PROP_POS_MSEC, timestamp_ms)
        ok, frame = cap.read()
        cap.release()
        if not ok or frame is None:
            return False
        cv2.imwrite(str(output), frame)
        return output.exists() and output.stat().st_size > 0
    except Exception as exc:
        logger.debug("OpenCV 截取封面失败: %s", exc)
        return False


def _extract_with_ffmpeg(video_path: Path, output: Path, *, timestamp_ms: int) -> bool:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        try:
            import imageio_ffmpeg

            ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
        except Exception:
            ffmpeg = None
    if not ffmpeg:
        logger.warning("未找到 ffmpeg/OpenCV，无法从视频截取封面")
        return False
    seconds = max(timestamp_ms / 1000, 0)
    try:
        subprocess.run(
            [
                ffmpeg,
                "-y",
                "-ss",
                str(seconds),
                "-i",
                str(video_path),
                "-vframes",
                "1",
                "-q:v",
                "2",
                str(output),
            ],
            check=True,
            capture_output=True,
        )
        return output.exists() and output.stat().st_size > 0
    except Exception as exc:
        logger.warning("ffmpeg 截取封面失败: %s", exc)
        return False
