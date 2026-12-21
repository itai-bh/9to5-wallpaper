#!/usr/bin/env python3
"""Comprehensive unittest suite for contents/scripts/helper.py."""

import base64
import importlib.util
import json
import os
import plistlib
import struct
import subprocess
import sys
import tempfile
import unittest
from logging.handlers import RotatingFileHandler
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
HELPER_PATH = REPO_ROOT / "contents" / "scripts" / "helper.py"


def load_helper_module(xdg_data_home: Path):
    """Loads helper.py fresh with an isolated XDG_DATA_HOME."""
    env_patch = mock.patch.dict(os.environ, {"XDG_DATA_HOME": str(xdg_data_home)}, clear=False)
    env_patch.start()
    try:
        spec = importlib.util.spec_from_file_location("helper_test_mod", str(HELPER_PATH))
        mod = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(mod)
        return mod
    finally:
        env_patch.stop()


def run_helper_cli(xdg_data_home: Path, *args: str) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env["XDG_DATA_HOME"] = str(xdg_data_home)
    return subprocess.run(
        [sys.executable, str(HELPER_PATH), *args],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


class HelperTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)
        self.xdg_data = self.tmp_path / "xdg_data"
        self.xdg_data.mkdir(parents=True, exist_ok=True)
        self.helper = load_helper_module(self.xdg_data)
        self.magick_cmd = self.helper.find_magick_cmd()

    def tearDown(self):
        # Close handlers created by the test module before deleting tmpdir
        for h in list(self.helper.logger.handlers):
            h.close()
            self.helper.logger.removeHandler(h)
        self._tmp.cleanup()

    def _make_color_jpg(self, path: Path, rgb: str, size: str = "64x64"):
        self.assertIsNotNone(self.magick_cmd, "ImageMagick is required for media tests")
        subprocess.run(self.magick_cmd + ["-size", size, f"xc:{rgb}", str(path)], check=True)

    def _pixel_red(self, path: Path) -> int:
        out = subprocess.check_output(
            self.magick_cmd + [str(path), "-crop", "1x1+16+16", "+repage", "-format", "%[fx:int(255*r)]", "info:"],
            text=True,
        ).strip()
        return int(out)

    def test_build_apple_dynamic_xmp_uses_h24_and_roundtrips(self):
        slots = [
            {"time": "06:00", "label": "Morning"},
            {"time": "12:00", "label": "Noon"},
            {"time": "18:00", "label": "Sunset"},
            {"time": "23:00", "label": "Night"},
        ]
        xmp_bytes = self.helper.build_apple_dynamic_xmp(slots)
        self.assertIn(b"apple_desktop:h24=", xmp_bytes)
        self.assertNotIn(b"apple_desktop:solar=", xmp_bytes)
        parsed = self.helper.parse_apple_xmp(xmp_bytes.decode("utf-8"))
        self.assertTrue(parsed["has_apple_desktop"])
        self.assertEqual(parsed["mode"], "h24")
        self.assertEqual([tp["time"] for tp in parsed["time_points"]], ["06:00", "12:00", "18:00", "23:00"])

    def test_parse_apple_xmp_solar_azimuth_mapping(self):
        plist_data = {
            "si": [
                {"i": 0, "a": 0.0, "z": 90.0},    # 06:00
                {"i": 1, "a": 45.0, "z": 180.0},  # 12:00
                {"i": 2, "a": 0.0, "z": 270.0},   # 18:00
                {"i": 3, "a": -45.0, "z": 0.0},   # 00:00
            ]
        }
        b64 = base64.b64encode(plistlib.dumps(plist_data, fmt=plistlib.FMT_BINARY)).decode("ascii")
        xmp = (
            '<x:xmpmeta xmlns:x="adobe:ns:meta/">'
            '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
            f'<rdf:Description xmlns:apple_desktop="http://ns.apple.com/namespace/1.0/" apple_desktop:solar="{b64}"/>'
            '</rdf:RDF></x:xmpmeta>'
        )
        parsed = self.helper.parse_apple_xmp(xmp)
        self.assertTrue(parsed["has_apple_desktop"])
        self.assertEqual(parsed["mode"], "solar")
        times = {tp["frame_index"]: tp["time"] for tp in parsed["time_points"]}
        self.assertEqual(times, {0: "06:00", 1: "12:00", 2: "18:00", 3: "00:00"})

    def test_extract_xmp_skips_non_apple_packet(self):
        fake_file = self.tmp_path / "container.bin"
        camera_xmp = b'<?xpacket begin="" id="1"?><x:xmpmeta><dc:title>Camera</dc:title></x:xmpmeta><?xpacket end="w"?>'
        apple_xmp = self.helper.build_apple_dynamic_xmp([{"time": "08:00"}, {"time": "20:00"}])
        fake_file.write_bytes(b"HEADER" + camera_xmp + b"MIDDLE" + apple_xmp + b"FOOTER")

        extracted = self.helper.extract_xmp_from_file(fake_file)
        self.assertIsNotNone(extracted)
        self.assertIn("apple_desktop:h24", extracted)

    def test_inject_xmp_replaces_existing_and_preserves_app0(self):
        src = self.tmp_path / "src.jpg"
        out1 = self.tmp_path / "out1.jpg"
        out2 = self.tmp_path / "out2.jpg"
        self._make_color_jpg(src, "rgb(100,50,25)")

        xmp1 = self.helper.build_apple_dynamic_xmp([{"time": "06:00"}, {"time": "18:00"}])
        xmp2 = self.helper.build_apple_dynamic_xmp([{"time": "07:00"}, {"time": "19:00"}, {"time": "23:00"}])
        self.helper.inject_xmp_into_jpeg(src, out1, xmp1)
        self.helper.inject_xmp_into_jpeg(out1, out2, xmp2)

        raw = out2.read_bytes()
        self.assertTrue(raw.startswith(b"\xff\xd8"))
        # If source had APP0 immediately after SOI, it should remain immediately after SOI
        if src.read_bytes()[2:4] == b"\xff\xe0":
            self.assertEqual(raw[2:4], b"\xff\xe0")
        self.assertEqual(raw.count(self.helper.XMP_HEADER), 1)
        parsed = self.helper.parse_apple_xmp(self.helper.extract_xmp_from_file(out2))
        self.assertEqual(len(parsed["time_points"]), 3)

    def test_12_frame_heic_unpack_preserves_numeric_order_and_reimport_clean(self):
        inputs = []
        xmp_bytes = self.helper.build_apple_dynamic_xmp([{"time": f"{i * 2:02d}:00"} for i in range(12)])
        for i in range(12):
            f = self.tmp_path / f"f_{i:02d}.jpg"
            self._make_color_jpg(f, f"rgb({i * 20},0,0)")
            if i == 0:
                inj = self.tmp_path / "f_00_xmp.jpg"
                self.helper.inject_xmp_into_jpeg(f, inj, xmp_bytes)
                inputs.append(str(inj))
            else:
                inputs.append(str(f))

        heic = self.tmp_path / "twelve.heic"
        subprocess.run(["heif-enc", "-q", "90", "-o", str(heic)] + inputs, check=True, capture_output=True)

        # Pre-seed stale file in output dir to confirm clean extraction removes it
        dest = self.tmp_path / "out_frames"
        dest.mkdir()
        (dest / "stale.xmp").write_text("stale", encoding="utf-8")
        (dest / "frame_99.jpg").write_bytes(b"stale")

        frames = self.helper.extract_frames_from_heic(heic, dest)
        self.assertEqual(len(frames), 12)
        self.assertFalse((dest / "stale.xmp").exists())
        self.assertFalse((dest / "frame_99.jpg").exists())
        reds = [self._pixel_red(f) for f in frames]
        self.assertEqual(reds, sorted(reds), f"Expected ascending red channel, got {reds}")

    def test_unpack_non_ascii_heic_and_deduplicate(self):
        f1 = self.tmp_path / "day.jpg"
        f2 = self.tmp_path / "night.jpg"
        self._make_color_jpg(f1, "rgb(200,200,255)")
        self._make_color_jpg(f2, "rgb(10,10,40)")
        non_ascii_heic = self.tmp_path / "富士山.heic"
        subprocess.run(["heif-enc", "-q", "85", "-o", str(non_ascii_heic), str(f1), str(f2)], check=True, capture_output=True)

        res1 = run_helper_cli(self.xdg_data, "unpack-heic", str(non_ascii_heic))
        self.assertEqual(res1.returncode, 0, res1.stdout + res1.stderr)
        id1 = json.loads(res1.stdout)["data"]["profileId"]
        self.assertRegex(id1, r"^[a-zA-Z0-9][a-zA-Z0-9_\-]*$")

        res2 = run_helper_cli(self.xdg_data, "unpack-heic", str(non_ascii_heic))
        self.assertEqual(res2.returncode, 0, res2.stdout + res2.stderr)
        id2 = json.loads(res2.stdout)["data"]["profileId"]
        self.assertNotEqual(id1, id2)

    def test_pack_heic_rejects_blank_slot_and_handles_multiframe_heic_input(self):
        blank_profile = {
            "id": "blank-test",
            "name": "Blank Test",
            "slots": [{"slotIndex": 0, "time": "08:00", "imagePath": "", "thumbPath": ""}],
        }
        res_save = run_helper_cli(self.xdg_data, "save-profile", "blank-test", "--payload", json.dumps(blank_profile))
        self.assertEqual(res_save.returncode, 0)
        res_pack_blank = run_helper_cli(
            self.xdg_data, "pack-heic", "--profile", "blank-test", "-o", str(self.tmp_path / "bad.heic")
        )
        self.assertNotEqual(res_pack_blank.returncode, 0)
        self.assertIn("no image", json.loads(res_pack_blank.stdout)["error"].lower())

        # Multi-frame HEIC input inside a slot should use frame [0] cleanly
        f1 = self.tmp_path / "a.jpg"
        f2 = self.tmp_path / "b.jpg"
        self._make_color_jpg(f1, "rgb(180,0,0)")
        self._make_color_jpg(f2, "rgb(0,0,180)")
        src_heic = self.tmp_path / "multi_src.heic"
        subprocess.run(["heif-enc", "-q", "85", "-o", str(src_heic), str(f1), str(f2)], check=True, capture_output=True)

        mf_profile = {
            "id": "mf-test",
            "name": "MultiFrame Test",
            "slots": [
                {"slotIndex": 0, "time": "08:00", "imagePath": str(src_heic), "thumbPath": ""},
                {"slotIndex": 1, "time": "20:00", "imagePath": str(f2), "thumbPath": ""},
            ],
        }
        res_save2 = run_helper_cli(self.xdg_data, "save-profile", "mf-test", "--payload", json.dumps(mf_profile))
        self.assertEqual(res_save2.returncode, 0)
        out_heic = self.tmp_path / "packed_mf.heic"
        res_pack = run_helper_cli(self.xdg_data, "pack-heic", "--profile", "mf-test", "-o", str(out_heic))
        self.assertEqual(res_pack.returncode, 0, res_pack.stdout + res_pack.stderr)
        self.assertTrue(out_heic.is_file())

    def test_path_traversal_rejected(self):
        for bad_id in ["", ".", "..", "../escape", "a/b"]:
            res_get = run_helper_cli(self.xdg_data, "get-profile", bad_id)
            self.assertNotEqual(res_get.returncode, 0, f"get-profile accepted {bad_id!r}")
            res_del = run_helper_cli(self.xdg_data, "delete-profile", bad_id)
            self.assertNotEqual(res_del.returncode, 0, f"delete-profile accepted {bad_id!r}")
            res_pack = run_helper_cli(
                self.xdg_data, "pack-heic", "--profile", bad_id, "-o", str(self.tmp_path / "t.heic")
            )
            self.assertNotEqual(res_pack.returncode, 0, f"pack-heic accepted {bad_id!r}")

    def test_init_defaults_preserves_existing_profile(self):
        profiles_dir = self.xdg_data / "9to5-wallpaper" / "profiles"
        profiles_dir.mkdir(parents=True, exist_ok=True)
        custom = {
            "id": "default-aurora",
            "name": "My Customized Default",
            "slots": [{"slotIndex": 0, "time": "09:15", "label": "Custom", "imagePath": "/tmp/x.jpg", "thumbPath": ""}],
        }
        (profiles_dir / "default-aurora.json").write_text(json.dumps(custom), encoding="utf-8")

        res = run_helper_cli(self.xdg_data, "init-defaults")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        data = json.loads(res.stdout)["data"]
        self.assertTrue(data.get("preserved"))
        saved = json.loads((profiles_dir / "default-aurora.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["name"], "My Customized Default")
        self.assertEqual(saved["slots"][0]["time"], "09:15")

    def test_sddm_theme_dir_ini_precedence(self):
        themes_base = self.tmp_path / "sddm_themes"
        (themes_base / "custom-a").mkdir(parents=True)
        (themes_base / "custom-b").mkdir(parents=True)
        etc_conf = self.tmp_path / "sddm.conf"
        etc_conf_d = self.tmp_path / "sddm.conf.d"
        lib_conf_d = self.tmp_path / "lib_sddm.conf.d"
        etc_conf_d.mkdir()
        lib_conf_d.mkdir()

        (lib_conf_d / "10-default.conf").write_text(f"[Theme]\nCurrent=custom-a\nThemeDir={themes_base}\n", encoding="utf-8")
        (etc_conf_d / "20-override.conf").write_text("[Theme]\nCurrent=custom-b\n", encoding="utf-8")

        resolved = self.helper._resolve_sddm_theme_dir(
            etc_conf=etc_conf,
            etc_conf_d=etc_conf_d,
            lib_conf_d=lib_conf_d,
            default_themes_base=themes_base,
        )
        self.assertEqual(resolved, themes_base / "custom-b")

    def test_recover_boot_image_hashes_once_and_deduplicates_nested_roots(self):
        cache_dir = self.xdg_data / "9to5-wallpaper" / "cache"
        data_dir = self.xdg_data / "9to5-wallpaper"
        cache_dir.mkdir(parents=True, exist_ok=True)
        target = cache_dir / "match.jpg"
        other = data_dir / "same_size.jpg"
        target.write_bytes(b"MATCHING_BYTES_12345")
        other.write_bytes(b"DIFFRENT_BYTES_12345")
        boot_img = self.tmp_path / "boot.jpg"
        boot_img.write_bytes(b"MATCHING_BYTES_12345")

        orig_sha = self.helper._sha256_file
        boot_hash_calls = 0

        def counting_sha(path: Path) -> bytes:
            nonlocal boot_hash_calls
            if Path(path).resolve() == boot_img.resolve():
                boot_hash_calls += 1
            return orig_sha(path)

        with mock.patch.object(self.helper, "_sha256_file", side_effect=counting_sha):
            found = self.helper._recover_boot_image_by_hash(boot_img, [cache_dir, data_dir])
        self.assertEqual(Path(found).resolve(), target.resolve())
        self.assertEqual(boot_hash_calls, 1)

    def test_rotating_logger_and_payload_redaction(self):
        has_rotating = any(isinstance(h, RotatingFileHandler) for h in self.helper.logger.handlers)
        self.assertTrue(has_rotating, "Non-root helper logger should use RotatingFileHandler")

        secret_payload = json.dumps({"id": "secret-p", "name": "Secret", "slots": []})
        res = run_helper_cli(self.xdg_data, "save-profile", "secret-p", "--payload", secret_payload)
        self.assertEqual(res.returncode, 0)
        log_text = (self.xdg_data / "9to5-wallpaper" / "9to5.log").read_text(encoding="utf-8")
        self.assertIn("<redacted:", log_text)
        self.assertNotIn('"name": "Secret"', log_text)


if __name__ == "__main__":
    unittest.main()
