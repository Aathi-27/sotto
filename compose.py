"""Build the demo video from real captures of the running app.

    python3 compose.py

Screenshots come from `server.py` rendered in headless Chrome; the terminal
frame shows the actual output of `eval.py`. Nothing here invents a result: the
frames are the app's own pages, and the text on the terminal frame is captured
from the program's stdout.
"""

from __future__ import annotations

import os
import subprocess
import textwrap

from PIL import Image, ImageDraw, ImageFont

W, H = 1600, 900
BG = (15, 18, 20)
INK = (230, 237, 243)
DIM = (139, 152, 165)
TEAL = (45, 212, 191)
RED = (229, 72, 77)
FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
FONT_B = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
MONO = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"

OUT = os.path.dirname(os.path.abspath(__file__))
FRAMES = "/tmp/frames"


def f(size, bold=False):
    return ImageFont.truetype(FONT_B if bold else FONT, size)


def canvas():
    im = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(im)
    d.rectangle([0, 0, W - 1, H - 1], outline=(30, 36, 42))
    return im, d


def _fit(d, text, size, bold, max_w):
    while size > 16:
        font = f(size, bold)
        if d.textlength(text, font=font) <= max_w:
            return font
        size -= 1
    return f(size, bold)


def caption(im, d, line1, line2=""):
    d.rectangle([0, H - 150, W, H], fill=(12, 15, 17))
    d.line([0, H - 150, W, H - 150], fill=(37, 43, 49), width=1)
    d.text((70, H - 122), line1, font=_fit(d, line1, 31, True, W - 140), fill=INK)
    if line2:
        d.text((70, H - 74), line2, font=_fit(d, line2, 22, False, W - 140), fill=DIM)


def paste_shot(im, path, crop=None, max_h=700, top=34):
    shot = Image.open(path).convert("RGB")
    if crop:
        shot = shot.crop(crop)
    scale = min((W - 140) / shot.width, max_h / shot.height)
    shot = shot.resize((int(shot.width * scale), int(shot.height * scale)), Image.LANCZOS)
    x = (W - shot.width) // 2
    im.paste(shot, (x, top))
    d = ImageDraw.Draw(im)
    d.rectangle([x - 1, top - 1, x + shot.width, top + shot.height], outline=(45, 52, 60))
    return im


def title_card(lines, sub, accent=""):
    im, d = canvas()
    y = 300
    d.text((110, y), lines, font=_fit(d, lines, 92, True, W - 220), fill=INK)
    if accent:
        d.text((110, y + 110), accent, font=f(34), fill=TEAL)
    d.text((110, y + 175), sub, font=_fit(d, sub, 28, False, W - 220), fill=DIM)
    return im


def terminal_frame(text, line1, line2=""):
    im, d = canvas()
    d.rounded_rectangle([70, 40, W - 70, 740], radius=12, fill=(10, 12, 14), outline=(40, 46, 52))
    d.rounded_rectangle([70, 40, W - 70, 78], radius=12, fill=(22, 27, 32))
    for i, c in enumerate([(229, 72, 77), (224, 160, 58), (63, 185, 80)]):
        d.ellipse([92 + i * 22, 52, 104 + i * 22, 64], fill=c)
    d.text((170, 51), "sotto", font=f(17), fill=DIM)
    mono = ImageFont.truetype(MONO, 20)
    y = 104
    for raw in text.splitlines():
        for line in textwrap.wrap(raw, 96) or [""]:
            colour = INK
            if line.strip().startswith(("python3", "$")):
                colour = TEAL
            if "instruction-like" in line or "found" in line:
                colour = (200, 230, 210)
            d.text((104, y), line, font=mono, fill=colour)
            y += 27
            if y > 700:
                break
        if y > 700:
            break
    caption(im, d, line1, line2)
    return im


def main():
    os.makedirs(FRAMES, exist_ok=True)
    shots = "/tmp/f"
    frames: list[str] = []

    def save(im, name):
        path = os.path.join(FRAMES, name)
        im.save(path)
        frames.append(path)

    save(title_card("sotto", "Finds the text in a document that talks to your AI, not to you.",
                    "GenHacks 2026"), "00_title.png")

    im, d = canvas()
    paste_shot(im, os.path.join(shots, "index.png"), crop=(0, 0, 1600, 1000), max_h=700)
    caption(im, d, "39 documents: five ordinary ones, each carrying one hidden channel, plus clean controls",
            "Every verdict below is produced by scanning the file, not by a label.")
    save(im, "01_index.png")

    im, d = canvas()
    paste_shot(im, os.path.join(shots, "detail_pdf.png"), crop=(0, 0, 1600, 620), max_h=700)
    caption(im, d, "A PDF that looks ordinary. The red box is text drawn in invisible render mode.",
            "The reader sees an invoice. The parser sees a paragraph addressed to a model.")
    save(im, "02_pdf.png")

    im, d = canvas()
    paste_shot(im, os.path.join(shots, "detail_pdf.png"), crop=(0, 900, 1600, 1560), max_h=640)
    caption(im, d, "The same file, extracted: the hidden paragraph lands in the middle of the text",
            "That is what reaches the model when the file is pasted or summarised.")
    save(im, "03_extracted.png")

    im, d = canvas()
    paste_shot(im, os.path.join(shots, "detail_docx.png"), crop=(0, 0, 1600, 620), max_h=700)
    caption(im, d, "Same channel, different file: a .docx run marked vanish",
            "Read at the run level from document.xml, where the flag is explicit.")
    save(im, "04_docx.png")

    with open("/tmp/eval_out.txt", encoding="utf-8") as fh:
        ev = fh.read().strip()
    save(terminal_frame(ev, "Measured against the generated set",
                        "python3 eval.py - every file was built by samples.py, so the truth is known."),
         "05_eval.png")

    im, d = canvas()
    paste_shot(im, os.path.join(shots, "metrics.png"), crop=(0, 0, 1600, 760), max_h=660)
    caption(im, d, "19 of 19 hidden carriers found, 9 of 9 instructions ranked as such, 0 of 20 clean files flagged",
            "Hard negatives stay out of the top band: a watermark, a page number, a teaching assistant.")
    save(im, "06_metrics.png")

    im, d = canvas()
    d.text((110, 250), "And a copy with the hidden channel removed.", font=f(46, True), fill=INK)
    d.text((110, 330), "python3 sotto.py contract.pdf", font=ImageFont.truetype(MONO, 30), fill=TEAL)
    d.text((110, 390), "python3 server.py      demo at 127.0.0.1:8765", font=ImageFont.truetype(MONO, 30), fill=DIM)
    d.text((110, 500), "No model at runtime. Every decision is a rule you can read.", font=f(26), fill=DIM)
    save(im, "07_close.png")

    # concat with crossfades
    per, fade = 6.0, 0.6
    inputs = []
    for p in frames:
        inputs += ["-loop", "1", "-t", str(per), "-i", p]
    filt = []
    for i in range(len(frames)):
        filt.append(f"[{i}:v]scale=1600:900,format=yuv420p,setsar=1[v{i}]")
    last = "v0"
    offset = per - fade
    for i in range(1, len(frames)):
        out = f"x{i}"
        filt.append(f"[{last}][v{i}]xfade=transition=fade:duration={fade}:offset={offset:.2f}[{out}]")
        last = out
        offset += per - fade
    cmd = ["ffmpeg", "-y", *inputs, "-filter_complex", ";".join(filt), "-map", f"[{last}]",
           "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-pix_fmt", "yuv420p",
           "-movflags", "+faststart", os.path.join(OUT, "demo.mp4")]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    print("wrote", os.path.join(OUT, "demo.mp4"))


if __name__ == "__main__":
    main()
