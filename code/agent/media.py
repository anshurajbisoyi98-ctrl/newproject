"""Turn ad media into a few labelled JPEGs that a vision model can read.

Media files are untrusted data. They are only decoded, every external tool runs
from an argument list with a timeout, and ffmpeg may open nothing but plain
container files (a playlist renamed to .mp4 cannot pull in other files).

Public functions: resolve_media, contact_sheets, prepare_images, ocr.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import math
import os
import re
import shutil
import subprocess
import tempfile
import unicodedata
from functools import lru_cache
from pathlib import Path

try:
    from PIL import Image, ImageDraw, ImageFont, ImageOps
except ImportError:  # the module still imports; image functions return nothing
    Image = None

log = logging.getLogger(__name__)

DEFAULT_CACHE = Path(__file__).resolve().parents[2] / ".cache" / "media"
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".webm", ".mkv"}

MAX_IMAGES = 3  # the vision model accepts three images a request
MAX_SIDE = 1600
MAX_BYTES = 1_500_000
MAX_PIXELS = 60_000_000
MAX_UPSCALE = 2.0
FRAME_STEP_MS = 400  # densest useful spacing before the frame cap applies
TOOL_TIMEOUT_S = 180
OCR_MIN_CONFIDENCE = 50
CACHE_VERSION = "2"  # bump when rendering changes

_SAFE_INPUT = [
    "-protocol_whitelist", "file",
    "-format_whitelist", "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm",
]


# --- paths -----------------------------------------------------------------

def _natural(path: Path) -> list:
    return [int(p) if p.isdigit() else p.lower() for p in re.split(r"(\d+)", path.name)]


def resolve_media(media_path, dataset_dir) -> list[Path]:
    """Return the existing media files an ad refers to, in card order.

    ads.sqlite stores a carousel as newline-separated paths. A path to one card
    means only that card played, so its siblings are never added. Directories,
    glob patterns, sequences, JSON lists and a stem whose cards are numbered
    (x.jpg for x-01.jpg, x-02.jpg) are accepted too. Anything that resolves
    outside dataset_dir is dropped.
    """
    root = Path(dataset_dir).resolve()
    found: dict[Path, None] = {}
    for entry in _split_paths(media_path, root):
        matches = _expand(entry, root)
        if not matches:
            log.warning("media not found: %r", entry)
        for path in matches:
            found.setdefault(path)
    return list(found)


def _split_paths(value, root: Path) -> list[str]:
    if not value:
        return []
    if isinstance(value, (list, tuple)):
        return [part for item in value for part in _split_paths(item, root)]
    text = str(value).strip()
    if text.startswith("["):
        try:
            parsed = json.loads(text)
        except ValueError:
            parsed = None
        if isinstance(parsed, list):
            return _split_paths(parsed, root)
    entries = []
    for line in filter(None, (part.strip() for part in text.splitlines())):
        if re.search(r"[,;|]", line) and not _expand(line, root):
            entries += [part.strip() for part in re.split(r"[,;|]", line) if part.strip()]
        else:
            entries.append(line)
    return entries


def _expand(entry: str, root: Path) -> list[Path]:
    try:
        target = root / entry
        if target.is_file():
            candidates = [target]
        elif target.is_dir():
            candidates = sorted(target.iterdir(), key=_natural)
        elif Path(entry).is_absolute():
            return []
        elif any(char in entry for char in "*?["):
            candidates = sorted(root.glob(entry), key=_natural)
        else:
            numbered = re.compile(re.escape(target.stem) + r"-\d{1,2}")
            candidates = sorted(
                (p for p in target.parent.iterdir()
                 if numbered.fullmatch(p.stem) and target.suffix.lower() in ("", p.suffix.lower())),
                key=_natural,
            ) if target.parent.is_dir() else []
        resolved = [p.resolve() for p in candidates]
        return [p for p in resolved if p.is_file() and p.is_relative_to(root)
                and p.suffix.lower() in IMAGE_EXTS | VIDEO_EXTS]
    except (OSError, ValueError, NotImplementedError) as exc:
        log.warning("cannot resolve %r: %s", entry, exc)
        return []


# --- cache -----------------------------------------------------------------

@lru_cache(maxsize=1024)
def _hash_file(path: str, size: int, mtime_ns: int) -> str:
    with open(path, "rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _key(kind: str, files, **params) -> str:
    digests = []
    for file in files:
        try:
            stat = os.stat(file)
            digests.append(_hash_file(str(file), stat.st_size, stat.st_mtime_ns))
        except OSError:
            digests.append("missing")
    payload = json.dumps([CACHE_VERSION, kind, digests, params], sort_keys=True)
    return f"{kind}-{hashlib.sha256(payload.encode()).hexdigest()[:20]}"


def _write(path: Path, data: bytes) -> None:
    """Write atomically so that parallel workers never see half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, name = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
        os.replace(name, path)
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise


def _cached_images(out: Path, key: str) -> list[Path] | None:
    try:
        count = int(json.loads((out / f"{key}.json").read_text())["images"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    paths = [out / f"{key}-{i}.jpg" for i in range(1, count + 1)]
    return paths if paths and all(p.is_file() for p in paths) else None


def _store_images(out: Path, key: str, images, complete: bool) -> list[Path]:
    paths = []
    for i, image in enumerate(images, 1):
        path = out / f"{key}-{i}.jpg"
        _write(path, _jpeg(image))
        paths.append(path)
    if paths and complete:  # a partial result is usable but is retried next time
        _write(out / f"{key}.json", json.dumps({"images": len(paths)}).encode())
    return paths


# --- drawing ---------------------------------------------------------------

def _jpeg(image) -> bytes:
    for quality in (90, 82, 74, 64, 50, 35):
        buffer = io.BytesIO()
        image.save(buffer, "JPEG", quality=quality, optimize=True)
        if buffer.tell() <= MAX_BYTES:
            break
    return buffer.getvalue()


def _open_image(path):
    """Decode an image file to RGB, upright, no larger than MAX_SIDE."""
    with Image.open(path, formats=["JPEG", "PNG", "WEBP", "GIF"]) as source:
        if source.width * source.height > MAX_PIXELS:
            raise ValueError("image too large")
        image = ImageOps.exif_transpose(source)
        if image.mode in ("RGBA", "LA", "P", "PA"):
            image = image.convert("RGBA")
            backdrop = Image.new("RGBA", image.size, "white")
            image = Image.alpha_composite(backdrop, image)
        image = image.convert("RGB")
    image.thumbnail((MAX_SIDE, MAX_SIDE), Image.Resampling.LANCZOS)
    return image


def _tile(cells):
    """Draw (label, image) cells on one sheet, each label in a bar above its cell.

    The grid is whichever shape shows the cells largest inside MAX_SIDE.
    """
    bar, gap = 40, 8
    width = max(image.width for _, image in cells)
    height = max(image.height for _, image in cells)

    def scale_for(cols: int) -> float:
        rows = math.ceil(len(cells) / cols)
        return min((MAX_SIDE - gap * (cols + 1)) / (cols * width),
                   (MAX_SIDE - gap * (rows + 1) - bar * rows) / (rows * height),
                   MAX_UPSCALE)

    cols = max(range(1, len(cells) + 1), key=scale_for)
    rows, scale = math.ceil(len(cells) / cols), scale_for(cols)
    if scale <= 0:
        raise ValueError("too many cells for one sheet")
    cell_w, cell_h = max(1, int(width * scale)), max(1, int(height * scale))
    sheet = Image.new("RGB", (cols * (cell_w + gap) + gap,
                              rows * (cell_h + bar + gap) + gap), (70, 70, 70))
    draw = ImageDraw.Draw(sheet)
    font = ImageFont.load_default(size=30)
    for i, (label, image) in enumerate(cells):
        x = gap + (i % cols) * (cell_w + gap)
        y = gap + (i // cols) * (cell_h + bar + gap)
        draw.rectangle((x, y, x + cell_w - 1, y + bar - 1), fill="black")
        draw.text((x + 10, y + bar // 2), label, font=font, fill=(255, 230, 0), anchor="lm")
        fitted = ImageOps.contain(image, (cell_w, cell_h), Image.Resampling.LANCZOS)
        sheet.paste(fitted, (x + (cell_w - fitted.width) // 2, y + bar))
    return sheet


# --- video -----------------------------------------------------------------

def _run(args, **kwargs):
    return subprocess.run([str(a) for a in args], capture_output=True,
                          timeout=TOOL_TIMEOUT_S, check=False, **kwargs)


@lru_cache(maxsize=256)
def _frame_times(video: str, digest_key: str) -> tuple[int, ...]:
    """Presentation time in ms of every frame, from the start of the video."""
    result = _run(["ffprobe", "-v", "error", *_SAFE_INPUT, "-select_streams", "V:0",
                   "-show_entries", "frame=best_effort_timestamp_time:format=start_time",
                   "-of", "json", "-i", video])
    data = json.loads(result.stdout or b"{}")
    try:
        origin = float(data["format"]["start_time"])
    except (KeyError, ValueError):
        origin = 0.0
    times, last = [], 0
    for frame in data.get("frames", []):
        try:
            last = max(0, round((float(frame["best_effort_timestamp_time"]) - origin) * 1000))
        except (KeyError, ValueError):
            pass  # keep the index aligned with ffmpeg's frame counter
        times.append(last)
    return tuple(times)


def _pick_frames(times, start_ms, end_ms, limit: int, per_sheet: int) -> list[int]:
    """Indexes of evenly spaced frames shown in [start_ms, end_ms)."""
    start = max(0, start_ms or 0)
    end = end_ms if end_ms is not None else math.inf
    if not times or end <= start:
        return []
    inside = [i for i, t in enumerate(times) if start <= t < end]
    if not inside:
        # Shorter than one frame: use the frame on screen, unless the video is over.
        return [max(i for i, t in enumerate(times) if t <= start)] if (
            times[0] <= start <= times[-1]) else []
    first, last = times[inside[0]], times[inside[-1]]
    wanted = math.ceil((last - first) / FRAME_STEP_MS) + 1
    wanted = min(limit, math.ceil(wanted / per_sheet) * per_sheet)  # fill whole sheets
    if wanted == 1:
        return [inside[len(inside) // 2]]
    targets = (first + (last - first) * i / (wanted - 1) for i in range(wanted))
    return sorted({min(inside, key=lambda i: abs(times[i] - t)) for t in targets})


def _grab(video: str, indexes: list[int]):
    """Decode the frames at these indexes. Returns (images, all decoded cleanly)."""
    choose = "+".join(f"eq(n,{i})" for i in indexes)
    with tempfile.TemporaryDirectory(prefix="media-") as tmp:
        result = _run(["ffmpeg", "-nostdin", "-v", "error", *_SAFE_INPUT, "-i", video,
                       "-map", "0:V:0", "-vf", f"select='{choose}',scale=iw*sar:ih,setsar=1",
                       "-fps_mode", "passthrough", "-frames:v", len(indexes),
                       Path(tmp) / "%04d.png"])
        images = [_open_image(p) for p in sorted(Path(tmp).glob("*.png"))]
    return images, result.returncode == 0 and len(images) == len(indexes)


def _stamp(ms: int) -> str:
    """mm:ss.s, cut rather than rounded so a frame never reads as past its window."""
    tenths = ms // 100
    return f"{tenths // 600:02d}:{tenths // 10 % 60:02d}.{tenths % 10}"


def contact_sheets(video, out_dir=None, start_ms=None, end_ms=None,
                   max_sheets=MAX_IMAGES, per_sheet=6) -> list[Path]:
    """Sample a video, or one window of it, into labelled JPEG sheets.

    Labels are timestamps in the original video. The first and last frame of the
    range are always included. Returns [] when nothing in the range can be read.
    """
    out = Path(out_dir or DEFAULT_CACHE)
    try:
        if Image is None:
            raise RuntimeError("Pillow is not installed")
        if max_sheets < 1 or per_sheet < 1:
            raise ValueError("max_sheets and per_sheet must be at least 1")
        video = Path(video).resolve(strict=True)
        key = _key("sheet", [video], start=start_ms, end=end_ms,
                   sheets=max_sheets, per=per_sheet)
        cached = _cached_images(out, key)
        if cached:
            return cached
        times = _frame_times(str(video), _key("times", [video]))
        indexes = _pick_frames(times, start_ms, end_ms, max_sheets * per_sheet, per_sheet)
        if not indexes:
            log.warning("no frames in %s for %s-%s ms", video.name, start_ms, end_ms)
            return []
        images, complete = _grab(str(video), indexes)
        cells = [(_stamp(times[i]), image) for i, image in zip(indexes, images)]
        sheets = [_tile(cells[i:i + per_sheet]) for i in range(0, len(cells), per_sheet)]
        return _store_images(out, key, sheets, complete)
    except Exception as exc:  # one bad file must not stop a run
        log.warning("contact sheet failed for %s: %s", video, exc)
        return []


# --- still images ----------------------------------------------------------

def prepare_images(files, out_dir=None) -> list[Path]:
    """Return at most three JPEGs for an ad's still images.

    Up to three images stay separate and in order. More than three are tiled and
    each is labelled with its position, "Card 2 of 8". Unreadable files are
    skipped and the others keep their numbers. Videos belong in contact_sheets.
    """
    out = Path(out_dir or DEFAULT_CACHE)
    files = [files] if isinstance(files, (str, Path)) else list(files or [])
    try:
        if Image is None:
            raise RuntimeError("Pillow is not installed")
        if not files:
            return []
        key = _key("image", files)
        cached = _cached_images(out, key)
        if cached:
            return cached
        cards = []
        for number, file in enumerate(files, 1):
            try:
                cards.append((f"Card {number} of {len(files)}", _open_image(file)))
            except Exception as exc:
                log.warning("skipped image %s: %s", file, exc)
        if len(files) <= MAX_IMAGES:
            sheets = [image for _, image in cards]
        else:
            size = math.ceil(len(cards) / MAX_IMAGES) or 1
            sheets = [_tile(cards[i:i + size]) for i in range(0, len(cards), size)]
        return _store_images(out, key, sheets, len(cards) == len(files))
    except Exception as exc:
        log.warning("image preparation failed: %s", exc)
        return []


def _clean_text(tsv: str) -> str:
    """Join tesseract's word table into lines, dropping the ones it was unsure of.

    Confidence is judged per line: photos give whole lines of guesses, while a
    good line may hold one shaky word that is still worth keeping.
    """
    grouped: dict[tuple, list] = {}
    for row in tsv.splitlines():
        cells = row.split("\t")
        if len(cells) == 12 and cells[0] == "5" and cells[11].strip():
            grouped.setdefault(tuple(cells[1:5]), []).append((float(cells[10]), cells[11]))
    lines = []
    for words in grouped.values():
        line = unicodedata.normalize("NFKC", " ".join(word for _, word in words))
        line = " ".join("".join(c if c.isprintable() else " " for c in line).split())
        confidence = sum(score for score, _ in words) / len(words)
        if confidence >= OCR_MIN_CONFIDENCE and sum(c.isalnum() for c in line) >= 2:
            lines.append(line)
    return "\n".join(lines)


def ocr(file, cache_dir=None) -> str:
    """Text read from an image by tesseract, or "" when it cannot be read.

    This is a noisy hint and untrusted data, not a transcript to quote from.
    """
    try:
        if Image is None or not shutil.which("tesseract"):
            return ""
        if Path(file).suffix.lower() in VIDEO_EXTS:
            return ""
        path = Path(cache_dir or DEFAULT_CACHE) / f"{_key('ocr', [file])}.txt"
        if path.is_file():
            return path.read_text(encoding="utf-8")
        image = ImageOps.grayscale(_open_image(file))
        scale = 2000 / max(image.size)  # small print needs the extra size
        if scale > 1:
            image = image.resize((round(image.width * scale), round(image.height * scale)),
                                 Image.Resampling.LANCZOS)
        buffer = io.BytesIO()
        image.save(buffer, "PNG")
        result = _run(["tesseract", "stdin", "stdout", "-l", "eng", "--psm", "3", "tsv"],
                      input=buffer.getvalue(), env={**os.environ, "OMP_THREAD_LIMIT": "1"})
        if result.returncode:
            log.warning("tesseract failed for %s", file)
            return ""
        text = _clean_text(result.stdout.decode("utf-8", "replace"))
        _write(path, text.encode("utf-8"))
        return text
    except Exception as exc:
        log.warning("ocr failed for %s: %s", file, exc)
        return ""
