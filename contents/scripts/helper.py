#!/usr/bin/env python3
"""
9to5 Wallpaper Helper CLI
Handles macOS dynamic .heic parsing, Apple binary plist decoding,
dynamic .heic compilation, thumbnail generation, and profile management.
"""

import sys
import os
import json
import argparse
import base64
import configparser
import hashlib
import mmap
import plistlib
import subprocess
import shutil
import struct
import tempfile
import re
import logging
import urllib.parse
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Dict, List, Any, Optional, NoReturn, Tuple

# Standard Base Directories
APP_NAME = "9to5-wallpaper"
DATA_HOME = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / APP_NAME
PROFILES_DIR = DATA_HOME / "profiles"
CACHE_DIR = DATA_HOME / "cache"
LOG_FILE = DATA_HOME / "9to5.log"

VALID_PROFILE_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_\-]*$")
XMP_HEADER = b"http://ns.adobe.com/xap/1.0/\x00"


def _is_pkexec_root() -> bool:
    """Returns True when invoked as root via pkexec."""
    return os.geteuid() == 0 and "PKEXEC_UID" in os.environ


def setup_logging():
    """Configures persistent rotating file logging for non-root invocations."""
    app_logger = logging.getLogger("9to5-wallpaper")
    app_logger.setLevel(logging.INFO)
    if app_logger.handlers:
        return app_logger

    # Avoid creating root-owned log files or directories under pkexec.
    if _is_pkexec_root():
        app_logger.addHandler(logging.NullHandler())
        return app_logger

    try:
        DATA_HOME.mkdir(parents=True, exist_ok=True)
        file_handler = RotatingFileHandler(
            str(LOG_FILE),
            maxBytes=2 * 1024 * 1024,
            backupCount=2,
            encoding="utf-8",
        )
        formatter = logging.Formatter("%(asctime)s [%(levelname)s] [PID %(process)d] %(message)s")
        file_handler.setFormatter(formatter)
        app_logger.addHandler(file_handler)
    except OSError:
        app_logger.addHandler(logging.NullHandler())
    return app_logger


logger = setup_logging()


def ensure_directories():
    """Ensure required application directories exist."""
    PROFILES_DIR.mkdir(parents=True, exist_ok=True)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)


def strip_file_uri(raw: str) -> str:
    """Strips a leading file:// scheme and percent-decodes the path."""
    if not raw:
        return ""
    if raw.startswith("file://"):
        return urllib.parse.unquote(raw[7:])
    return raw


def time_to_minutes(time_str: str) -> int:
    """Parses an 'HH:mm' string safely into minutes since midnight [0, 1439]."""
    if not time_str:
        return 0
    try:
        parts = str(time_str).split(":")
        hh = int(parts[0])
        mm = int(parts[1]) if len(parts) > 1 else 0
        return (hh * 60 + mm) % 1440
    except Exception:
        return 0


def slugify_profile_id(raw: str, fallback_seed: str = "") -> str:
    """Produces a safe non-empty ASCII profile ID slug."""
    cleaned = re.sub(r"[^a-zA-Z0-9_\-]", "", (raw or "").strip().lower().replace(" ", "-"))
    cleaned = re.sub(r"-+", "-", cleaned).strip("-")
    if cleaned and VALID_PROFILE_ID_RE.match(cleaned):
        return cleaned
    seed = (fallback_seed or raw or "profile").encode("utf-8", errors="ignore")
    digest = hashlib.sha1(seed).hexdigest()[:8]
    return f"theme-{digest}"


def validate_existing_profile_id(profile_id: str) -> str:
    """Validates a profile ID against path traversal and invalid names."""
    if not profile_id or not VALID_PROFILE_ID_RE.match(profile_id):
        raise ValueError(f"Invalid profile ID: {profile_id!r}")
    profiles_root = PROFILES_DIR.resolve()
    cache_root = CACHE_DIR.resolve()
    profile_path = (PROFILES_DIR / f"{profile_id}.json").resolve()
    cache_path = (CACHE_DIR / profile_id).resolve()
    if profile_path.parent != profiles_root or cache_path.parent != cache_root:
        raise ValueError(f"Profile ID escapes storage directory: {profile_id!r}")
    return profile_id


def atomic_write_json(path: Path, data: Any) -> None:
    """Writes JSON atomically using a temporary file in the same directory and os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Optional[Path] = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=str(path.parent),
            prefix=".tmp_",
            suffix=".json",
            delete=False,
        ) as tmp:
            tmp_path = Path(tmp.name)
            json.dump(data, tmp, indent=2)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(str(tmp_path), str(path))
        tmp_path = None
    finally:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def find_magick_cmd() -> Optional[List[str]]:
    """Returns ['magick'] (ImageMagick 7) or ['convert'] (ImageMagick 6), or None."""
    if shutil.which("magick"):
        return ["magick"]
    if shutil.which("convert"):
        return ["convert"]
    return None


def _redact_argv(argv: List[str]) -> List[str]:
    """Redacts large --payload values before logging CLI invocations."""
    redacted: List[str] = []
    skip_next = False
    for arg in argv:
        if skip_next:
            redacted.append(f"<redacted:{len(arg)} chars>")
            skip_next = False
            continue
        if arg == "--payload":
            redacted.append(arg)
            skip_next = True
            continue
        if arg.startswith("--payload="):
            redacted.append(f"--payload=<redacted:{len(arg) - 10} chars>")
            continue
        redacted.append(arg)
    return redacted


def _is_jpeg_file(path: Path) -> bool:
    """Checks JPEG SOI magic bytes."""
    try:
        with open(path, "rb") as f:
            return f.read(2) == b"\xff\xd8"
    except OSError:
        return False


def _sha256_file(path: Path) -> bytes:
    """Computes SHA-256 digest using 64 KiB streaming reads."""
    hasher = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            hasher.update(chunk)
    return hasher.digest()


def json_output(status: str, command: str, data: Any = None, error: Optional[str] = None) -> NoReturn:
    """Prints a standard JSON response to stdout, logs to 9to5.log, and exits."""
    payload = {
        "status": status,
        "command": command,
        "data": data,
        "error": error
    }
    if status == "success":
        summary = str(data)
        if isinstance(data, dict):
            summary = {k: (v if k != "slots" else f"[{len(v)} slots]") for k, v in data.items()}
        logger.info("Command '%s' completed successfully: %s", command, summary)
    else:
        logger.error("Command '%s' failed with error: %s", command, error)
    print(json.dumps(payload, indent=2))
    sys.exit(0 if status == "success" else 1)


# ---------------------------------------------------------------------------
# Apple Dynamic Desktop Metadata & Plist Handlers
# ---------------------------------------------------------------------------

def parse_apple_xmp(xmp_str: str) -> Dict[str, Any]:
    """
    Parses XMP metadata containing apple_desktop tags and decodes
    the embedded Apple Binary Property Lists (bplist00).
    """
    result = {
        "has_apple_desktop": False,
        "mode": None,          # "solar", "h24", or "apr"
        "appearance": None,    # {"dark": dark_idx, "light": light_idx}
        "time_points": [],     # [{"time": "HH:mm", "frame_index": int}]
        "raw_plist": None
    }

    try:
        root = ET.fromstring(xmp_str)
    except Exception:
        return result

    ns = {
        "rdf": "http://www.w3.org/1999/02/22-rdf-syntax-ns#",
        "apple_desktop": "http://ns.apple.com/namespace/1.0/"
    }

    target_tags = ["solar", "h24", "apr"]
    for tag in target_tags:
        b64_val = None
        elem = root.find(f".//apple_desktop:{tag}", ns)
        if elem is not None and elem.text:
            b64_val = elem.text.strip()
        else:
            attr_name = f"{{{ns['apple_desktop']}}}{tag}"
            for desc in root.findall(".//rdf:Description", ns):
                if attr_name in desc.attrib:
                    b64_val = desc.attrib[attr_name].strip()
                    break

        if b64_val:
            try:
                plist_bytes = base64.b64decode(b64_val)
                parsed = plistlib.loads(plist_bytes)
                result["has_apple_desktop"] = True
                result["mode"] = tag
                result["raw_plist"] = parsed

                # 1. Appearance mapping
                if "ap" in parsed and isinstance(parsed["ap"], dict):
                    result["appearance"] = {
                        "dark": parsed["ap"].get("d", 0),
                        "light": parsed["ap"].get("l", 0)
                    }
                elif "d" in parsed and "l" in parsed:
                    result["appearance"] = {
                        "dark": parsed.get("d", 0),
                        "light": parsed.get("l", 0)
                    }

                # 2. Time-of-day clock mapping (h24: ti array)
                if "ti" in parsed and isinstance(parsed["ti"], list):
                    for entry in parsed["ti"]:
                        norm_t = entry.get("t", 0.0)  # 0.0 to 1.0 of 24h
                        frame_idx = entry.get("i", 0)
                        total_mins = int(round(norm_t * 1440.0)) % 1440
                        hh = total_mins // 60
                        mm = total_mins % 60
                        result["time_points"].append({
                            "time": f"{hh:02d}:{mm:02d}",
                            "frame_index": frame_idx
                        })

                # 3. Solar tracking mapping (solar: si array)
                elif "si" in parsed and isinstance(parsed["si"], list):
                    si_entries = parsed["si"]
                    count = len(si_entries)
                    azimuths: List[float] = []
                    for entry in si_entries:
                        z_val = entry.get("z")
                        if isinstance(z_val, (int, float)):
                            azimuths.append(float(z_val) % 360.0)

                    use_azimuth = False
                    if len(azimuths) == count and count > 0:
                        if count == 1:
                            use_azimuth = True
                        else:
                            sorted_az = sorted(azimuths)
                            max_gap = max(
                                (sorted_az[(i + 1) % count] - sorted_az[i]) % 360.0
                                for i in range(count)
                            )
                            spread = 360.0 - max_gap
                            use_azimuth = spread > 30.0

                    for idx, entry in enumerate(si_entries):
                        frame_idx = entry.get("i", idx)
                        if use_azimuth:
                            # Maps azimuth 0° -> 00:00, 90° -> 06:00, 180° -> 12:00, 270° -> 18:00
                            az = float(entry.get("z", 0.0)) % 360.0
                            total_mins = int(round((az / 360.0) * 1440.0)) % 1440
                        else:
                            total_mins = int(round((idx / max(1, count)) * 1440.0)) % 1440
                        hh = total_mins // 60
                        mm = total_mins % 60
                        result["time_points"].append({
                            "time": f"{hh:02d}:{mm:02d}",
                            "frame_index": frame_idx,
                            "altitude": entry.get("a", 0.0),
                            "azimuth": entry.get("z", 0.0)
                        })

                break
            except Exception:
                continue

    return result


def build_apple_dynamic_xmp(slots: List[Dict[str, Any]]) -> bytes:
    """
    Constructs an Apple-compatible dynamic desktop XMP packet with embedded
    binary plist (bplist00) mapping times of day (h24 'ti') to frame indices.
    """
    ti_list = []
    light_idx = 0
    dark_idx = max(0, len(slots) - 1)

    min_noon_dist = 1440
    min_midnight_dist = 1440

    for idx, slot in enumerate(slots):
        total_mins = time_to_minutes(slot.get("time", "12:00"))
        norm_t = round(total_mins / 1440.0, 6)
        ti_list.append({
            "t": norm_t,
            "i": idx
        })

        noon_dist = abs(total_mins - 720)
        if noon_dist < min_noon_dist:
            min_noon_dist = noon_dist
            light_idx = idx

        midnight_dist = min(total_mins, 1440 - total_mins)
        if midnight_dist < min_midnight_dist:
            min_midnight_dist = midnight_dist
            dark_idx = idx

    ti_list.sort(key=lambda x: x["t"])

    plist_data = {
        "ap": {"d": dark_idx, "l": light_idx},
        "ti": ti_list
    }

    binary_plist = plistlib.dumps(plist_data, fmt=plistlib.FMT_BINARY)
    b64_plist = base64.b64encode(binary_plist).decode("ascii")

    xmp_template = (
        '<?xpacket begin="" id="W5M0MpCehiHzreSzNTczkc9d"?>\n'
        '<x:xmpmeta xmlns:x="adobe:ns:meta/">\n'
        '  <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">\n'
        '    <rdf:Description xmlns:apple_desktop="http://ns.apple.com/namespace/1.0/"\n'
        '      rdf:about=""\n'
        f'      apple_desktop:h24="{b64_plist}"/>\n'
        '  </rdf:RDF>\n'
        '</x:xmpmeta>\n'
        '<?xpacket end="w"?>'
    )
    return xmp_template.encode("utf-8")


def inject_xmp_into_jpeg(src_jpeg: Path, dst_jpeg: Path, xmp_bytes: bytes):
    """
    Injects an APP1 XMP marker segment into a JPEG image so heif-enc
    automatically embeds it into the resulting HEIF container.
    Preserves leading APP0 segments and replaces any existing Adobe XMP APP1 segment.
    """
    payload = XMP_HEADER + xmp_bytes
    length = len(payload) + 2
    if length > 65535:
        raise ValueError(f"XMP payload too large for JPEG APP1 segment ({length} bytes > 65535)")
    app1_marker = b"\xff\xe1" + struct.pack(">H", length) + payload

    with open(src_jpeg, "rb") as f:
        data = f.read()

    if not data.startswith(b"\xff\xd8"):
        raise ValueError(f"{src_jpeg} is not a valid JPEG file")

    prefix_app0 = bytearray()
    kept_segments = bytearray()
    pos = 2
    data_len = len(data)
    inserted_after_app0 = False

    while pos < data_len:
        if data[pos] != 0xFF:
            break
        # Skip fill bytes (0xFF)
        while pos < data_len and data[pos] == 0xFF:
            pos += 1
        if pos >= data_len:
            break
        marker = data[pos]
        pos += 1

        # Start of Scan (SOS) or EOI: copy remainder verbatim
        if marker in (0xDA, 0xD9):
            kept_segments.extend(b"\xff" + bytes([marker]) + data[pos:])
            pos = data_len
            break

        # Standalone markers without length field (TEM, RST0-RST7)
        if marker == 0x01 or (0xD0 <= marker <= 0xD7):
            kept_segments.extend(b"\xff" + bytes([marker]))
            continue

        if pos + 2 > data_len:
            break
        seg_len = struct.unpack(">H", data[pos:pos + 2])[0]
        if seg_len < 2 or pos + seg_len > data_len:
            # Malformed segment: copy remainder safely from marker start
            kept_segments.extend(b"\xff" + bytes([marker]) + data[pos:])
            pos = data_len
            break

        seg_data = data[pos + 2:pos + seg_len]
        raw_seg = b"\xff" + bytes([marker]) + data[pos:pos + seg_len]
        pos += seg_len

        # Strip pre-existing Adobe XMP APP1 segment to prevent duplicates
        if marker == 0xE1 and seg_data.startswith(XMP_HEADER):
            continue

        # Keep leading APP0 (JFIF) before the new APP1 XMP segment
        if marker == 0xE0 and not inserted_after_app0 and not kept_segments:
            prefix_app0.extend(raw_seg)
            continue

        inserted_after_app0 = True
        kept_segments.extend(raw_seg)

    new_data = b"\xff\xd8" + bytes(prefix_app0) + app1_marker + bytes(kept_segments)
    with open(dst_jpeg, "wb") as f:
        f.write(new_data)


# ---------------------------------------------------------------------------
# HEIC Inspection, Unpacking, and Packing Commands
# ---------------------------------------------------------------------------

def _frame_sort_key(path: Path) -> Tuple[int, int, str]:
    """Natural numeric sort key for heif-convert and ffmpeg extracted frames."""
    name = path.name
    if name == "frame.jpg":
        return (0, 0, name)
    m = re.match(r"^frame-(\d+)\.jpg$", name)
    if m:
        return (1, int(m.group(1)), name)
    m = re.match(r"^ff_frame_(\d+)\.jpg$", name)
    if m:
        return (1, int(m.group(1)), name)
    m = re.match(r"^frame_(\d+)\.jpg$", name)
    if m:
        return (1, int(m.group(1)), name)
    return (2, 0, name)


def _xmp_sort_key(path: Path) -> Tuple[int, int, str]:
    """Natural numeric sort key for extracted .xmp sidecar files."""
    name = path.name
    m = re.search(r"(\d+)(?=\.xmp$)", name, re.IGNORECASE)
    if m:
        return (1, int(m.group(1)), name)
    return (0, 0, name)


def extract_xmp_from_file(file_path: Path) -> Optional[str]:
    """
    Extracts embedded XMP metadata directly from a file container using mmap
    scanning without loading multi-megabyte HEICs fully into RAM.
    Prefers the first XMP packet containing 'apple_desktop'.
    """
    patterns = (
        re.compile(rb"(<\?xpacket.*?<\?xpacket end=[\"\x27][rw][\"\x27]\?>)", re.DOTALL),
        re.compile(rb"(<x:xmpmeta.*?</x:xmpmeta>)", re.DOTALL),
    )
    try:
        file_size = file_path.stat().st_size
        if file_size == 0:
            return None
        first_packet: Optional[str] = None
        with open(file_path, "rb") as f:
            with mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as mm:
                for pat in patterns:
                    for m in pat.finditer(mm):
                        raw = m.group(0)
                        if b"apple_desktop" in raw:
                            xmp_str = raw.decode("utf-8", errors="ignore")
                            logger.info(
                                "Direct XMP scan extracted apple_desktop packet (%d bytes) from %s",
                                len(xmp_str), file_path.name
                            )
                            return xmp_str
                        if first_packet is None:
                            first_packet = raw.decode("utf-8", errors="ignore")
        if first_packet is not None:
            logger.info("Direct XMP scan extracted fallback packet (%d bytes) from %s", len(first_packet), file_path.name)
            return first_packet
    except Exception as e:
        logger.warning("Direct XMP scanning failed on %s: %s", file_path, e)
    return None


def extract_frames_from_heic(heic_path: Path, output_dir: Path) -> List[Path]:
    """
    Extracts all image frames from a HEIC container into a clean output_dir.
    Uses a temporary staging directory so partial failures or prior imports never
    duplicate frames or leak stale XMP files.
    """
    output_dir.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=str(output_dir.parent), prefix=".unpack_") as stage_str:
        stage_dir = Path(stage_str)
        frame_prefix = stage_dir / "frame.jpg"

        selected_frames: List[Path] = []
        heif_convert_ok = False
        try:
            logger.info("Attempting frame extraction via heif-convert: %s -> %s", heic_path, frame_prefix)
            proc = subprocess.run(
                ["heif-convert", "--with-xmp", "-q", "95", str(heic_path), str(frame_prefix)],
                capture_output=True,
                text=True,
                check=True,
            )
            logger.info("heif-convert succeeded. Output: %s", proc.stdout.strip())
            heif_convert_ok = True
        except subprocess.CalledProcessError as e:
            err_msg = (e.stderr or e.stdout or "").strip()
            logger.warning("heif-convert failed (exit %s): %s", e.returncode, err_msg)
        except Exception as e:
            logger.warning("heif-convert execution error: %s", e)

        if heif_convert_ok:
            selected_frames = sorted(
                list(stage_dir.glob("frame.jpg")) + list(stage_dir.glob("frame-*.jpg")),
                key=_frame_sort_key,
            )

        # Fallback to ffmpeg ONLY if heif-convert failed or produced 0 frames.
        # Clear any partial heif-convert frames first so outputs are never merged.
        if not selected_frames:
            for partial in list(stage_dir.glob("frame.jpg")) + list(stage_dir.glob("frame-*.jpg")):
                try:
                    partial.unlink()
                except OSError:
                    pass
            logger.info("Invoking ffmpeg fallback frame extraction for %s", heic_path)
            ff_pattern = stage_dir / "ff_frame_%03d.jpg"
            try:
                subprocess.run(
                    ["ffmpeg", "-y", "-i", str(heic_path), "-map", "0:v", "-q:v", "2", str(ff_pattern)],
                    capture_output=True,
                    text=True,
                    check=True,
                )
                logger.info("ffmpeg frame extraction finished successfully.")
                selected_frames = sorted(stage_dir.glob("ff_frame_*.jpg"), key=_frame_sort_key)
            except subprocess.CalledProcessError as e:
                err_msg = (e.stderr or "").strip()
                logger.error("ffmpeg fallback failed (exit %s): %s", e.returncode, err_msg[-400:])
            except Exception as e:
                logger.error("ffmpeg execution error: %s", e)

        if not selected_frames:
            return []

        # Clean destination directory before placing new normalized frames and XMP files
        if output_dir.exists():
            shutil.rmtree(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)

        pad_width = max(2, len(str(len(selected_frames) - 1)))
        normalized: List[Path] = []
        for idx, src_frame in enumerate(selected_frames):
            target = output_dir / f"frame_{idx:0{pad_width}d}.jpg"
            shutil.move(str(src_frame), str(target))
            normalized.append(target)

        for xmp_file in sorted(stage_dir.glob("*.xmp"), key=_xmp_sort_key):
            shutil.move(str(xmp_file), str(output_dir / xmp_file.name))

        logger.info("Normalized %d extracted frames in %s", len(normalized), output_dir)
        return normalized


def _generate_thumbnail(frame_path: Path, thumb_path: Path, magick_cmd: Optional[List[str]]) -> None:
    """Generates a 320x320 max thumbnail, falling back to a copy with warning on failure."""
    if magick_cmd:
        try:
            subprocess.run(
                magick_cmd + [str(frame_path), "-resize", "320x320>", str(thumb_path)],
                capture_output=True,
                text=True,
                check=True,
            )
            return
        except Exception as e:
            logger.warning("Thumbnail generation failed for %s: %s; falling back to copy", frame_path.name, e)
    else:
        logger.warning("ImageMagick not found; copying full-size frame as thumbnail for %s", frame_path.name)
    shutil.copy2(str(frame_path), str(thumb_path))


def cmd_parse_heic(args):
    """Inspects a HEIC container and extracts dynamic metadata without unpacking."""
    heic_path = Path(strip_file_uri(args.file)).resolve()
    if not heic_path.is_file():
        json_output("error", "parse-heic", error=f"File not found: {heic_path}")

    logger.info("Inspecting HEIC file: %s", heic_path)

    xmp_text = extract_xmp_from_file(heic_path)
    meta_result = parse_apple_xmp(xmp_text) if xmp_text else {"has_apple_desktop": False}

    image_count = 1
    try:
        probe = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v", "-show_entries", "stream=index", "-of", "csv=p=0", str(heic_path)],
            capture_output=True, text=True, check=True
        )
        lines = [line.strip() for line in probe.stdout.strip().split("\n") if line.strip()]
        if lines:
            image_count = len(lines)
    except Exception:
        try:
            info_proc = subprocess.run(["heif-info", str(heic_path)], capture_output=True, text=True, check=True)
            image_count = max(1, len(re.findall(r"image:\s+\d+x\d+\s+\(id=\d+\)", info_proc.stdout)))
        except Exception:
            image_count = 1

    summary = {
        "file": str(heic_path),
        "fileName": heic_path.name,
        "imageCount": image_count,
        "isDynamic": meta_result.get("has_apple_desktop", False),
        "mode": meta_result.get("mode"),
        "appearance": meta_result.get("appearance"),
        "timePoints": meta_result.get("time_points", [])
    }
    json_output("success", "parse-heic", data=summary)


def cmd_unpack_heic(args):
    """Unpacks all frames from a dynamic HEIC file into cache and creates a profile."""
    ensure_directories()
    raw_file = strip_file_uri(args.file)
    if not raw_file:
        json_output("error", "unpack-heic", error="No HEIC file path provided")
    heic_path = Path(raw_file).resolve()
    if not heic_path.is_file():
        json_output("error", "unpack-heic", error=f"File not found: {heic_path}")

    theme_name = (args.name or heic_path.stem.replace("_", " ").title()).strip() or heic_path.stem
    base_id = slugify_profile_id(theme_name, fallback_seed=heic_path.stem)
    theme_id = base_id
    suffix = 2
    while (PROFILES_DIR / f"{theme_id}.json").exists():
        theme_id = f"{base_id}-{suffix}"
        suffix += 1

    theme_cache = CACHE_DIR / theme_id
    logger.info("Unpacking HEIC '%s' to cache directory: %s", heic_path.name, theme_cache)

    # 1. Unpack frames using clean staging dir and natural numeric ordering
    normalized_frames = extract_frames_from_heic(heic_path, theme_cache)
    if not normalized_frames:
        json_output("error", "unpack-heic", error="No image frames could be extracted from HEIC container")

    # 2. Extract and parse dynamic XMP metadata (scan all extracted .xmp files first)
    meta: Dict[str, Any] = {"has_apple_desktop": False, "time_points": []}
    for xmp_file in sorted(theme_cache.glob("*.xmp"), key=_xmp_sort_key):
        try:
            candidate_text = xmp_file.read_text(encoding="utf-8", errors="ignore")
            candidate_meta = parse_apple_xmp(candidate_text)
            if candidate_meta.get("has_apple_desktop"):
                meta = candidate_meta
                logger.info("Found apple_desktop metadata in sidecar %s", xmp_file.name)
                break
        except Exception as e:
            logger.warning("Failed to parse sidecar XMP %s: %s", xmp_file.name, e)

    if not meta.get("has_apple_desktop"):
        xmp_text = extract_xmp_from_file(heic_path)
        if xmp_text:
            meta = parse_apple_xmp(xmp_text)

    logger.info(
        "Metadata extracted: mode=%s, timePoints=%d, appearance=%s",
        meta.get("mode"), len(meta.get("time_points", [])), meta.get("appearance")
    )

    # 3. Generate thumbnails in parallel
    thumbs_dir = theme_cache / "thumbs"
    thumbs_dir.mkdir(exist_ok=True)
    magick_cmd = find_magick_cmd()
    max_workers = min(4, max(1, os.cpu_count() or 2))
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = [
            pool.submit(_generate_thumbnail, f, thumbs_dir / f.name, magick_cmd)
            for f in normalized_frames
        ]
        for fut in futures:
            fut.result()

    # 4. Build timeline slots preserving any valid Apple frame_index -> time mappings
    slots: List[Dict[str, Any]] = []
    total_frames = len(normalized_frames)
    time_points = meta.get("time_points", [])
    appearance = meta.get("appearance") or {}

    frame_time_map: Dict[int, str] = {}
    for tp in time_points:
        fidx = tp.get("frame_index")
        tval = tp.get("time")
        if isinstance(fidx, int) and 0 <= fidx < total_frames and tval and fidx not in frame_time_map:
            frame_time_map[fidx] = tval

    for idx, frame_path in enumerate(normalized_frames):
        thumb_path = thumbs_dir / frame_path.name
        assigned_time = frame_time_map.get(idx)
        assigned_label = f"Frame {idx + 1}"

        if not assigned_time:
            if total_frames == 2:
                dark_idx = appearance.get("dark", 1)
                if idx == dark_idx:
                    assigned_time = "20:00"
                    assigned_label = "Night"
                else:
                    assigned_time = "08:00"
                    assigned_label = "Day"
            else:
                total_mins = int(round((idx / max(1, total_frames)) * 1440.0)) % 1440
                assigned_time = f"{total_mins // 60:02d}:{total_mins % 60:02d}"

        slots.append({
            "slotIndex": idx,
            "time": assigned_time,
            "imagePath": str(frame_path),
            "thumbPath": str(thumb_path),
            "label": assigned_label
        })

    slots.sort(key=lambda s: time_to_minutes(s["time"]))
    for new_idx, slot in enumerate(slots):
        slot["slotIndex"] = new_idx

    profile_data = {
        "id": theme_id,
        "name": theme_name,
        "version": "1.0",
        "source": "heic-import",
        "transitionDuration": 1500,
        "slots": slots
    }

    profile_file = PROFILES_DIR / f"{theme_id}.json"
    atomic_write_json(profile_file, profile_data)

    json_output("success", "unpack-heic", data={
        "profileId": theme_id,
        "profileFile": str(profile_file),
        "profile": profile_data
    })


def _convert_heic_first_frame_to_jpeg(src: Path, target_jpg: Path) -> None:
    """Extracts the first frame of a HEIC/HEIF file to JPEG using heif-convert, falling back to ImageMagick."""
    heif_err = ""
    try:
        with tempfile.TemporaryDirectory(dir=str(target_jpg.parent)) as tmp_str:
            tmp_out = Path(tmp_str) / "frame.jpg"
            subprocess.run(
                ["heif-convert", "-q", "95", str(src), str(tmp_out)],
                capture_output=True,
                text=True,
                check=True,
            )
            frames = sorted(
                list(Path(tmp_str).glob("frame.jpg")) + list(Path(tmp_str).glob("frame-*.jpg")),
                key=_frame_sort_key,
            )
            if frames:
                shutil.move(str(frames[0]), str(target_jpg))
                return
            heif_err = "heif-convert produced no output frames"
    except Exception as e:
        heif_err = str(e)

    magick_cmd = find_magick_cmd()
    if magick_cmd:
        subprocess.run(
            magick_cmd + [f"{src}[0]", str(target_jpg)],
            capture_output=True,
            text=True,
            check=True,
        )
        return
    raise RuntimeError(f"Failed to convert HEIC image {src.name}: {heif_err}")


def cmd_pack_heic(args):
    """Compiles profile timeline slots into a genuine Apple dynamic .heic file."""
    ensure_directories()
    profile_ref = (args.profile or "").strip()
    if not profile_ref:
        json_output("error", "pack-heic", error="Profile ID or path is empty")

    explicit_path = Path(strip_file_uri(profile_ref))
    if explicit_path.is_file() and (os.sep in profile_ref or profile_ref.endswith(".json")):
        profile_file = explicit_path
    else:
        try:
            validated_id = validate_existing_profile_id(profile_ref)
        except ValueError as e:
            if explicit_path.is_file():
                profile_file = explicit_path
            else:
                json_output("error", "pack-heic", error=str(e))
        else:
            profile_file = PROFILES_DIR / f"{validated_id}.json"
            if not profile_file.is_file():
                json_output("error", "pack-heic", error=f"Profile '{validated_id}' not found")

    with open(profile_file, "r", encoding="utf-8") as f:
        profile = json.load(f)

    slots = list(profile.get("slots", []))
    if not slots:
        json_output("error", "pack-heic", error="Profile has no time slots defined")

    slots.sort(key=lambda s: time_to_minutes(s.get("time", "12:00")))

    output_path = Path(strip_file_uri(args.output)).resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    quality = max(10, min(100, args.quality))

    xmp_bytes = build_apple_dynamic_xmp(slots)
    magick_cmd = find_magick_cmd()

    with tempfile.TemporaryDirectory() as tmpdir:
        input_jpegs: List[str] = []
        for idx, slot in enumerate(slots):
            raw_img = strip_file_uri(slot.get("imagePath", ""))
            if not raw_img:
                json_output("error", "pack-heic", error=f"Slot {idx + 1} has no image assigned")
            img_path = Path(raw_img)
            if not img_path.is_file():
                json_output("error", "pack-heic", error=f"Image file missing: {img_path}")

            target_jpg = Path(tmpdir) / f"input_{idx:03d}.jpg"
            if _is_jpeg_file(img_path):
                shutil.copy2(str(img_path), str(target_jpg))
            elif img_path.suffix.lower() in {".heic", ".heif"}:
                try:
                    _convert_heic_first_frame_to_jpeg(img_path, target_jpg)
                except subprocess.CalledProcessError as e:
                    err = (e.stderr or e.stdout or "").strip()
                    json_output("error", "pack-heic", error=f"Failed to convert {img_path.name}: {err}")
                except Exception as e:
                    json_output("error", "pack-heic", error=f"Failed to convert {img_path.name}: {e}")
            else:
                if not magick_cmd:
                    json_output(
                        "error",
                        "pack-heic",
                        error="ImageMagick ('magick' or 'convert') is required to convert non-JPEG images",
                    )
                try:
                    subprocess.run(
                        magick_cmd + [f"{img_path}[0]", str(target_jpg)],
                        capture_output=True,
                        text=True,
                        check=True,
                    )
                except FileNotFoundError:
                    json_output("error", "pack-heic", error=f"ImageMagick executable '{magick_cmd[0]}' not found")
                except subprocess.CalledProcessError as e:
                    err = (e.stderr or e.stdout or "").strip()
                    json_output("error", "pack-heic", error=f"Failed to convert {img_path.name}: {err}")

                if not target_jpg.is_file():
                    json_output("error", "pack-heic", error=f"Converted image was not created for {img_path.name}")

            if idx == 0:
                xmp_injected = Path(tmpdir) / "input_000_xmp.jpg"
                inject_xmp_into_jpeg(target_jpg, xmp_injected, xmp_bytes)
                input_jpegs.append(str(xmp_injected))
            else:
                input_jpegs.append(str(target_jpg))

        cmd = ["heif-enc", "-q", str(quality), "-o", str(output_path)] + input_jpegs
        try:
            subprocess.run(cmd, capture_output=True, text=True, check=True)
        except FileNotFoundError:
            json_output("error", "pack-heic", error="heif-enc not found; please install libheif-tools / libheif-examples")
        except subprocess.CalledProcessError as e:
            json_output("error", "pack-heic", error=f"heif-enc failed: {(e.stderr or e.stdout or '').strip()}")

    json_output("success", "pack-heic", data={
        "outputFile": str(output_path),
        "slotsCount": len(slots),
        "quality": quality
    })


# ---------------------------------------------------------------------------
# Profile Storage CRUD Commands
# ---------------------------------------------------------------------------

def cmd_list_profiles(_args):
    """Lists all available profiles."""
    ensure_directories()
    profiles = []
    for f in sorted(PROFILES_DIR.glob("*.json")):
        try:
            with open(f, "r", encoding="utf-8") as pf:
                data = json.load(pf)
                slots = data.get("slots", [])
                first_thumb = slots[0].get("thumbPath") if slots else None
                first_img = slots[0].get("imagePath") if slots else None
                profiles.append({
                    "id": data.get("id", f.stem),
                    "name": data.get("name", f.stem),
                    "slotCount": len(slots),
                    "preview": first_thumb or first_img,
                    "filePath": str(f)
                })
        except Exception:
            continue

    json_output("success", "list-profiles", data={"profiles": profiles})


def cmd_get_profile(args):
    """Retrieves a single profile by ID."""
    ensure_directories()
    try:
        profile_id = validate_existing_profile_id(args.id)
    except ValueError as e:
        json_output("error", "get-profile", error=str(e))

    profile_file = PROFILES_DIR / f"{profile_id}.json"
    if not profile_file.is_file():
        json_output("error", "get-profile", error=f"Profile '{profile_id}' does not exist")

    with open(profile_file, "r", encoding="utf-8") as f:
        data = json.load(f)

    json_output("success", "get-profile", data=data)


def cmd_save_profile(args):
    """Saves or updates a profile JSON atomically."""
    ensure_directories()
    try:
        profile_data = json.loads(args.payload)
    except Exception as e:
        json_output("error", "save-profile", error=f"Invalid JSON payload: {str(e)}")

    raw_id = args.id or profile_data.get("id")
    if not raw_id:
        json_output("error", "save-profile", error="Missing profile ID")

    profile_id = slugify_profile_id(raw_id, fallback_seed=profile_data.get("name", ""))
    try:
        profile_id = validate_existing_profile_id(profile_id)
    except ValueError as e:
        json_output("error", "save-profile", error=str(e))

    profile_data["id"] = profile_id
    profile_file = PROFILES_DIR / f"{profile_id}.json"
    atomic_write_json(profile_file, profile_data)

    json_output("success", "save-profile", data={"id": profile_id, "file": str(profile_file)})


def cmd_sync_lockscreen(args):
    """Syncs 9to5 configuration into kscreenlockerrc for lock screen / wake-from-sleep parity."""
    base_cmd = ["kwriteconfig6", "--file", "kscreenlockerrc"]
    grp = ["--group", "Greeter", "--group", "Wallpaper", "--group", "org.kde.plasma.9to5", "--group", "General"]

    commands = [
        base_cmd + ["--group", "Greeter", "--key", "WallpaperPlugin", "org.kde.plasma.9to5"]
    ]
    if args.profile:
        commands.append(base_cmd + grp + ["--key", "ActiveProfile", str(args.profile)])
    if args.fill_mode is not None:
        commands.append(base_cmd + grp + ["--key", "FillMode", str(args.fill_mode)])
    if args.transitions is not None:
        val = "true" if str(args.transitions).lower() in ["true", "1", "yes"] else "false"
        commands.append(base_cmd + grp + ["--key", "EnableTransitions", val])
    if args.duration is not None:
        commands.append(base_cmd + grp + ["--key", "TransitionDuration", str(args.duration)])
    if args.fallback_color:
        commands.append(base_cmd + grp + ["--key", "FallbackColor", str(args.fallback_color)])
    if args.revision is not None:
        commands.append(base_cmd + grp + ["--key", "ProfileRevision", str(args.revision)])

    for cmd in commands:
        res = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if res.returncode != 0:
            err_msg = (res.stderr or res.stdout or "").strip()
            json_output(
                "error",
                "sync-lockscreen",
                error=f"kwriteconfig6 failed (exit {res.returncode}): {err_msg}"
            )

    json_output("success", "sync-lockscreen", data={"synced": True})


def _resolve_sddm_theme_dir(
    etc_conf: Optional[Path] = None,
    etc_conf_d: Optional[Path] = None,
    lib_conf_d: Optional[Path] = None,
    default_themes_base: Optional[Path] = None,
) -> Optional[Path]:
    """Resolves the active SDDM theme directory by reading INI configs directly in Python."""
    etc_conf = etc_conf if etc_conf is not None else Path("/etc/sddm.conf")
    etc_conf_d = etc_conf_d if etc_conf_d is not None else Path("/etc/sddm.conf.d")
    lib_conf_d = lib_conf_d if lib_conf_d is not None else Path("/usr/lib/sddm/sddm.conf.d")
    theme_dir_base = default_themes_base if default_themes_base is not None else Path("/usr/share/sddm/themes")

    config_files: List[Path] = []
    if etc_conf.is_file():
        config_files.append(etc_conf)
    if etc_conf_d.is_dir():
        config_files.extend(sorted(etc_conf_d.glob("*.conf"), reverse=True))
    if lib_conf_d.is_dir():
        config_files.extend(sorted(lib_conf_d.glob("*.conf"), reverse=True))

    theme_name = ""
    theme_dir_found = False

    for cfg in config_files:
        parser = configparser.ConfigParser(interpolation=None, strict=False)
        try:
            read_ok = parser.read(str(cfg), encoding="utf-8")
        except Exception:
            continue
        if not read_ok or not parser.has_section("Theme"):
            continue

        if not theme_name:
            val = parser.get("Theme", "Current", fallback="").strip()
            if val:
                theme_name = val
        if not theme_dir_found:
            dir_val = parser.get("Theme", "ThemeDir", fallback="").strip()
            if dir_val:
                theme_dir_base = Path(dir_val)
                theme_dir_found = True

        if theme_name and theme_dir_found:
            break

    if not theme_name:
        theme_name = "breeze"

    candidate = theme_dir_base / theme_name
    if candidate.is_dir():
        return candidate
    return None


def _find_boot_image_in_dir(boot_dir: Path) -> Optional[Path]:
    """Returns the first boot.* image file in boot_dir if present."""
    if not boot_dir.is_dir():
        return None
    for candidate in sorted(boot_dir.glob("boot.*")):
        if candidate.is_file() and candidate.suffix.lower() != ".txt":
            return candidate
    return None


def _recover_boot_image_by_hash(boot_img: Path, search_roots: List[Path]) -> str:
    """Finds a file matching boot_img size & SHA-256 without double-scanning nested roots."""
    try:
        boot_sz = boot_img.stat().st_size
    except OSError:
        return ""

    boot_hash: Optional[bytes] = None
    seen_files = set()

    for scan_dir in search_roots:
        if not scan_dir.is_dir():
            continue
        for f in scan_dir.rglob("*"):
            if not f.is_file():
                continue
            try:
                resolved = f.resolve()
                if resolved in seen_files:
                    continue
                seen_files.add(resolved)
                if f.stat().st_size != boot_sz:
                    continue
                if boot_hash is None:
                    boot_hash = _sha256_file(boot_img)
                if _sha256_file(f) == boot_hash:
                    return str(f)
            except OSError:
                continue
    return ""


def cmd_get_boot_wallpaper(args):
    """Returns the active boot wallpaper image path."""
    raw = ""
    plasmalogin_conf = Path("/etc/plasmalogin.conf")
    if plasmalogin_conf.is_file():
        res = subprocess.run([
            "kreadconfig6",
            "--file", str(plasmalogin_conf),
            "--group", "Greeter",
            "--group", "Wallpaper",
            "--group", "org.kde.image",
            "--group", "General",
            "--key", "Image"
        ], capture_output=True, text=True, check=False)
        raw = (res.stdout or "").strip()

    if "9to5-boot" not in raw:
        sddm_theme_dir = _resolve_sddm_theme_dir()
        if sddm_theme_dir is not None:
            theme_user_conf = sddm_theme_dir / "theme.conf.user"
            if theme_user_conf.is_file():
                sddm_res = subprocess.run([
                    "kreadconfig6",
                    "--file", str(theme_user_conf),
                    "--group", "General",
                    "--key", "background"
                ], capture_output=True, text=True, check=False)
                sddm_raw = (sddm_res.stdout or "").strip()
                if "9to5-boot" in sddm_raw:
                    raw = sddm_raw

    image_path = ""
    if "9to5-boot" in raw:
        boot_dir = Path("/usr/share/wallpapers/9to5-boot")
        # 1. System-level marker written alongside boot image
        sys_marker = boot_dir / "source_path.txt"
        if sys_marker.is_file():
            try:
                candidate = sys_marker.read_text(encoding="utf-8").strip()
                if candidate and Path(candidate).is_file():
                    image_path = candidate
            except Exception as e:
                logger.warning("Failed to read system source marker: %s", e)

        # 2. Legacy user marker
        if not image_path:
            raw_marker = strip_file_uri(args.user_marker or str(DATA_HOME / "boot_wallpaper_marker.txt"))
            marker = Path(raw_marker)
            if marker.is_file():
                try:
                    candidate = marker.read_text(encoding="utf-8").strip()
                    if candidate and Path(candidate).is_file():
                        image_path = candidate
                except Exception:
                    pass

        # 3. Single-pass content matching recovery
        if not image_path:
            boot_img: Optional[Path] = None
            raw_path = strip_file_uri(raw)
            if raw_path and Path(raw_path).is_absolute() and Path(raw_path).is_file():
                boot_img = Path(raw_path)
            if boot_img is None:
                boot_img = _find_boot_image_in_dir(boot_dir)

            if boot_img is not None and boot_img.is_file():
                image_path = _recover_boot_image_by_hash(boot_img, [CACHE_DIR, DATA_HOME])
                if image_path and not _is_pkexec_root():
                    try:
                        raw_marker = strip_file_uri(args.user_marker or str(DATA_HOME / "boot_wallpaper_marker.txt"))
                        m_path = Path(raw_marker)
                        m_path.parent.mkdir(parents=True, exist_ok=True)
                        m_path.write_text(image_path, encoding="utf-8")
                    except Exception:
                        pass

    json_output("success", "get-boot-wallpaper", data={"imagePath": image_path})


def _prepare_boot_image(src: Path, target_dir: Path) -> Path:
    """Copies image (or converts HEIC/HEIF frame 0 to JPEG) into target_dir."""
    ext = src.suffix.lower() if src.suffix else ".jpg"
    if ext in {".heic", ".heif"}:
        target_img = target_dir / "boot.jpg"
        _convert_heic_first_frame_to_jpeg(src, target_img)
        return target_img

    target_img = target_dir / f"boot{ext}"
    shutil.copy2(str(src), str(target_img))
    return target_img


def cmd_set_boot_wallpaper(args):
    """Copies chosen image to system wallpaper path and updates /etc/plasmalogin.conf and SDDM theme config."""
    raw_src = strip_file_uri(args.image)
    if not raw_src:
        json_output("error", "set-boot-wallpaper", error="No image path provided")
    selected_path = os.path.normpath(os.path.abspath(raw_src))
    src = Path(selected_path).resolve()
    if not src.is_file():
        json_output("error", "set-boot-wallpaper", error=f"Image file '{src}' does not exist")

    target_dir = Path("/usr/share/wallpapers/9to5-boot")
    target_dir.mkdir(parents=True, exist_ok=True)
    # Remove stale boot.* images so old extensions don't linger
    for old_file in target_dir.glob("boot.*"):
        if old_file.is_file():
            try:
                old_file.unlink()
            except OSError:
                pass

    target_img = _prepare_boot_image(src, target_dir)
    target_img.chmod(0o644)
    target_dir.chmod(0o755)

    # Write world-readable system-level source marker (preserve selected path before symlink resolution)
    try:
        sys_marker = target_dir / "source_path.txt"
        sys_marker.write_text(selected_path, encoding="utf-8")
        sys_marker.chmod(0o644)
    except Exception as e:
        logger.warning("Failed to write system source marker: %s", e)

    plasmalogin_conf = Path("/etc/plasmalogin.conf")
    res = subprocess.run([
        "kwriteconfig6",
        "--file", str(plasmalogin_conf),
        "--group", "Greeter",
        "--group", "Wallpaper",
        "--group", "org.kde.image",
        "--group", "General",
        "--key", "Image",
        f"file://{target_img}"
    ], capture_output=True, text=True, check=False)
    if res.returncode == 0 and plasmalogin_conf.is_file():
        try:
            plasmalogin_conf.chmod(0o644)
        except OSError as e:
            logger.warning("Failed to chmod /etc/plasmalogin.conf: %s", e)

    sddm_res = None
    sddm_theme_dir = _resolve_sddm_theme_dir()
    if sddm_theme_dir is not None:
        theme_user_conf = sddm_theme_dir / "theme.conf.user"
        sddm_res = subprocess.run([
            "kwriteconfig6",
            "--file", str(theme_user_conf),
            "--group", "General",
            "--key", "background",
            str(target_img)
        ], capture_output=True, text=True, check=False)
        if sddm_res.returncode == 0:
            subprocess.run([
                "kwriteconfig6",
                "--file", str(theme_user_conf),
                "--group", "General",
                "--key", "type",
                "image"
            ], capture_output=True, text=True, check=False)
            if theme_user_conf.is_file():
                try:
                    theme_user_conf.chmod(0o644)
                except OSError as e:
                    logger.warning("Failed to chmod %s: %s", theme_user_conf, e)

    # Never write/chown user-controlled marker paths while running as root via pkexec.
    if args.user_marker and not _is_pkexec_root():
        raw_marker = strip_file_uri(args.user_marker)
        try:
            m_path = Path(raw_marker)
            m_path.parent.mkdir(parents=True, exist_ok=True)
            m_path.write_text(selected_path, encoding="utf-8")
            m_path.chmod(0o644)
        except Exception as e:
            logger.warning("Failed to write user marker: %s", e)

    if res.returncode != 0:
        json_output(
            "error",
            "set-boot-wallpaper",
            error=f"kwriteconfig6 failed (exit {res.returncode}): {(res.stderr or '').strip()}"
        )
    if sddm_res is not None and sddm_res.returncode != 0:
        json_output(
            "error",
            "set-boot-wallpaper",
            error=f"SDDM kwriteconfig6 failed (exit {sddm_res.returncode}): {(sddm_res.stderr or '').strip()}"
        )

    json_output("success", "set-boot-wallpaper", data={
        "source": selected_path,
        "target": str(target_img),
        "configUpdated": True
    })


def cmd_remove_boot_wallpaper(args):
    """Removes 9to5 boot wallpaper from /etc/plasmalogin.conf, SDDM theme config, and system dir."""
    res_returncode = 0
    res_stderr = ""
    plasmalogin_conf = Path("/etc/plasmalogin.conf")
    if plasmalogin_conf.is_file():
        res = subprocess.run([
            "kwriteconfig6",
            "--file", str(plasmalogin_conf),
            "--group", "Greeter",
            "--group", "Wallpaper",
            "--group", "org.kde.image",
            "--group", "General",
            "--key", "Image",
            "--delete"
        ], capture_output=True, text=True, check=False)
        res_returncode = res.returncode
        res_stderr = (res.stderr or "").strip()
        if res.returncode == 0 and plasmalogin_conf.is_file():
            try:
                plasmalogin_conf.chmod(0o644)
            except OSError:
                pass

    sddm_res = None
    sddm_theme_dir = _resolve_sddm_theme_dir()
    if sddm_theme_dir is not None:
        theme_user_conf = sddm_theme_dir / "theme.conf.user"
        if theme_user_conf.is_file():
            sddm_res = subprocess.run([
                "kwriteconfig6",
                "--file", str(theme_user_conf),
                "--group", "General",
                "--key", "background",
                "--delete"
            ], capture_output=True, text=True, check=False)
            if sddm_res.returncode == 0:
                subprocess.run([
                    "kwriteconfig6",
                    "--file", str(theme_user_conf),
                    "--group", "General",
                    "--key", "type",
                    "--delete"
                ], capture_output=True, text=True, check=False)
                if theme_user_conf.is_file():
                    try:
                        theme_user_conf.chmod(0o644)
                    except OSError:
                        pass

    target_dir = Path("/usr/share/wallpapers/9to5-boot")
    if target_dir.exists():
        try:
            shutil.rmtree(str(target_dir))
        except Exception as e:
            logger.warning("Failed to remove target_dir '%s': %s", target_dir, e)

    # Never unlink user-supplied paths while running as root via pkexec.
    if args.user_marker and not _is_pkexec_root():
        raw_marker = strip_file_uri(args.user_marker)
        try:
            m_path = Path(raw_marker)
            if m_path.is_file():
                m_path.unlink()
        except Exception as e:
            logger.warning("Failed to remove user marker '%s': %s", raw_marker, e)

    if res_returncode != 0:
        json_output(
            "error",
            "remove-boot-wallpaper",
            error=f"kwriteconfig6 failed (exit {res_returncode}): {res_stderr}"
        )
    if sddm_res is not None and sddm_res.returncode != 0:
        json_output(
            "error",
            "remove-boot-wallpaper",
            error=f"SDDM kwriteconfig6 failed (exit {sddm_res.returncode}): {(sddm_res.stderr or '').strip()}"
        )

    json_output("success", "remove-boot-wallpaper", data={
        "removed": True,
        "configUpdated": True
    })


def cmd_clear_boot_marker(_args):
    """Unprivileged cleanup for the legacy user boot wallpaper marker file."""
    marker_path = DATA_HOME / "boot_wallpaper_marker.txt"
    removed = False
    if marker_path.is_file():
        marker_path.unlink()
        removed = True
    json_output("success", "clear-boot-marker", data={"removed": removed})


def cmd_delete_profile(args):
    """Deletes a profile and cleans its cache directory safely."""
    ensure_directories()
    try:
        profile_id = validate_existing_profile_id(args.id)
    except ValueError as e:
        json_output("error", "delete-profile", error=str(e))

    profile_file = PROFILES_DIR / f"{profile_id}.json"
    deleted_files = []

    existing_profiles = [p for p in PROFILES_DIR.glob("*.json") if p.is_file()]
    if len(existing_profiles) <= 1 and profile_file.is_file():
        json_output("error", "delete-profile", error="Cannot delete the last remaining preset")

    if profile_file.is_file():
        profile_file.unlink()
        deleted_files.append(str(profile_file))

    cache_dir = CACHE_DIR / profile_id
    if cache_dir.is_dir():
        shutil.rmtree(cache_dir, ignore_errors=True)
        deleted_files.append(str(cache_dir))

    json_output("success", "delete-profile", data={"id": profile_id, "deleted": deleted_files})


def cmd_init_defaults(args):
    """Initializes standard folders and generates a starter default profile if absent."""
    ensure_directories()
    default_id = "default-aurora"
    default_file = PROFILES_DIR / f"{default_id}.json"
    force = getattr(args, "force", False)

    if default_file.is_file() and not force:
        try:
            existing = json.loads(default_file.read_text(encoding="utf-8"))
            if isinstance(existing, dict) and existing.get("slots"):
                json_output("success", "init-defaults", data={
                    "profileId": default_id,
                    "profileFile": str(default_file),
                    "profile": existing,
                    "preserved": True
                })
        except Exception:
            logger.warning("Existing %s was unreadable; regenerating defaults", default_file)

    magick_cmd = find_magick_cmd()
    if not magick_cmd:
        json_output(
            "error",
            "init-defaults",
            error="ImageMagick ('magick' or 'convert') is required to generate the default wallpaper profile",
        )

    theme_cache = CACHE_DIR / default_id
    theme_cache.mkdir(parents=True, exist_ok=True)
    thumbs_dir = theme_cache / "thumbs"
    thumbs_dir.mkdir(exist_ok=True)

    stages = [
        {"time": "06:00", "label": "Morning", "color1": "#3a6073", "color2": "#3a7bd5"},
        {"time": "12:00", "label": "Day", "color1": "#2193b0", "color2": "#6dd5ed"},
        {"time": "18:00", "label": "Evening", "color1": "#1f1c2c", "color2": "#4e4376"},
        {"time": "22:00", "label": "Night", "color1": "#0b132b", "color2": "#1c2541"}
    ]

    slots = []
    for idx, stage in enumerate(stages):
        img_name = f"stage_{idx:02d}.jpg"
        img_path = theme_cache / img_name
        thumb_path = thumbs_dir / img_name

        if force or not img_path.is_file():
            subprocess.run(
                magick_cmd + [
                    "-size", "1920x1080",
                    f"gradient:{stage['color1']}-{stage['color2']}",
                    str(img_path)
                ],
                check=True,
            )

        if force or not thumb_path.is_file():
            subprocess.run(
                magick_cmd + [
                    str(img_path), "-resize", "320x180^",
                    "-gravity", "center", "-extent", "320x180",
                    str(thumb_path)
                ],
                check=True,
            )

        slots.append({
            "slotIndex": idx,
            "time": stage["time"],
            "label": stage["label"],
            "imagePath": str(img_path),
            "thumbPath": str(thumb_path)
        })

    profile_data = {
        "id": default_id,
        "name": "Default Day & Night",
        "version": "1.0",
        "source": "builtin-default",
        "transitionDuration": 1500,
        "slots": slots
    }

    atomic_write_json(default_file, profile_data)

    json_output("success", "init-defaults", data={
        "profileId": default_id,
        "profileFile": str(default_file),
        "profile": profile_data
    })


# ---------------------------------------------------------------------------
# Automated Self-Test Suite
# ---------------------------------------------------------------------------

def cmd_self_test(_args):
    """Runs automated verification tests across all core functionality."""
    print("Running 9to5 Wallpaper Helper Self-Test...")
    magick_cmd = find_magick_cmd()
    if not magick_cmd:
        raise RuntimeError("ImageMagick ('magick' or 'convert') is required for self-test")

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)

        # Test 1: Binary Plist Generation & Parsing (h24)
        test_slots = [
            {"time": "06:00", "label": "Morning"},
            {"time": "12:00", "label": "Noon"},
            {"time": "18:00", "label": "Sunset"},
            {"time": "23:00", "label": "Night"}
        ]
        xmp_bytes = build_apple_dynamic_xmp(test_slots)
        assert b"apple_desktop:h24" in xmp_bytes, "XMP must contain apple_desktop:h24"
        parsed = parse_apple_xmp(xmp_bytes.decode("utf-8"))
        assert parsed["has_apple_desktop"] is True, "Parsed XMP must identify apple_desktop"
        assert parsed["mode"] == "h24", f"Expected mode h24, got {parsed['mode']}"
        assert len(parsed["time_points"]) == 4, f"Expected 4 time points, got {len(parsed['time_points'])}"
        print(" [PASS] 1. Apple Dynamic XMP (h24) & Binary Plist (bplist00) round-trip verified.")

        # Test 2: JPEG APP1 XMP Injection
        dummy_jpg = tmp_path / "dummy.jpg"
        dummy_xmp_jpg = tmp_path / "dummy_xmp.jpg"
        dummy_xmp_jpg2 = tmp_path / "dummy_xmp2.jpg"
        subprocess.run(magick_cmd + ["-size", "200x200", "xc:red", str(dummy_jpg)], check=True)
        inject_xmp_into_jpeg(dummy_jpg, dummy_xmp_jpg, xmp_bytes)
        inject_xmp_into_jpeg(dummy_xmp_jpg, dummy_xmp_jpg2, xmp_bytes)
        assert dummy_xmp_jpg2.read_bytes().count(XMP_HEADER) == 1, "Re-injection must not duplicate XMP APP1"
        print(" [PASS] 2. JPEG APP1 XMP segment injection & replacement verified.")

        # Test 3: Multi-frame HEIC compilation with heif-enc (12 frames for ordering check)
        inputs: List[str] = []
        for i in range(12):
            f_path = tmp_path / f"in_{i:02d}.jpg"
            r_val = i * 20
            subprocess.run(magick_cmd + ["-size", "64x64", f"xc:rgb({r_val},0,0)", str(f_path)], check=True)
            if i == 0:
                inj = tmp_path / "in_00_xmp.jpg"
                inject_xmp_into_jpeg(f_path, inj, xmp_bytes)
                inputs.append(str(inj))
            else:
                inputs.append(str(f_path))

        out_heic = tmp_path / "test_dynamic.heic"
        subprocess.run(["heif-enc", "-q", "90", "-o", str(out_heic)] + inputs, check=True)
        assert out_heic.is_file(), "Compiled HEIC must exist"

        info_out = subprocess.check_output(["heif-info", str(out_heic)]).decode()
        assert "XMP" in info_out, "Compiled HEIC must preserve embedded XMP"
        print(" [PASS] 3. Multi-frame (12-frame) HEIC packaging with heif-enc verified.")

        # Test 4: Dynamic HEIC extraction preserving natural frame order & metadata
        out_dir = tmp_path / "extracted"
        frames = extract_frames_from_heic(out_heic, out_dir)
        assert len(frames) == 12, f"Expected 12 frames, got {len(frames)}"
        extracted_xmps = sorted(out_dir.glob("*.xmp"), key=_xmp_sort_key)
        assert len(extracted_xmps) > 0, "Extracted XMP must exist"
        extracted_meta = parse_apple_xmp(extracted_xmps[0].read_text(encoding="utf-8", errors="ignore"))
        assert extracted_meta["has_apple_desktop"] is True, "Extracted XMP must contain apple_desktop"
        r_values = []
        for frame in frames:
            px = subprocess.check_output(
                magick_cmd + [str(frame), "-crop", "1x1+32+32", "+repage", "-format", "%[fx:int(255*r)]", "info:"],
                text=True,
            ).strip()
            r_values.append(int(px))
        assert r_values == sorted(r_values), f"Extracted frames out of order: {r_values}"
        print(" [PASS] 4. Dynamic HEIC 12-frame extraction, natural ordering, and metadata verified.")

    print("\nALL SELF-TESTS PASSED SUCCESSFULLY.")
    sys.exit(0)


def cmd_log(args):
    """Appends an event log message from QML or external callers."""
    level = (args.level or "INFO").upper()
    msg = args.message or ""
    source = args.source or "QML"
    level_map = {
        "DEBUG": logger.debug,
        "INFO": logger.info,
        "WARN": logger.warning,
        "WARNING": logger.warning,
        "ERROR": logger.error,
    }
    log_func = level_map.get(level, logger.info)
    log_func("[%s] %s", source, msg)
    json_output("success", "log", data={"logged": True})


# ---------------------------------------------------------------------------
# CLI Argument Router
# ---------------------------------------------------------------------------

def main():
    logger.info("CLI Invoked: argv=%s", _redact_argv(sys.argv))
    parser = argparse.ArgumentParser(description="9to5 Wallpaper Helper CLI")
    subparsers = parser.add_subparsers(dest="command", required=True)

    # log
    p_log = subparsers.add_parser("log", help="Log a message to 9to5.log")
    p_log.add_argument("--message", required=True, help="Message text to log")
    p_log.add_argument("--level", default="INFO", help="Log level (DEBUG, INFO, WARN, ERROR)")
    p_log.add_argument("--source", default="QML", help="Source identifier")
    p_log.set_defaults(func=cmd_log)

    # parse-heic
    p_parse = subparsers.add_parser("parse-heic", help="Inspect a dynamic HEIC file")
    p_parse.add_argument("file", help="Path to .heic file")
    p_parse.set_defaults(func=cmd_parse_heic)

    # unpack-heic
    p_unpack = subparsers.add_parser("unpack-heic", help="Extract frames and metadata from HEIC")
    p_unpack.add_argument("file", help="Path to .heic file")
    p_unpack.add_argument("--name", help="Optional friendly name for theme")
    p_unpack.set_defaults(func=cmd_unpack_heic)

    # pack-heic
    p_pack = subparsers.add_parser("pack-heic", help="Compile profile slots into dynamic HEIC")
    p_pack.add_argument("--profile", required=True, help="Profile ID to compile")
    p_pack.add_argument("-o", "--output", required=True, help="Output .heic path")
    p_pack.add_argument("--quality", type=int, default=85, help="JPEG/HEIC quality factor (1-100)")
    p_pack.set_defaults(func=cmd_pack_heic)

    # list-profiles
    p_list = subparsers.add_parser("list-profiles", help="List all saved wallpaper profiles")
    p_list.set_defaults(func=cmd_list_profiles)

    # get-profile
    p_get = subparsers.add_parser("get-profile", help="Get a specific profile JSON")
    p_get.add_argument("id", help="Profile ID")
    p_get.set_defaults(func=cmd_get_profile)

    # save-profile
    p_save = subparsers.add_parser("save-profile", help="Save a profile JSON")
    p_save.add_argument("id", nargs="?", help="Profile ID")
    p_save.add_argument("--payload", required=True, help="Profile JSON payload string")
    p_save.set_defaults(func=cmd_save_profile)

    # delete-profile
    p_del = subparsers.add_parser("delete-profile", help="Delete a profile and its cached files")
    p_del.add_argument("id", help="Profile ID")
    p_del.set_defaults(func=cmd_delete_profile)

    # init-defaults
    p_init = subparsers.add_parser("init-defaults", help="Initialize folders and default profile")
    p_init.add_argument("--force", action="store_true", help="Regenerate default profile even if it exists")
    p_init.set_defaults(func=cmd_init_defaults)

    # self-test
    p_test = subparsers.add_parser("self-test", help="Run self-test verification suite")
    p_test.set_defaults(func=cmd_self_test)

    # sync-lockscreen
    p_sync = subparsers.add_parser("sync-lockscreen", help="Synchronize settings to kscreenlockerrc")
    p_sync.add_argument("--profile", help="Active Profile ID")
    p_sync.add_argument("--fill-mode", type=int, help="Image Fill Mode")
    p_sync.add_argument("--transitions", help="Enable Transitions")
    p_sync.add_argument("--duration", type=int, help="Transition Duration in ms")
    p_sync.add_argument("--fallback-color", help="Fallback Background Color")
    p_sync.add_argument("--revision", type=int, help="Profile revision")
    p_sync.set_defaults(func=cmd_sync_lockscreen)

    # get-boot-wallpaper
    p_get_boot = subparsers.add_parser("get-boot-wallpaper", help="Get current boot wallpaper path")
    p_get_boot.add_argument("--user-marker", help="Path to user boot wallpaper marker file")
    p_get_boot.set_defaults(func=cmd_get_boot_wallpaper)

    # set-boot-wallpaper
    p_set_boot = subparsers.add_parser("set-boot-wallpaper", help="Set chosen image as boot wallpaper")
    p_set_boot.add_argument("image", help="Source image path")
    p_set_boot.add_argument("--user-marker", help="Path to user boot wallpaper marker file (non-root only)")
    p_set_boot.set_defaults(func=cmd_set_boot_wallpaper)

    # remove-boot-wallpaper
    p_remove_boot = subparsers.add_parser("remove-boot-wallpaper", help="Remove boot wallpaper configuration")
    p_remove_boot.add_argument("--user-marker", help="Path to user boot wallpaper marker file (non-root only)")
    p_remove_boot.set_defaults(func=cmd_remove_boot_wallpaper)

    # clear-boot-marker
    p_clear_marker = subparsers.add_parser("clear-boot-marker", help="Remove legacy user boot wallpaper marker file")
    p_clear_marker.set_defaults(func=cmd_clear_boot_marker)

    args = parser.parse_args()
    try:
        args.func(args)
    except Exception as e:
        logger.exception("Unhandled exception in command '%s': %s", args.command, e)
        json_output("error", args.command, error=str(e))


if __name__ == "__main__":
    main()
