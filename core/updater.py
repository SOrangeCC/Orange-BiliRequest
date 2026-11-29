"""自动检查 GitHub Release 新版本（纯标准库，异步调用不阻塞界面）。"""

from __future__ import annotations

import json
import re
import sys
import urllib.request
from dataclasses import dataclass
from typing import Optional, Tuple

APP_VERSION = "1.3.0"
GITHUB_REPO = "SOrangeCC/Orange-BiliRequest"
RELEASES_API_URL = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
RELEASES_PAGE_URL = f"https://github.com/{GITHUB_REPO}/releases/latest"
USER_AGENT = f"OrangeBiliRequest/{APP_VERSION}"


@dataclass(frozen=True)
class UpdateInfo:
    current_version: str
    latest_version: str
    has_update: bool
    release_url: str
    download_url: str
    notes: str = ""
    error: str = ""


def parse_version(tag: str) -> Tuple[int, ...]:
    """把 'v1.3.0' / '1.10.2' 转成可比较的整数元组。"""
    nums = re.findall(r"\d+", str(tag or ""))
    return tuple(int(n) for n in nums) if nums else (0,)


def is_newer_version(latest_tag: str, current: str = APP_VERSION) -> bool:
    latest = parse_version(latest_tag)
    curr = parse_version(current)
    max_len = max(len(latest), len(curr))
    latest_padded = latest + (0,) * (max_len - len(latest))
    curr_padded = curr + (0,) * (max_len - len(curr))
    return latest_padded > curr_padded


def _pick_download_url(assets: list, fallback_url: str, platform: Optional[str] = None) -> str:
    plat = platform or sys.platform
    wanted_suffix = ".dmg" if plat == "darwin" else ".exe"
    for item in assets or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").lower()
        url = str(item.get("browser_download_url") or "")
        if url and name.endswith(wanted_suffix):
            return url
    return fallback_url


def check_for_updates(
    current_version: str = APP_VERSION,
    timeout: float = 8.0,
    api_url: str = RELEASES_API_URL,
    platform: Optional[str] = None,
) -> UpdateInfo:
    """查询 GitHub Latest Release，网络异常时返回带 error 的 UpdateInfo 而不抛异常。"""
    req = urllib.request.Request(
        api_url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/vnd.github+json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8", "replace"))
    except Exception as exc:
        return UpdateInfo(
            current_version=current_version,
            latest_version=current_version,
            has_update=False,
            release_url=RELEASES_PAGE_URL,
            download_url=RELEASES_PAGE_URL,
            error=f"{type(exc).__name__}: {exc}",
        )

    tag = str(payload.get("tag_name") or "").strip()
    latest_clean = tag.lstrip("vV") or current_version
    release_url = str(payload.get("html_url") or RELEASES_PAGE_URL)
    download_url = _pick_download_url(payload.get("assets") or [], release_url, platform=platform)
    notes = str(payload.get("body") or "").strip()
    return UpdateInfo(
        current_version=current_version,
        latest_version=latest_clean,
        has_update=is_newer_version(latest_clean, current_version),
        release_url=release_url,
        download_url=download_url,
        notes=notes,
    )
