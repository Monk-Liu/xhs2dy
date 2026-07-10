from __future__ import annotations

import logging
from io import BytesIO
from pathlib import Path

logger = logging.getLogger(__name__)

# 抖音：短边 ≥720，长边 ≤1920，保留原始宽高比，不裁剪
MIN_SHORT_EDGE = 720
MAX_LONG_EDGE = 1920
MAX_BYTES = 10 * 1024 * 1024  # 10MB


def prepare_image_for_douyin(source: Path, target: Path | None = None) -> Path:
    """
    转为抖音兼容 JPEG：
    - 仅等比缩放，保留原始比例，不裁剪、不强制 3:4 画布
    """
    from PIL import Image

    source = source.resolve()
    out = (target or source.with_suffix(".jpg")).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)

    with Image.open(source) as im:
        fitted = _fit_keep_aspect(im)
        _save_jpeg(fitted, out)

    w, h = fitted.size
    logger.info("已处理为抖音格式: %s (%dx%d, 等比)", out.name, w, h)
    return out


def prepare_images_for_upload(paths: list[Path]) -> list[Path]:
    """上传前批量处理，写入同目录 *_dy.jpg 避免覆盖原图。"""
    result: list[Path] = []
    for path in paths:
        stem = path.stem.removesuffix("_dy")
        dy_path = path.with_name(f"{stem}_dy.jpg")
        source = path if not path.name.endswith("_dy.jpg") else path.with_name(f"{stem}.jpg")
        if not source.exists():
            source = path
        result.append(prepare_image_for_douyin(source, dy_path))
    return result


def _fit_keep_aspect(im):
    """等比缩放至抖音尺寸范围内，不裁切。"""
    from PIL import Image

    im = im.convert("RGB")
    w, h = im.size

    short, long = min(w, h), max(w, h)
    if short < MIN_SHORT_EDGE:
        scale = MIN_SHORT_EDGE / short
        w, h = max(1, int(w * scale)), max(1, int(h * scale))
        short, long = min(w, h), max(w, h)

    if long > MAX_LONG_EDGE:
        scale = MAX_LONG_EDGE / long
        w, h = max(1, int(w * scale)), max(1, int(h * scale))

    if (w, h) != im.size:
        im = im.resize((w, h), Image.Resampling.LANCZOS)
    return im


def _save_jpeg(im, path: Path) -> None:
    for quality in (92, 88, 85, 80, 75, 70):
        buf = BytesIO()
        im.save(buf, format="JPEG", quality=quality, optimize=False, progressive=False)
        data = buf.getvalue()
        if len(data) <= MAX_BYTES:
            path.write_bytes(data)
            return
    path.write_bytes(data)
