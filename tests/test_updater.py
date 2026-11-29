"""自动检查更新模块单元测试（纯标准库，mock 网络请求）。"""

from __future__ import annotations

import io
import json
import unittest
from unittest.mock import patch

from core.updater import (
    RELEASES_PAGE_URL,
    _pick_download_url,
    check_for_updates,
    is_newer_version,
    parse_version,
)


class _FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


class UpdaterTests(unittest.TestCase):
    def test_version_parsing_and_comparison(self) -> None:
        self.assertEqual(parse_version("v1.3.0"), (1, 3, 0))
        self.assertEqual(parse_version("1.10.2"), (1, 10, 2))
        self.assertTrue(is_newer_version("v1.3.1", "1.3.0"))
        self.assertTrue(is_newer_version("v1.10.0", "1.3.0"))
        self.assertFalse(is_newer_version("v1.3.0", "1.3.0"))
        self.assertFalse(is_newer_version("v1.2.9", "1.3.0"))

    def test_pick_download_url_by_platform(self) -> None:
        assets = [
            {"name": "OrangeBiliRequest-macOS-arm64.dmg", "browser_download_url": "https://example.com/app.dmg"},
            {"name": "OrangeBiliRequest.exe", "browser_download_url": "https://example.com/app.exe"},
        ]
        self.assertEqual(_pick_download_url(assets, RELEASES_PAGE_URL, platform="win32"), "https://example.com/app.exe")
        self.assertEqual(_pick_download_url(assets, RELEASES_PAGE_URL, platform="darwin"), "https://example.com/app.dmg")
        self.assertEqual(_pick_download_url([], "https://fallback", platform="win32"), "https://fallback")

    def test_check_for_updates_detects_newer_release(self) -> None:
        payload = json.dumps({
            "tag_name": "v1.4.0",
            "html_url": "https://github.com/SOrangeCC/Orange-BiliRequest/releases/tag/v1.4.0",
            "body": "新特性",
            "assets": [
                {"name": "OrangeBiliRequest.exe", "browser_download_url": "https://example.com/OrangeBiliRequest.exe"},
            ],
        }).encode("utf-8")
        with patch("urllib.request.urlopen", return_value=_FakeResponse(payload)):
            info = check_for_updates(current_version="1.3.0", platform="win32")
        self.assertTrue(info.has_update)
        self.assertEqual(info.latest_version, "1.4.0")
        self.assertEqual(info.download_url, "https://example.com/OrangeBiliRequest.exe")
        self.assertEqual(info.error, "")

    def test_check_for_updates_up_to_date(self) -> None:
        payload = json.dumps({
            "tag_name": "v1.3.0",
            "html_url": "https://github.com/SOrangeCC/Orange-BiliRequest/releases/tag/v1.3.0",
            "assets": [],
        }).encode("utf-8")
        with patch("urllib.request.urlopen", return_value=_FakeResponse(payload)):
            info = check_for_updates(current_version="1.3.0", platform="win32")
        self.assertFalse(info.has_update)
        self.assertEqual(info.latest_version, "1.3.0")
        self.assertEqual(info.error, "")

    def test_check_for_updates_handles_network_error(self) -> None:
        with patch("urllib.request.urlopen", side_effect=OSError("timeout")):
            info = check_for_updates(current_version="1.3.0")
        self.assertFalse(info.has_update)
        self.assertIn("OSError", info.error)
        self.assertEqual(info.release_url, RELEASES_PAGE_URL)


if __name__ == "__main__":
    unittest.main()
