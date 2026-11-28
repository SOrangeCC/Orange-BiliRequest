"""B 站 Cookie 解析、文件导入与本机浏览器提取（纯标准库，内存处理不落盘）。"""

from __future__ import annotations

import os
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path
from typing import Dict, Tuple


def parse_cookie_text(raw: str) -> str:
    """支持直接粘贴 Cookie 头字符串，或 Netscape/Mozilla cookies.txt 内容。"""
    text = str(raw or "").strip()
    if not text:
        return ""

    # 判断是否为 Netscape cookies.txt（多行且含制表符 7 列）
    lines = [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.strip().startswith("#")]
    if any("\t" in ln for ln in lines):
        pairs: Dict[str, str] = {}
        for ln in lines:
            parts = ln.split("\t")
            if len(parts) >= 7:
                domain, name, val = parts[0].lower(), parts[5].strip(), parts[6].strip()
                if "bilibili.com" in domain and name:
                    pairs[name] = val
        if pairs:
            return "; ".join(f"{k}={v}" for k, v in pairs.items())

    # 标准 `k=v; k2=v2` 格式
    cleaned = []
    for part in text.replace("\n", ";").split(";"):
        item = part.strip()
        if "=" in item:
            k, _, v = item.partition("=")
            if k.strip():
                cleaned.append(f"{k.strip()}={v.strip()}")
    return "; ".join(cleaned)


def has_login_cookie(cookie: str) -> bool:
    for part in str(cookie or "").split(";"):
        k, _, v = part.strip().partition("=")
        if k == "SESSDATA" and bool(v.strip()):
            return True
    return False


def _read_firefox_bilibili_cookies() -> Dict[str, str]:
    """Firefox 的 cookies.sqlite 不加密，可直接拷贝临时副本读取。"""
    roots = []
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA", "")
        if appdata:
            roots.append(Path(appdata) / "Mozilla" / "Firefox" / "Profiles")
    elif sys.platform == "darwin":
        roots.append(Path.home() / "Library" / "Application Support" / "Firefox" / "Profiles")
    else:
        roots.append(Path.home() / ".mozilla" / "firefox")

    found: Dict[str, str] = {}
    for root in roots:
        if not root.is_dir():
            continue
        for db in root.glob("*/cookies.sqlite"):
            tmp_dir = tempfile.mkdtemp(prefix="bili_ck_")
            try:
                tmp_db = Path(tmp_dir) / "cookies.sqlite"
                shutil.copy2(db, tmp_db)
                conn = sqlite3.connect(str(tmp_db))
                try:
                    cur = conn.execute(
                        "SELECT name, value FROM moz_cookies WHERE host LIKE '%bilibili.com%'"
                    )
                    for name, val in cur.fetchall():
                        if name and val:
                            found[str(name)] = str(val)
                finally:
                    conn.close()
                if "SESSDATA" in found:
                    return found
            except Exception:
                continue
            finally:
                shutil.rmtree(tmp_dir, ignore_errors=True)
    return found


def try_extract_browser_cookie() -> Tuple[str, str]:
    """尝试从本机浏览器提取 B 站 Cookie，返回 (cookie_str, message)。"""
    ff = _read_firefox_bilibili_cookies()
    if ff.get("SESSDATA"):
        cookie = "; ".join(f"{k}={v}" for k, v in ff.items())
        return cookie, "已从 Firefox 自动读取 B 站登录 Cookie。"

    return (
        "",
        "未检测到可直接读取的浏览器 Cookie（Chrome/Edge 新版已启用加密保护）。\n"
        "请使用浏览器扩展导出 cookies.txt 导入，或在 B 站网页按 F12 → 网络请求头复制 Cookie 粘贴。",
    )
