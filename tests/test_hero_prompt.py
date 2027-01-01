"""scripts/hero_prompt.py and docs/brand/image_style.yml. Fixtures live in tmp dirs."""

import importlib.util
import json
import re
from pathlib import Path

import pytest
import yaml
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
STYLE_FILE = ROOT / "docs/brand/image_style.yml"
VILLAINS = {
    "ref-reaper", "the-untouchable", "captain-manual",
    "null-and-void", "join-juggler", "disruptive-drifter",
}


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


hero = load_module("hero_prompt", ROOT / "scripts/hero_prompt.py")
STYLE = yaml.safe_load(STYLE_FILE.read_text())


def write_post(directory, name="post.md", **meta):
    meta = {"title": "Joins that behave", "slug": "joins-that-behave",
            "description": "Fewer joins, better tables.", **meta}
    path = Path(directory) / name
    path.write_text("---\n" + yaml.safe_dump(meta, sort_keys=False) + "---\n# Joins that behave\n")
    return path


def test_style_file_shape():
    statuses = {"placeholder", "approved"}  # Mark approves art when it is finished
    assert STYLE["status"] in statuses
    assert STYLE["active_style"] == "mascot"
    assert set(STYLE["styles"]) == {"abstract", "mascot"}
    assert set(STYLE["villains"]) == VILLAINS
    for villain in STYLE["villains"].values():
        assert villain["name"] and villain["problem"] and villain["subject"]
        assert villain["status"] in statuses
    assert all(style["status"] in statuses for style in STYLE["styles"].values())
    assert STYLE["brand"]["size"] == {"width": 1200, "height": 630, "format": "webp"}
    negative = STYLE["brand"]["negative_prompt"]
    for banned in ("text", "logos", "watermarks", "real people", "insurance company brands"):
        assert banned in negative


def test_palette_matches_extra_css():
    css = (ROOT / "website/docs/assets/extra.css").read_text()
    for colour in STYLE["brand"]["palette"]:
        pattern = rf"{re.escape(colour['var'])}:\s*{re.escape(colour['hex'])}\s*;"
        assert re.search(pattern, css, re.I), colour


def test_prompt_has_villain_subject_style_and_palette(tmp_path):
    post = write_post(tmp_path, villain="join-juggler")
    result = hero.build(post, root=tmp_path)
    prompt = result["prompt"]
    assert " ".join(STYLE["villains"]["join-juggler"]["subject"].split()) in " ".join(prompt.split())
    assert STYLE["styles"]["mascot"]["prompt"].strip() in prompt
    assert "except lettering that forms part of the villain's own body" in prompt
    for colour in STYLE["brand"]["palette"]:
        assert colour["hex"] in prompt
    assert result["style"] == "mascot" and result["villain_name"] == "The Join Juggler"
    assert (result["width"], result["height"]) == (1200, 630)
    assert "watermarks" in result["negative_prompt"]


def test_style_override(tmp_path):
    post = write_post(tmp_path, villain="join-juggler")
    result = hero.build(post, style="abstract", root=tmp_path)
    assert result["style"] == "abstract"
    assert STYLE["styles"]["abstract"]["prompt"].strip() in result["prompt"]
    assert STYLE["styles"]["mascot"]["prompt"].strip() not in result["prompt"]
    with pytest.raises(hero.HeroPromptError, match="abstract, mascot"):
        hero.build(post, style="watercolour", root=tmp_path)


def test_unknown_villain_lists_valid_slugs(tmp_path, capsys):
    post = write_post(tmp_path, villain="spreadsheet-goblin")
    with pytest.raises(hero.HeroPromptError) as error:
        hero.build(post, root=tmp_path)
    for slug in VILLAINS:
        assert slug in str(error.value)
    assert hero.main([str(post)]) == 2
    assert "spreadsheet-goblin" in capsys.readouterr().err


def test_no_villain_uses_generic_motif(tmp_path):
    result = hero.build(write_post(tmp_path), root=tmp_path)
    assert result["villain"] is None
    assert " ".join(STYLE["brand"]["default_subject"].split()) in " ".join(result["prompt"].split())


def test_dummy_output_goes_to_samples(tmp_path):
    post = write_post(tmp_path, dummy=True, image="assets/images/blog/ignored.webp")
    result = hero.build(post, root=tmp_path)
    assert result["output_path"] == "website/samples/assets/images/blog/joins-that-behave.webp"


def test_real_output_uses_image_field(tmp_path):
    post = write_post(tmp_path, dummy=False, image="assets/images/blog/custom-hero.webp")
    result = hero.build(post, root=tmp_path)
    assert result["output_path"] == "website/docs/assets/images/blog/custom-hero.webp"


def test_json_flag(tmp_path, capsys):
    post = write_post(tmp_path, villain="null-and-void")
    assert hero.main([str(post), "--json", "--style", "mascot"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["style"] == "mascot" and data["villain"] == "null-and-void"
    assert {"prompt", "negative_prompt", "width", "height", "output_path"} <= data.keys()


def test_install_crops_to_webp(tmp_path):
    src = tmp_path / "variant.png"
    Image.new("RGB", (1536, 1024), "#384D48").save(src)
    dest = hero.install(src, tmp_path / "out/hero.webp")
    with Image.open(dest) as image:
        assert image.format == "WEBP" and image.size == (1200, 630)
    with pytest.raises(hero.HeroPromptError, match="--force"):
        hero.install(src, dest)
    hero.install(src, dest, force=True)


def video_root(tmp_path):
    reference = tmp_path / STYLE["villains"]["captain-manual"]["reference"]
    reference.parent.mkdir(parents=True)
    reference.write_bytes(b"png")
    return tmp_path


def test_finished_villains_have_a_reference_picture():
    for villain in STYLE["villains"].values():
        if villain.get("reference"):
            assert (ROOT / villain["reference"]).is_file()
            assert villain["personality"] and villain["motion"]
            assert re.fullmatch(r"#[0-9A-F]{6}", villain["accent"]["hex"])
            assert set(villain["accent"]) == {"hex", "role"}


def test_hero_prompt_includes_accent_and_reference(tmp_path):
    result = hero.build(write_post(tmp_path, villain="captain-manual"), root=tmp_path)
    captain = STYLE["villains"]["captain-manual"]
    assert captain["accent"]["hex"] in result["prompt"]
    assert result["reference"] == captain["reference"]
    assert captain["reference"] in hero.render(result)


def test_video_brief_uses_post_and_character(tmp_path):
    root = video_root(tmp_path)
    post = write_post(root, villain="captain-manual", summary="Stop pasting.", key_points=["Automate it"])
    brief = hero.video_brief(post, root=root)
    captain = STYLE["villains"]["captain-manual"]
    for text in ("Joins that behave", "Stop pasting.", "- Automate it", captain["reference"],
                 " ".join(captain["motion"].split()), "9:16", "minimax-h3", "Generate nothing until I approve"):
        assert text in brief


def test_video_brief_refusals(tmp_path):
    root = video_root(tmp_path)
    with pytest.raises(hero.HeroPromptError, match="needs a `villain:`"):
        hero.video_brief(write_post(root), root=root)
    unfinished = yaml.safe_load(STYLE_FILE.read_text())
    del unfinished["villains"]["captain-manual"]["motion"]
    style_file = tmp_path / "style.yml"
    style_file.write_text(yaml.safe_dump(unfinished))
    with pytest.raises(hero.HeroPromptError, match="not ready for video, missing motion"):
        hero.video_brief(write_post(root, villain="captain-manual"), style_file=style_file, root=root)
    drafts = root / "website/drafts"
    drafts.mkdir(parents=True)
    with pytest.raises(hero.HeroPromptError, match="drafts stay private"):
        hero.video_brief(write_post(drafts, villain="captain-manual"), root=root)


def test_intro_brief_needs_no_post(tmp_path):
    root = video_root(tmp_path)
    captain = STYLE["villains"]["captain-manual"]
    brief = hero.intro_brief("captain-manual", root=root)
    for text in ("introducing Captain Manual", "15-second 9:16", captain["reference"],
                 " ".join(captain["motion"].split()), "Generate nothing until I approve"):
        assert text in brief
    with pytest.raises(hero.HeroPromptError, match="Valid villains: captain-manual"):
        hero.intro_brief("spreadsheet-goblin", root=root)


def test_intro_works_for_every_finished_villain(capsys):
    for slug, villain in STYLE["villains"].items():
        if villain.get("reference"):
            assert hero.main(["--intro", slug]) == 0
            assert villain["name"] in capsys.readouterr().out
            assert hero.main(["--clip", slug]) == 0
            out = capsys.readouterr().out
            assert " ".join(villain["clip"].split()) in out and "duration_seconds: 4" in out
            assert (villain.get("clip_reference") or villain["reference"]) in out


def test_intro_and_post_are_exclusive(tmp_path):
    for argv in ([], [str(write_post(tmp_path)), "--intro", "captain-manual"]):
        with pytest.raises(SystemExit):
            hero.main(argv)
