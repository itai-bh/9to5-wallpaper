#!/usr/bin/env python3
"""Unit tests for contents/ui/ProfileLogic.js executed via Node/Bun if available."""

import json
import shutil
import subprocess
import unittest
from pathlib import Path

JS_PATH = Path(__file__).resolve().parent.parent / "contents" / "ui" / "ProfileLogic.js"


class ProfileLogicTests(unittest.TestCase):
    def setUp(self):
        self.runtime = shutil.which("bun") or shutil.which("node")
        if not self.runtime:
            self.skipTest("Neither bun nor node is installed to execute ProfileLogic.js")

    def _run_js(self, expr: str):
        code = JS_PATH.read_text(encoding="utf-8") + f"\nconsole.log(JSON.stringify(({expr})));"
        res = subprocess.run([self.runtime, "-e", code], capture_output=True, text=True, check=True)
        return json.loads(res.stdout.strip())

    def test_url_and_path_roundtrip_special_chars(self):
        raw_path = "/home/user/My Wallpapers/sunset #1?100%.jpg"
        file_url = self._run_js(f"pathToFileUrl({json.dumps(raw_path)})")
        self.assertTrue(file_url.startswith("file:///home/user/"))
        self.assertIn("%23", file_url)
        self.assertIn("%3F", file_url)
        self.assertIn("%25", file_url)
        self.assertEqual(self._run_js(f"urlToPath({json.dumps(file_url)})"), raw_path)
        # Raw path with literal '%' must NOT throw or double-decode
        self.assertEqual(self._run_js(f"urlToPath({json.dumps('/tmp/100%bad.jpg')})"), "/tmp/100%bad.jpg")

    def test_normalize_path(self):
        self.assertEqual(self._run_js("normalizePath('file:///a//b%20c///')"), "/a/b c")
        self.assertEqual(self._run_js("normalizePath('/')"), "/")

    def test_parse_time_to_minutes(self):
        self.assertEqual(self._run_js("parseTimeToMinutes('00:00')"), 0)
        self.assertEqual(self._run_js("parseTimeToMinutes('23:59')"), 1439)
        self.assertEqual(self._run_js("parseTimeToMinutes('24:00')"), 0)
        self.assertEqual(self._run_js("parseTimeToMinutes('-01:00')"), 1380)
        self.assertEqual(self._run_js("parseTimeToMinutes('bad:input')"), 0)

    def test_sort_slots(self):
        res = self._run_js("sortSlots([{time:'18:00'},{time:'6:00'},{time:'22:00'},{time:'02:30'}]).map(s=>s.time)")
        self.assertEqual(res, ["02:30", "6:00", "18:00", "22:00"])

    def test_sanitize_and_supported_image(self):
        self.assertEqual(self._run_js("sanitizeProfileId('My Cool Theme!')"), "my-cool-theme")
        self.assertEqual(self._run_js("sanitizeProfileId('富士山')"), "custom-profile")
        self.assertTrue(self._run_js("isSupportedImagePath('/a/b/photo.HEIC')"))
        self.assertTrue(self._run_js("isSupportedImagePath('/a/b/photo.webp')"))
        self.assertFalse(self._run_js("isSupportedImagePath('/a/b/notes.txt')"))
        self.assertFalse(self._run_js("isSupportedImagePath('')"))

    def test_shq(self):
        self.assertEqual(self._run_js("shq(\"it's a test\")"), "'it'\\''s a test'")


if __name__ == "__main__":
    unittest.main()
