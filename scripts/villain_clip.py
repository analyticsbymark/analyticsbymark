"""Add text to a clean 4-second villain clip, as a separate step. Offline and free.

    uv run python scripts/villain_clip.py ref-reaper base.mp4 out.mp4                  # end card
    uv run python scripts/villain_clip.py ref-reaper base.mp4 out.mp4 --add banner     # band on top
    uv run python scripts/villain_clip.py ref-reaper base.mp4 out.mp4 --add none       # no text
    ... --line "Another line" --cta "Join the newsletter" --transition fade

The base clip is never changed, so one clip can have many versions. `--line` defaults to
the villain's `joke:` in docs/brand/image_style.yml. Output is a 1080x1920 MP4. AdaL makes
the base clip (see .claude/skills/sk_villain_video).
"""

import argparse
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
STYLE_FILE = ROOT / "docs/brand/image_style.yml"
FONT = ROOT / "website/docs/assets/fonts/jetbrains-mono-latin-var.woff2"
ADAL_FFMPEG = Path.home() / ".adal/versions/current/bin/ffmpeg"
WIDTH, HEIGHT, BAND = 1080, 1920, 300
DARK, MINT, WHITE = "#2A3A36", "#8FD1B5", "#FFFFFF"
ADDRESS = "analyticsbymark.blog"
FADE = 0.4


def font(size, weight):
    face = ImageFont.truetype(str(FONT), size)
    face.set_variation_by_axes([weight])
    return face


def fit(draw, text, size, smallest=44):
    """The largest font, up to `size`, that keeps `text` inside the frame on one line."""
    while draw.textlength(text, font=font(size, 800)) > WIDTH - 120:
        size -= 2
        if size < smallest:
            raise ValueError(f"too long for one line: {text!r}")
    return font(size, 800)


def band(line):
    """The banner: one line and the blog address, shown above the clip throughout."""
    image = Image.new("RGB", (WIDTH, BAND), DARK)
    draw = ImageDraw.Draw(image)
    draw.text((WIDTH / 2, 130), line, font=fit(draw, line, 84), fill=WHITE, anchor="mm")
    draw.text((WIDTH / 2, 226), ADDRESS, font=font(38, 500), fill=MINT, anchor="mm")
    return image


def wrap(draw, text, face, width):
    """Break text into lines, never inside brackets: "Excel / (Not Responding)"."""
    lines = [""]
    for word in re.findall(r"\([^)]*\)\S*|\S+", text):
        longer = f"{lines[-1]} {word}".strip()
        if draw.textlength(longer, font=face) <= width:
            lines[-1] = longer
        else:
            lines.append(word)
    return lines


def end_card(line, cta=None):
    """The ending: the line in large type, an optional call to action, and the address."""
    image = Image.new("RGB", (WIDTH, HEIGHT), DARK)
    draw = ImageDraw.Draw(image)
    for size in range(112, 70, -4):
        face = font(size, 800)
        lines = [part for part in wrap(draw, line, face, WIDTH - 140) if part]
        if len(lines) <= 4 and all(draw.textlength(part, font=face) <= WIDTH - 140 for part in lines):
            break
    else:
        raise ValueError(f"too long for the end card: {line!r}")
    top = HEIGHT / 2 - 80 - (len(lines) - 1) * 70
    for number, part in enumerate(lines):
        draw.text((WIDTH / 2, top + number * 140), part, font=face, fill=WHITE, anchor="mm")
    below = top + len(lines) * 140
    draw.rectangle((WIDTH / 2 - 60, below - 20, WIDTH / 2 + 60, below - 12), fill=MINT)
    if cta:
        draw.text((WIDTH / 2, below + 70), cta, font=fit(draw, cta, 54, 36), fill=WHITE, anchor="mm")
        below += 90
    draw.text((WIDTH / 2, below + 70), ADDRESS, font=font(54, 500), fill=MINT, anchor="mm")
    return image


def command(ffmpeg, clip, output, add="end", image=None, length=4.4, hold=2.0, transition="slideup"):
    """Build the ffmpeg command for one version of a clip."""
    fill = f"scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=increase:flags=lanczos,crop={WIDTH}:{HEIGHT},setsar=1,fps=24"
    inputs, audio = ["-i", str(clip)], ["-map", "0:a?"]
    if add == "none":
        graph = f"[0:v]{fill},format=yuv420p[v]"
    elif add == "banner":
        ratio = (HEIGHT - BAND) / WIDTH
        inputs += ["-i", str(image)]
        graph = (f"[0:v]crop=iw:iw*{ratio}:0:ih*0.075,scale={WIDTH}:{HEIGHT - BAND}:flags=lanczos,setsar=1,fps=24[c];"
                 "[1:v]fps=24[b];[b][c]vstack=inputs=2,format=yuv420p[v]")
    else:
        inputs += ["-loop", "1", "-framerate", "24", "-t", str(hold + FADE), "-i", str(image)]
        graph = (f"[0:v]{fill},settb=AVTB,format=yuv420p[c];[1:v]setsar=1,fps=24,settb=AVTB,format=yuv420p[e];"
                 f"[c][e]xfade=transition={transition}:duration={FADE}:offset={length - FADE:.3f},format=yuv420p[v]")
        audio = ["-map", "0:a?", "-af", "apad", "-t", f"{length + hold:.3f}"]
    return [str(ffmpeg), "-v", "error", "-y", *inputs, "-filter_complex", graph, "-map", "[v]", *audio,
            # These settings are what iPhones, browsers and LinkedIn can all play.
            "-c:v", "libx264", "-profile:v", "high", "-level:v", "4.0", "-pix_fmt", "yuv420p", "-r", "24", "-crf", "17", "-preset", "medium", "-c:a", "aac", "-b:a", "160k",
            "-movflags", "+faststart", str(output)]


def duration(ffmpeg, clip):
    """Length of the picture in seconds, read with the ffprobe beside ffmpeg."""
    probe = Path(ffmpeg).with_name("ffprobe")
    done = subprocess.run([str(probe), "-v", "error", "-select_streams", "v:0", "-show_entries",
                           "stream=duration", "-of", "csv=p=0", str(clip)], check=True, capture_output=True, text=True)
    return float(done.stdout.strip().rstrip(","))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("villain")
    parser.add_argument("clip", help="the clean base clip")
    parser.add_argument("output")
    parser.add_argument("--add", choices=("end", "banner", "none"), default="end")
    parser.add_argument("--line", help="use this line instead of the villain's joke")
    parser.add_argument("--cta", help="end card only: a short call to action above the address")
    parser.add_argument("--transition", choices=("slideup", "fade", "wipeleft", "circleclose"), default="slideup")
    args = parser.parse_args(argv)
    villains = yaml.safe_load(STYLE_FILE.read_text(encoding="utf-8"))["villains"]
    line = args.line or villains.get(args.villain, {}).get("joke")
    ffmpeg = shutil.which("ffmpeg") or (ADAL_FFMPEG if ADAL_FFMPEG.is_file() else None)
    try:
        if not line and args.add != "none":
            raise ValueError(f"{args.villain}: no joke in {STYLE_FILE.name}; pass --line")
        if Path(args.clip).resolve() == Path(args.output).resolve():
            raise ValueError("the output would replace the base clip")
        if not ffmpeg:
            raise ValueError("ffmpeg not found (AdaL installs one)")
        with tempfile.TemporaryDirectory() as folder:
            png = Path(folder) / "text.png"
            if args.add != "none":
                (band(line) if args.add == "banner" else end_card(line, args.cta)).save(png)
            Path(args.output).parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(command(ffmpeg, args.clip, args.output, args.add, png,
                                   duration(ffmpeg, args.clip), transition=args.transition), check=True)
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    print(f"Saved {args.output} ({args.add})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
