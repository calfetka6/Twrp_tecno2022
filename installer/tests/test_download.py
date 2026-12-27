"""Тесты выбора ассетов релизов и разбора контрольных сумм."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from twrpinstaller.download import (
    DownloadError,
    parse_sums,
    pick_assets,
    verify_against_sums,
)
from twrpinstaller.utils import sha256_file


def _release(tag: str, names: list) -> dict:
    return {
        "tag_name": tag,
        "draft": False,
        "assets": [{"name": name, "size": 1, "url": f"https://api.github.com/assets/{tag}/{name}"} for name in names],
    }


class PickAssetsTest(unittest.TestCase):
    def test_boot_and_vbmeta_in_different_releases(self) -> None:
        releases = [
            _release("vbmeta-kg5-2", ["vbmeta-disabled.img", "SHA256SUMS.txt"]),
            _release("twrp-kg5-1", ["twrp-kg5-boot.img", "SHA256SUMS.txt"]),
        ]
        boot, vbmeta, sums, boot_tag, vbmeta_tag, sums_tag = pick_assets(releases)
        self.assertEqual(boot["name"], "twrp-kg5-boot.img")
        self.assertEqual(vbmeta["name"], "vbmeta-disabled.img")
        self.assertEqual(boot_tag, "twrp-kg5-1")
        self.assertEqual(vbmeta_tag, "vbmeta-kg5-2")
        self.assertEqual(sums["name"], "SHA256SUMS.txt")
        self.assertEqual(sums_tag, "twrp-kg5-1")

    def test_no_boot_asset(self) -> None:
        releases = [_release("vbmeta-kg5-2", ["vbmeta-disabled.img"])]
        boot, vbmeta, sums, *_ = pick_assets(releases)
        self.assertIsNone(boot)
        self.assertEqual(vbmeta["name"], "vbmeta-disabled.img")
        self.assertIsNone(sums)

    def test_release_without_assets(self) -> None:
        boot, vbmeta, sums, *_ = pick_assets([{"tag_name": "empty", "assets": []}])
        self.assertIsNone(boot)
        self.assertIsNone(vbmeta)
        self.assertIsNone(sums)

    def test_prefers_newest_boot(self) -> None:
        releases = [
            _release("new", ["twrp-kg5-boot.img"]),
            _release("old", ["boot.img"]),
        ]
        boot, *_ = pick_assets(releases)
        self.assertEqual(boot["name"], "twrp-kg5-boot.img")


class SumsTest(unittest.TestCase):
    def test_parse(self) -> None:
        digest = "a" * 64
        text = f"{digest}  twrp-kg5-boot.img\n# комментарий\n{b'garbage'.decode()}\n"
        sums = parse_sums(text)
        self.assertEqual(sums, {"twrp-kg5-boot.img": digest})

    def test_verify_ok(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "boot.img"
            path.write_bytes(b"hello")
            sums = {path.name: sha256_file(path)}
            self.assertTrue(verify_against_sums(path, sums))

    def test_verify_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "boot.img"
            path.write_bytes(b"hello")
            sums = {path.name: "b" * 64}
            with self.assertRaises(DownloadError):
                verify_against_sums(path, sums)

    def test_verify_unknown_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "boot.img"
            path.write_bytes(b"hello")
            self.assertIsNone(verify_against_sums(path, {}))


if __name__ == "__main__":
    unittest.main()
