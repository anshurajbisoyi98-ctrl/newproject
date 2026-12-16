"""Tests for agent.media. They build their own files and never read dataset/."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
Image = pytest.importorskip("PIL.Image")

from agent import media  # noqa: E402

needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg missing")
needs_tesseract = pytest.mark.skipif(not shutil.which("tesseract"), reason="tesseract missing")


def picture(path, size=(300, 400), color="teal"):
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(path)
    return path


@pytest.fixture
def dataset(tmp_path):
    root = tmp_path / "dataset"
    for i in (1, 2, 10):
        picture(root / f"media/b/cards-{i:02d}.jpg")
    picture(root / "media/b/one,two.jpg")
    (root / "media/b/notes.txt").write_text("x")
    picture(tmp_path / "secret.jpg")
    return root


@pytest.fixture(scope="session")
def video(tmp_path_factory):
    """Four seconds at 25 fps whose brightness is 20 + 2 x the frame number."""
    path = tmp_path_factory.mktemp("video") / "clip.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                    "color=black:s=64x96:r=25:d=4,format=yuv420p,geq=lum='20+2*N':cb=128:cr=128",
                    "-c:v", "libx264", "-qp", "4", str(path)], check=True)
    return path


def names(paths):
    return [p.name for p in paths]


def test_resolve_newline_list_keeps_order_and_drops_repeats(dataset):
    value = "media/b/cards-10.jpg\n media/b/cards-01.jpg \nmedia/b/cards-10.jpg\nmedia/b/gone.jpg"
    assert names(media.resolve_media(value, dataset)) == ["cards-10.jpg", "cards-01.jpg"]


def test_resolve_single_card_stays_single(dataset):
    assert names(media.resolve_media("media/b/cards-01.jpg", dataset)) == ["cards-01.jpg"]


@pytest.mark.parametrize("value", [
    "media/b/cards.jpg", "media/b/cards-*.jpg",
    "media/b/cards-01.jpg, media/b/cards-02.jpg; media/b/cards-10.jpg",
    '["media/b/cards-01.jpg", "media/b/cards-02.jpg", "media/b/cards-10.jpg"]',
    ["media/b/cards-01.jpg", "media/b/cards-02.jpg", "media/b/cards-10.jpg"],
])
def test_resolve_other_carousel_forms(dataset, value):
    assert names(media.resolve_media(value, dataset)) == [
        "cards-01.jpg", "cards-02.jpg", "cards-10.jpg"]


def test_resolve_directory_and_comma_in_name(dataset):
    assert len(media.resolve_media("media/b", dataset)) == 4
    assert names(media.resolve_media("media/b/one,two.jpg", dataset)) == ["one,two.jpg"]


@pytest.mark.parametrize("value", ["", None, "  ", "nope.jpg", "../secret.jpg", "../*.jpg",
                                   "media/b/notes.txt", "\x00", "-i", "["])
def test_resolve_rejects_empty_missing_and_outside(dataset, value):
    assert media.resolve_media(value, dataset) == []


def test_resolve_rejects_links_out_of_the_dataset(dataset, tmp_path):
    os.symlink(tmp_path / "secret.jpg", dataset / "media/b/link.jpg")
    assert media.resolve_media("media/b/link.jpg", dataset) == []
    assert media.resolve_media(str(tmp_path / "secret.jpg"), dataset) == []


def test_pick_frames_stays_inside_the_window():
    times = tuple(range(0, 10_000, 40))
    chosen = [times[i] for i in media._pick_frames(times, 2000, 4000, 18, 6)]
    assert chosen[0] == 2000 and chosen[-1] == 3960 and len(chosen) == 6
    gaps = [b - a for a, b in zip(chosen, chosen[1:])]
    assert max(gaps) - min(gaps) <= 40
    assert len(media._pick_frames(times, None, None, 18, 6)) == 18
    assert media._pick_frames(times, 2010, 2020, 18, 6) == [50]
    assert media._pick_frames(times, 20_000, 30_000, 18, 6) == []
    assert media._pick_frames(times, 500, 500, 18, 6) == []
    assert media._pick_frames((), None, None, 18, 6) == []


def test_stamp():
    assert media._stamp(0) == "00:00.0"
    assert media._stamp(7499) == "00:07.4"
    assert media._stamp(83_250) == "01:23.2"


@needs_ffmpeg
def test_frames_match_their_timestamps(video):
    times = media._frame_times(str(video), "t")
    assert times[:3] == (0, 40, 80) and len(times) == 100
    images, complete = media._grab(str(video), [0, 30, 60, 99])
    assert complete
    for index, image in zip([0, 30, 60, 99], images):
        luma = 16 + image.convert("L").getpixel((32, 48)) * 219 / 255
        assert abs(luma - (20 + 2 * index)) <= 2


@needs_ffmpeg
def test_contact_sheets_limits_cache_and_determinism(video, tmp_path, monkeypatch):
    full = media.contact_sheets(video, tmp_path / "a")
    window = media.contact_sheets(video, tmp_path / "a", 1000, 2000)
    assert 1 <= len(full) <= 3 and len(window) == 1 and full[0] != window[0]
    for sheet in full + window:
        assert sheet.stat().st_size <= media.MAX_BYTES
        assert max(Image.open(sheet).size) <= media.MAX_SIDE
    again = media.contact_sheets(video, tmp_path / "b")
    assert [p.read_bytes() for p in again] == [p.read_bytes() for p in full]
    monkeypatch.setattr(media, "_run", lambda *a, **k: pytest.fail("cache was not used"))
    assert media.contact_sheets(video, tmp_path / "a") == full


@needs_ffmpeg
def test_bad_videos_return_nothing(video, tmp_path):
    junk = tmp_path / "junk.mp4"
    junk.write_bytes(b"not a video")
    playlist = tmp_path / "playlist.mp4"
    playlist.write_text(f"ffconcat version 1.0\nfile '{video}'\n")
    for path in (junk, playlist, tmp_path / "absent.mp4"):
        assert media.contact_sheets(path, tmp_path / "out") == []
    assert media.contact_sheets(video, tmp_path / "out", 9000, 9500) == []


def test_prepare_images_small_sets_stay_separate(tmp_path):
    files = [picture(tmp_path / f"{i}.png", (2400, 1200)) for i in range(3)]
    result = media.prepare_images(files, tmp_path / "out")
    assert [Image.open(p).size for p in result] == [(1600, 800)] * 3
    assert media.prepare_images([], tmp_path / "out") == []


def test_prepare_images_tiles_and_keeps_card_numbers(tmp_path, monkeypatch):
    files = [picture(tmp_path / f"{i}.jpg") for i in range(8)]
    files[1].write_bytes(b"broken")
    labels, tile = [], media._tile
    monkeypatch.setattr(media, "_tile", lambda cells: labels.extend(c[0] for c in cells) or tile(cells))
    result = media.prepare_images(files, tmp_path / "out")
    assert len(result) == 3
    assert labels == [f"Card {i} of 8" for i in (1, 3, 4, 5, 6, 7, 8)]
    assert all(max(Image.open(p).size) <= media.MAX_SIDE for p in result)


@needs_tesseract
def test_ocr_reads_and_caches(tmp_path, monkeypatch):
    from PIL import ImageDraw, ImageFont
    image = Image.new("RGB", (900, 300), "white")
    ImageDraw.Draw(image).text((40, 100), "Save 40% today", "black", ImageFont.load_default(size=80))
    image.save(tmp_path / "ad.png")
    assert "Save 40% today" in media.ocr(tmp_path / "ad.png", tmp_path / "c")
    monkeypatch.setattr(media, "_run", lambda *a, **k: pytest.fail("cache was not used"))
    assert "Save 40% today" in media.ocr(tmp_path / "ad.png", tmp_path / "c")


def test_ocr_is_empty_when_unavailable(tmp_path, monkeypatch):
    broken = tmp_path / "broken.jpg"
    broken.write_bytes(b"x")
    assert media.ocr(broken, tmp_path / "c") == ""
    monkeypatch.setattr(media.shutil, "which", lambda name: None)
    assert media.ocr(picture(tmp_path / "ok.jpg"), tmp_path / "c") == ""
