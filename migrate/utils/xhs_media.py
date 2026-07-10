from __future__ import annotations


def _ensure_https(url: str) -> str:
    if not url:
        return url
    if url.startswith("//"):
        return "https:" + url
    if url.startswith("http://"):
        return "https://" + url[7:]
    return url


def normalize_xhs_image_url(url: str) -> str:
    """将小红书 CDN 缩略图 URL 升级为高清版本（已有后缀则保留）。"""
    url = _ensure_https(url)
    if not url or not url.startswith("http"):
        return url
    if "sns-webpic" not in url and "sns-img" not in url:
        return url
    if "!" in url:
        return url
    base = url.split("!")[0]
    return f"{base}!nd_dft_wgth_webp_3"


def image_url_priority(url: str) -> tuple[int, int]:
    """数值越小优先级越高。"""
    lower = url.lower()
    if "wgth" in lower or "wlteh" in lower:
        tier = 0
    elif "dft" in lower:
        tier = 1
    elif "mw" in lower or "prv" in lower:
        tier = 3
    else:
        tier = 2
    base = url.split("!")[0]
    return tier, len(base)


def dedupe_image_urls(urls: list[str]) -> list[str]:
    """按图片 ID 去重，保留最高清 URL。"""
    best: dict[str, str] = {}
    for url in urls:
        if not is_downloadable_xhs_image_url(url):
            continue
        key = url.split("!")[0].rsplit("/", 1)[-1]
        existing = best.get(key)
        if existing is None or image_url_priority(url) < image_url_priority(existing):
            best[key] = normalize_xhs_image_url(url)
    return list(best.values())


def _urls_from_image_dict(img: dict) -> list[str]:
    """从 cover/image_list 条目中收集所有候选 URL（兼容 snake_case / camelCase）。"""
    urls: list[str] = []
    for key in ("url_default", "urlDefault", "url", "original", "url_pre", "urlPre"):
        val = img.get(key)
        if isinstance(val, str) and val:
            urls.append(_ensure_https(val))
    for item in img.get("info_list") or img.get("infoList") or []:
        if not isinstance(item, dict):
            continue
        scene = (item.get("image_scene") or item.get("imageScene") or "").upper()
        url = item.get("url")
        if not isinstance(url, str) or not url:
            continue
        url = _ensure_https(url)
        if scene in ("WB_DFT", "WB_REC", ""):
            urls.insert(0, url)
        else:
            urls.append(url)
    return urls


def is_downloadable_xhs_image_url(
    url: str, *, allow_notes_pre_post: bool = False, allow_spectrum: bool = False
) -> bool:
    """过滤评论区/静态资源等无法直接下载的图片 URL。"""
    if not url or not url.startswith("http"):
        return False
    lower = url.lower()
    if "sns-webpic" not in lower and "sns-img" not in lower:
        return False
    blocked = (
        "/comment/",
        "/avatar",
        "/w/120/",
        "fe-static",
        "fe-platform",
        ".js",
    )
    if not allow_notes_pre_post:
        blocked = (*blocked, "notes_pre_post")
    if not allow_spectrum:
        blocked = (*blocked, "spectrum/")
    return not any(part in lower for part in blocked)


def cover_download_variants(
    url: str, *, allow_notes_pre_post: bool = False, allow_spectrum: bool = False
) -> list[str]:
    """生成封面下载候选 URL（403 时依次重试）。"""
    if not is_downloadable_xhs_image_url(
        url, allow_notes_pre_post=allow_notes_pre_post, allow_spectrum=allow_spectrum
    ):
        return []
    url = _ensure_https(url)
    base = url.split("!")[0]
    variants: list[str] = []
    seen: set[str] = set()

    def add(u: str) -> None:
        u = _ensure_https(u)
        if (
            u
            and u not in seen
            and is_downloadable_xhs_image_url(
                u,
                allow_notes_pre_post=allow_notes_pre_post,
                allow_spectrum=allow_spectrum,
            )
        ):
            seen.add(u)
            variants.append(u)

    add(url)
    if "!" in url:
        add(base)
    add(normalize_xhs_image_url(base))
    add(f"{base}!nc_n_webp_mw_1")
    add(f"{base}!nc_n_webp_prv_1")
    return variants


def _best_display_cover_url(candidates: list[str]) -> str:
    """选取展示封面 URL，保留 CDN 后缀（展示封面通常不是无后缀 base URL）。"""
    if not candidates:
        return ""
    best: dict[str, str] = {}
    for url in candidates:
        if not is_downloadable_xhs_image_url(url):
            continue
        key = url.split("!")[0].rsplit("/", 1)[-1]
        existing = best.get(key)
        if existing is None or image_url_priority(url) < image_url_priority(existing):
            best[key] = url
    if not best:
        return ""
    ordered = sorted(best.values(), key=image_url_priority)
    url = ordered[0]
    lower = url.lower()
    if "wgth" in lower or "wlteh" in lower or "dft" in lower:
        return url
    return normalize_xhs_image_url(url.split("!")[0])


def pick_display_cover_url(obj: dict) -> str:
    """获取小红书笔记在主页/feed 上展示的封面（非视频首帧）。"""
    if not isinstance(obj, dict):
        return ""

    candidates: list[str] = []

    cover = obj.get("cover") or obj.get("cover_image") or obj.get("coverImage")
    if isinstance(cover, dict):
        candidates.extend(_urls_from_image_dict(cover))
    elif isinstance(cover, str) and cover:
        candidates.append(_ensure_https(cover))

    for img in obj.get("image_list") or obj.get("imageList") or []:
        if isinstance(img, dict):
            candidates.extend(_urls_from_image_dict(img))
        elif isinstance(img, str) and img:
            candidates.append(_ensure_https(img))

    video = obj.get("video") or {}
    if isinstance(video, dict):
        for key in ("cover", "image", "thumbnail", "first_frame", "firstFrame"):
            val = video.get(key)
            if isinstance(val, dict):
                candidates.extend(_urls_from_image_dict(val))
            elif isinstance(val, str) and val.startswith("http"):
                candidates.append(_ensure_https(val))
        consumer = video.get("consumer") or {}
        for key in ("origin_cover_key", "originCoverKey", "cover_key", "coverKey"):
            val = consumer.get(key)
            if not isinstance(val, str) or not val:
                continue
            if val.startswith("http"):
                candidates.append(_ensure_https(val))
            else:
                candidates.append(_ensure_https(f"https://sns-img-qc.xhscdn.com/{val.lstrip('/')}"))

    return _best_display_cover_url(candidates)


def pick_best_image_url(img: dict, *, prefer_original: bool = False) -> str:
    if isinstance(img, str):
        return _best_image_url_from_candidates(
            [_ensure_https(img)], prefer_original=prefer_original
        )

    candidates: list[str] = []
    field_order = (
        ("original", "url_default", "urlDefault", "url", "url_pre", "urlPre")
        if prefer_original
        else ("url_default", "urlDefault", "url", "original", "url_pre", "urlPre")
    )
    for key in field_order:
        val = img.get(key)
        if isinstance(val, str) and val:
            candidates.append(_ensure_https(val))

    for item in img.get("info_list") or img.get("infoList") or []:
        if not isinstance(item, dict):
            continue
        url = item.get("url")
        if isinstance(url, str) and url:
            candidates.append(_ensure_https(url))

    return _best_image_url_from_candidates(candidates, prefer_original=prefer_original)


def _best_image_url_from_candidates(candidates: list[str], *, prefer_original: bool) -> str:
    if not candidates:
        return ""
    if prefer_original:
        unique = dedupe_image_urls(candidates)
        without_suffix = [u for u in unique if "!" not in u]
        if without_suffix:
            return without_suffix[0]
        candidates = unique or [c for c in candidates if is_downloadable_xhs_image_url(c)]
    else:
        deduped = dedupe_image_urls(candidates)
        candidates = deduped or candidates
    if not candidates:
        return ""
    candidates.sort(key=image_url_priority)
    url = candidates[0]
    if prefer_original:
        if "!" in url:
            return url
        return normalize_xhs_image_url(url)
    return normalize_xhs_image_url(url.split("!")[0])
