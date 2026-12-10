#!/usr/bin/env python3
"""Build docs/images/archive/readme-demo.gif: a slow pan over the brand screenshots with caption cards.

Few held frames and no dithering keep the file small; a global palette keeps the colours steady between scenes.

Usage: .venv/bin/python scripts/readme_gif.py [--out docs/images/archive/readme-demo.gif]
Needs Pillow. Fonts come from brand/fonts (n8n Baumer OTF), screenshots from brand/screenshots.
"""
import argparse
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
W, H = 800, 500
STEPS = 5          # pan steps per scene, each held STEP_MS
STEP_MS = 700
FADE = 4           # crossfade frames between scenes, each FADE_MS
FADE_MS = 90
PAN_PX = 12        # vertical pan per scene
COLOURS = 96

BG = (25, 25, 25)
CARD = (36, 36, 36)
PINK = (255, 145, 172)
WHITE = (250, 250, 250)

SCENES = [
    ("dashboard.png", "One console", "Every n8n instance, one control plane."),
    ("executions-errors.png", "Diagnose", "Failures from every instance, grouped and explained."),
    ("observe.png", "Observe", "Per-execution traces show exactly where a run slowed."),
    ("code-lab.png", "Build", "Describe it, generate it, ship it straight to n8n."),
    ("agents.png", "Agent fleet", "LangGraph agents triage, audit and remediate, every step visible."),
    ("llm-cost.png", "Cost", "LLM spend across providers, workstations and agents."),
    ("containers.png", "Deploy", "Stand up n8n, Postgres and Redis in one click, on Docker or Kubernetes."),
    ("secrets-store.png", "Secure", "Secrets stay server-side and mirror into n8n as credentials."),
]


def fonts():
    d = ROOT / "brand" / "fonts"
    return (
        ImageFont.truetype(str(d / "n8nBaumerMono-Regular.otf"), 12),
        ImageFont.truetype(str(d / "n8nBaumerUniwidth-Medium.otf"), 21),
    )


def wrap(draw, text, font, width):
    words, lines, cur = text.split(), [], ""
    for w in words:
        t = (cur + " " + w).strip()
        if draw.textlength(t, font=font) <= width:
            cur = t
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines


def caption(frame, kicker, headline, alpha, f_mono, f_head):
    """Caption card bottom-left: pink rail, mono caps kicker, Medium headline."""
    if alpha <= 0:
        return frame
    card = Image.new("RGBA", frame.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(card)
    pad, maxw = 18, 340
    lines = wrap(d, headline, f_head, maxw)
    lh = 26
    ch = pad + 14 + 8 + lh * len(lines) + pad
    widths = [d.textlength(ln, font=f_head) for ln in lines] + [d.textlength(kicker.upper(), font=f_mono)]
    cw = max(widths) + pad * 2 + 6
    x0, y0 = 24, H - 24 - ch
    a = int(235 * alpha)
    d.rounded_rectangle([x0, y0, x0 + cw, y0 + ch], radius=8, fill=CARD + (a,))
    d.rounded_rectangle([x0, y0, x0 + 3, y0 + ch], radius=2, fill=PINK + (int(255 * alpha),))
    tx, ty = x0 + pad + 6, y0 + pad
    d.text((tx, ty), kicker.upper(), font=f_mono, fill=PINK + (int(255 * alpha),))
    ty += 14 + 8
    for ln in lines:
        d.text((tx, ty), ln, font=f_head, fill=WHITE + (int(255 * alpha),))
        ty += lh
    return Image.alpha_composite(frame.convert("RGBA"), card).convert("RGB")


def scene_frames(path, kicker, headline, f_mono, f_head):
    """A few held steps per scene: slight zoom anchored on the sidebar, a slow pan down, the caption fading in."""
    src = Image.open(ROOT / "brand" / "screenshots" / path).convert("RGB")
    zoom = src.resize((int(W * 1.05), int(W * 1.05 * src.height / src.width)), Image.LANCZOS)
    frames = []
    for i in range(STEPS):
        oy = int(i / (STEPS - 1) * min(PAN_PX, zoom.height - H))
        fr = zoom.crop((0, oy, W, oy + H))
        alpha = min(1.0, i / 2)
        frames.append(caption(fr, kicker, headline, alpha, f_mono, f_head))
    return frames


def crossfade(a, b):
    return [Image.blend(a, b, (i + 1) / (FADE + 1)) for i in range(FADE)]


def build(out):
    f_mono, f_head = fonts()
    scenes = [scene_frames(p, k, h, f_mono, f_head) for p, k, h in SCENES]
    frames, durations = [], []
    for i, s in enumerate(scenes):
        frames.extend(s)
        durations.extend([STEP_MS] * len(s))
        nxt = scenes[(i + 1) % len(scenes)]
        frames.extend(crossfade(s[-1], nxt[0]))
        durations.extend([FADE_MS] * FADE)
    # one global palette so the GIF does not flicker between scenes
    sample = Image.new("RGB", (W, H * 4))
    for j, k in enumerate([0, len(frames) // 3, 2 * len(frames) // 3, len(frames) - 1]):
        sample.paste(frames[k], (0, j * H))
    pal = sample.quantize(colors=COLOURS, method=Image.Quantize.MEDIANCUT)
    q = [f.quantize(palette=pal, dither=Image.Dither.NONE) for f in frames]
    out.parent.mkdir(parents=True, exist_ok=True)
    q[0].save(out, save_all=True, append_images=q[1:], duration=durations, loop=0, optimize=True, disposal=1)
    print(f"{out}: {len(q)} frames, {sum(durations) / 1000:.1f}s, {out.stat().st_size / 1e6:.1f} MB")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, default=ROOT / "docs" / "images" / "readme-demo.gif")
    build(ap.parse_args().out)
