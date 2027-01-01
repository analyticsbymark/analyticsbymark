"""scripts/villain_clip.py: the banner, end card and ffmpeg commands. Runs no ffmpeg."""

import importlib.util
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("villain_clip", ROOT / "scripts/villain_clip.py")
clip = importlib.util.module_from_spec(spec)
spec.loader.exec_module(clip)


def test_every_joke_fits_the_banner_and_end_card():
    for villain in yaml.safe_load(clip.STYLE_FILE.read_text())["villains"].values():
        if villain.get("clip"):
            assert clip.band(villain["joke"]).size == (1080, 300)
            assert clip.end_card(villain["joke"], "Join the newsletter").size == (1080, 1920)


def test_long_joke_is_refused():
    with pytest.raises(ValueError, match="too long"):
        clip.band("This line is far too long to read in four seconds on a phone screen")
    with pytest.raises(ValueError, match="too long for the end card"):
        clip.end_card("word " * 40)


def test_commands():
    def text(add):
        return " ".join(clip.command("ffmpeg", "in.mp4", "out.mp4", add, "text.png", length=4.4))
    assert "vstack" in text("banner") and "xfade" not in text("banner")
    assert "xfade=transition=slideup:duration=0.4:offset=4.000" in text("end")
    for add in ("end", "banner", "none"):  # anything else may not play on an iPhone
        assert "format=yuv420p[v]" in text(add) and "-profile:v high -level:v 4.0 -pix_fmt yuv420p -r 24" in text(add)
    assert "text.png" not in text("none") and text("none").endswith("out.mp4")


def test_base_clip_is_never_replaced(capsys):
    assert clip.main(["ref-reaper", "a.mp4", "./a.mp4"]) == 2
    assert "replace the base clip" in capsys.readouterr().err


def test_villain_without_a_joke(tmp_path, capsys):
    assert clip.main(["nobody", "in.mp4", str(tmp_path / "out.mp4")]) == 2
    assert "no joke" in capsys.readouterr().err


def test_end_card_keeps_brackets_together():
    draw = clip.ImageDraw.Draw(clip.Image.new("RGB", (10, 10)))
    assert clip.wrap(draw, "Excel (Not Responding)", clip.font(92, 800), 940) == ["Excel", "(Not Responding)"]
