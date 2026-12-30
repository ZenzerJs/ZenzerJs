#!/usr/bin/env python3
"""Zero-dependency sliced-SVG profile generator for ZenzerJs/ZenzerJs.

Reads profile.json and a last-verified public GitHub snapshot, writes responsive
dark/light SVG slices into ./assets/, derives a light-mode copy of skills.svg,
and regenerates ./README.md.

Design rules: monochrome type plus a single accent (PR numbers and the header
rule only), hairline dividers at 12% opacity, no boxes, pills or icons.

Usage:
    python scripts/build_profile.py            # live GitHub stats when reachable
    python scripts/build_profile.py --offline  # tracked snapshot only
"""
from __future__ import annotations

import argparse
import html
import json
import re
import sys
from pathlib import Path
from typing import Any

from profile_stats import HEADER_REPOS, SECTIONS, counts, read_state

ROOT = Path(__file__).resolve().parent.parent
PROFILE_PATH = ROOT / "profile.json"
STATS_PATH = ROOT / "profile-stats.json"
ASSETS_DIR = ROOT / "assets"
README_PATH = ROOT / "README.md"

SANS = "-apple-system, BlinkMacSystemFont, 'Segoe UI', Inter, 'Helvetica Neue', Arial, sans-serif"
MONO = "'JetBrains Mono', ui-monospace, SFMono-Regular, Menlo, Consolas, 'Liberation Mono', monospace"

WIDE_W = 896
NARROW_W = 420
HAIRLINE_OPACITY = 0.12

# Footer column ratios. Wide and narrow cells share these ratios so the
# percentage widths in README.md keep every cell at an identical height.
FOOTER_RATIOS = (0.40, 0.25, 0.35)
PORTFOLIO_NAV = (
    # key, profile URL field, visible label, share of the full navigation row
    ("portfolio", "url", "Engineering portfolio", 53),
    ("work", "workUrl", "Selected work", 27),
    ("resume", "resumeUrl", "Résumé", 20),
)
PROJECT_CODE_PERCENT = 9


class FitError(Exception):
    pass


# ---------------------------------------------------------------------------
# Text measurement (deliberately conservative so nothing clips on any OS)
# ---------------------------------------------------------------------------

def esc(text: Any) -> str:
    return html.escape(str(text), quote=True)


def _em(ch: str, mono: bool) -> float:
    if mono:
        return 0.60
    if ch in "ilI1.,:;|!'`":
        return 0.25
    if ch in "ftrj()[]{}/":
        return 0.34
    if ch in "mwMW@%":
        return 0.84
    if ch == " ":
        return 0.27
    if ch in "·—–-":
        return 0.44
    if ch.isupper():
        return 0.64
    if ch.isdigit():
        return 0.55
    return 0.50


def text_px(text: str, size: float, mono: bool = False, weight: int = 400, tracking: float = 0.0) -> float:
    raw = sum(_em(ch, mono) for ch in text) * size
    if weight >= 600:
        raw *= 1.05
    raw *= 1.03 if mono else 1.05
    return raw + tracking * len(text)


def require_fit(label: str, text: str, max_px: float, size: float, **kw: Any) -> str:
    """Single-line copy that must fit; fails the build instead of wrapping."""
    width = text_px(text, size, **kw)
    if width > max_px:
        raise FitError(f"{label}: '{text}' needs ~{width:.0f}px but only {max_px:.0f}px is available. Shorten it in profile.json.")
    return text


def _greedy(words: list[str], max_px: float, size: float, **kw: Any) -> list[str]:
    lines: list[str] = []
    cur = ""
    for word in words:
        cand = f"{cur} {word}".strip()
        if not cur or text_px(cand, size, **kw) <= max_px:
            cur = cand
        else:
            lines.append(cur)
            cur = word
    if cur:
        lines.append(cur)
    return lines


def wrap(text: str, max_px: float, size: float, max_lines: int, **kw: Any) -> list[str]:
    """Wrap into the fewest lines, then balance line lengths so no line is a lone orphan word."""
    words = text.split()
    lines = _greedy(words, max_px, size, **kw)
    if len(lines) > max_lines:
        raise FitError(f"'{text}' needs {len(lines)} lines at {max_px:.0f}px; limit is {max_lines}.")
    if len(lines) > 1:
        lo, hi = max(text_px(w, size, **kw) for w in words), max_px
        while hi - lo > 1:
            mid = (lo + hi) / 2
            if len(_greedy(words, mid, size, **kw)) <= len(lines):
                hi = mid
            else:
                lo = mid
        lines = _greedy(words, hi, size, **kw)
    return lines


# ---------------------------------------------------------------------------
# SVG primitives
# ---------------------------------------------------------------------------

def fmt(n: float) -> str:
    return f"{n:.2f}".rstrip("0").rstrip(".")


def svg(w: float, h: float, title: str, body: str, t: dict[str, str], style: str = "") -> str:
    style_block = f"<style>{style}</style>" if style else ""
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{fmt(w)}" height="{fmt(h)}" '
        f'viewBox="0 0 {fmt(w)} {fmt(h)}" role="img" aria-label="{esc(title)}">'
        f"<title>{esc(title)}</title>{style_block}"
        f'<rect width="{fmt(w)}" height="{fmt(h)}" fill="{t["canvas"]}"/>'
        f"{body}</svg>"
    )


def text(
    x: float,
    y: float,
    content: str,
    size: float,
    fill: str,
    *,
    weight: int = 400,
    mono: bool = False,
    anchor: str = "start",
    tracking: float = 0.0,
    cls: str = "",
) -> str:
    attrs = [
        f'x="{fmt(x)}"',
        f'y="{fmt(y)}"',
        f'font-family="{MONO if mono else SANS}"',
        f'font-size="{fmt(size)}"',
        f'font-weight="{weight}"',
        f'fill="{fill}"',
    ]
    if anchor != "start":
        attrs.append(f'text-anchor="{anchor}"')
    if tracking:
        attrs.append(f'letter-spacing="{fmt(tracking)}"')
    if cls:
        attrs.append(f'class="{cls}"')
    return f"<text {' '.join(attrs)}>{esc(content)}</text>"


def spans(x: float, y: float, parts: list[tuple[str, str, int]], size: float, *, mono: bool = False, cls: str = "") -> str:
    """One <text> element with differently coloured <tspan> runs: (content, fill, weight)."""
    inner = "".join(f'<tspan fill="{fill}" font-weight="{weight}">{esc(c)}</tspan>' for c, fill, weight in parts)
    cls_attr = f' class="{cls}"' if cls else ""
    return (
        f'<text x="{fmt(x)}" y="{fmt(y)}" font-family="{MONO if mono else SANS}" '
        f'font-size="{fmt(size)}"{cls_attr}>{inner}</text>'
    )


def hairline(y: float, x1: float, x2: float, t: dict[str, str]) -> str:
    return (
        f'<line x1="{fmt(x1)}" y1="{fmt(y)}" x2="{fmt(x2)}" y2="{fmt(y)}" '
        f'stroke="{t["hairline"]}" stroke-opacity="{HAIRLINE_OPACITY}" stroke-width="1"/>'
    )


# ---------------------------------------------------------------------------
# Slices
# ---------------------------------------------------------------------------

HEADER_MOTION = """
@keyframes flow {
  0%,100% {d:path("M0 0 C120 0 155 -4 210 -13 S325 -54 415 -29 S520 -3 594 -15 S715 -72 798 -33 S870 -8 920 -6")}
  25% {d:path("M0 0 C120 0 155 -2 210 -8 S325 -39 415 -38 S520 -4 594 -10 S715 -64 798 -44 S870 -11 920 -7")}
  50% {d:path("M0 0 C120 0 155 -5 210 -15 S325 -28 415 -24 S520 -14 594 -22 S715 -42 798 -36 S870 -16 920 -9")}
  75% {d:path("M0 0 C120 0 155 -8 210 -19 S325 -41 415 -19 S520 -8 594 -26 S715 -59 798 -23 S870 -11 920 -8")}
}
@media (prefers-reduced-motion:no-preference){
.strand{animation:flow 16s ease-in-out infinite}
}
"""


def waveform(w, h, narrow, animated):
    # Endpoints sit at the lower edge. Phase offsets spread the strands.
    sx, sy = (w / 920, .68) if narrow else (.74, 1.35)
    lines = []
    for i in range(15):
        k = i / 14
        delay = f' style="animation-delay:-{i*.46:.2f}s"' if animated else ""
        path = (f"M0 0 C120 0 155 -4 210 -13 S325 {-54+32*k:.2f} 415 {-29-12*k:.2f} "
                f"S520 -3 594 {-15-14*k:.2f} S715 {-72+48*k:.2f} 798 {-33-17*k:.2f} S870 -8 920 -6")
        lines.append(f'<path class="strand"{delay} transform="scale(1 {1-.65*k:.3f})" '
                     f'opacity="{.62-.30*k:.2f}" vector-effect="non-scaling-stroke" d="{path}"/>')
    return (f'<g transform="translate({w-920*sx:.2f} {h-1}) scale({sx} {sy})" '
            f'fill="none" stroke="url(#waveInk)" stroke-width=".85">' + "".join(lines) + "</g>")


def arrow(x, baseline, t):
    return (f'<path transform="translate({x-12} {baseline-10})" d="M1 9L9 1M2 1H9V8" '
            f'fill="none" stroke="{t["text"]}" stroke-width="1.3" opacity=".28"/>')


def render_header(p: dict[str, Any], merged: int, w: int, narrow: bool, t: dict[str, str], animated: bool) -> str:
    ident = p["identity"]
    meta_items = [m.replace("{mergedPrs}", str(merged)) for m in ident["meta"]]
    body: list[str] = []

    if not narrow:
        title_size, title_y = 46, 66
        name_size = 13
        tag_size, tag_y = 19, 104
        meta_size, meta_y = 14, 134
        h = 182
    else:
        title_size, title_y = 36, 54
        name_size = 12
        tag_size, tag_y = 16.5, 94
        meta_size, meta_y = 12, 122
        h = 178

    name_label = ident["name"].upper()
    name_tracking = 2.2 if not narrow else 1.6
    title_w = text_px(ident["username"], title_size, weight=700, tracking=-1.0)
    name_w = text_px(name_label, name_size, mono=True, tracking=name_tracking)
    if title_w + name_w + 24 > w:
        raise FitError("Header title and name collide.")

    accent = t["accent"]
    grid_w = 190 if narrow else 300
    body.append(f"""<defs>
<pattern id="dots" width="10" height="10" patternUnits="userSpaceOnUse">
<circle cx="5" cy="5" r="1" fill="{t['text']}"/></pattern>
<linearGradient id="fade" x1="30%" y1="85%" x2="95%" y2="5%">
<stop stop-color="white" stop-opacity="0"/><stop offset="1" stop-color="white"/></linearGradient>
<mask id="corner"><rect x="{w-grid_w}" width="{grid_w}" height="110" fill="url(#fade)"/></mask>
<linearGradient id="waveInk">
<stop stop-color="{accent}" stop-opacity="0"/><stop offset=".23" stop-color="{accent}"/>
<stop offset=".76" stop-color="{accent}"/><stop offset="1" stop-color="{accent}" stop-opacity="0"/></linearGradient>
</defs>
<rect x="{w-grid_w}" width="{grid_w}" height="110" mask="url(#corner)" fill="url(#dots)" opacity=".05"/>""")
    length = 139 if narrow else 180
    wordmark = text(0, title_y, ident["username"], title_size, t["text"], weight=700, tracking=-1.0)
    body.append(wordmark.replace("<text ", f'<text textLength="{length}" lengthAdjust="spacingAndGlyphs" '))
    body.append(text(length+16, title_y-2, name_label, name_size, t["muted"],
                     mono=True, tracking=name_tracking))
    body.append(text(w, title_y, f'{p["testTotal"]:,}', 26 if narrow else 36, accent,
                     weight=650, anchor="end", tracking=-.8))
    body.append(text(w, title_y+17 if narrow else title_y+22, "CI PASSES¹",
                     12 if narrow else 14, t["text"], mono=True, anchor="end", tracking=1.6))
    body.append(waveform(w, h, narrow, animated))

    tagline = require_fit("Header tagline", ident["tagline"], w, tag_size)
    body.append(text(0, tag_y, tagline, tag_size, t["text"]))

    sep = "  ·  "
    joined = sep.join(meta_items)
    require_fit("Header meta line", joined, w, meta_size, mono=True)
    parts: list[tuple[str, str, int]] = []
    for i, item in enumerate(meta_items):
        if i:
            parts.append((sep, t["faint"], 400))
        parts.append((item, t["muted"], 400))
    body.append(spans(0, meta_y, parts, meta_size, mono=True))

    body.append(hairline(h - 0.5, 0, w, t))
    body.append(f'<rect x="0" y="{fmt(h - 1.5)}" width="56" height="1.5" fill="{t["accent"]}"/>')

    title = f"{ident['username']} · {ident['name']}"
    return svg(w, h, title, "".join(body), t, HEADER_MOTION if animated else "")


def render_nav(key: str, label: str, w: float, narrow: bool, t: dict[str, str]) -> str:
    """Each slice is a real outer HTML link; GitHub does not follow links inside SVG images."""
    primary = key == "portfolio"
    visible = "Portfolio" if narrow and primary else label
    size = 16 if primary else 14
    ink = t["text"] if primary else t["muted"]
    size_label = require_fit("Portfolio navigation", visible, w - 17, size, weight=600 if primary else 500)
    h, y = (44, 27) if narrow else (48, 29)
    if primary:
        body = text(0, y, f"{size_label} ↗", size, ink, weight=600)
    else:
        body = text(w - 17, y, size_label, size, ink, weight=500, anchor="end")
        body += arrow(w, y, t)
    return svg(w, h, label, body + hairline(h - .5, 0, w, t), t)


def render_section(title: str, subtitle: str, w: int, narrow: bool, t: dict[str, str], *, compact: bool = False) -> str:
    if not narrow:
        h, ty, sy, tsize, ssize = 110, 58, 88, 16, 16
    else:
        h, ty, sy, tsize, ssize = 98, 46, 76, 16, 15
    if compact:
        # The portfolio navigation immediately above already provides separation.
        h, ty, sy = (72, 28, 55) if narrow else (78, 32, 59)
    tracking = 1.8 if not narrow else 1.5
    body = [
        text(0, ty, title.upper(), tsize, t["text"], weight=700, tracking=tracking),
        text(0, sy, require_fit(f"{title} subtitle", subtitle, w, ssize), ssize, t["muted"]),
        hairline(h - 0.5, 0, w, t),
    ]
    return svg(w, h, title, "".join(body), t)


def render_minor_heading(label: str, w: int, narrow: bool, t: dict[str, str], indent: float) -> str:
    h = 58 if not narrow else 48
    y = 40 if not narrow else 33
    size = 14
    body = text(indent, y, label.upper(), size, t["muted"], weight=600, tracking=1.6)
    return svg(w, h, label, body, t)


# Inline paths keep the SVGs self-contained when GitHub proxies them.
# Inspect docs/favicon.svg (Bootstrap gear), Monkeytype header Logo.tsx, resumeforge.studio header mark.
def mark(key, x, y, size, t):
    dark = t["canvas"] == "#0d1117"
    blue, purple, green, red = (("#75baff","#bb9aff","#52d6ae","#fa917d") if dark
                                 else ("#176ac4","#7542bc","#087e64","#bf4536"))
    icons = {
        "UKGovernmentBEIS/inspect_ai": f'<g transform="scale(1.5)" fill="{blue}"><path d="M8 4.754a3.246 3.246 0 1 0 0 6.492 3.246 3.246 0 0 0 0-6.492M5.754 8a2.246 2.246 0 1 1 4.492 0 2.246 2.246 0 0 1-4.492 0"/>  <path d="M9.796 1.343c-.527-1.79-3.065-1.79-3.592 0l-.094.319a.873.873 0 0 1-1.255.52l-.292-.16c-1.64-.892-3.433.902-2.54 2.541l.159.292a.873.873 0 0 1-.52 1.255l-.319.094c-1.79.527-1.79 3.065 0 3.592l.319.094a.873.873 0 0 1 .52 1.255l-.16.292c-.892 1.64.901 3.434 2.541 2.54l.292-.159a.873.873 0 0 1 1.255.52l.094.319c.527 1.79 3.065 1.79 3.592 0l.094-.319a.873.873 0 0 1 1.255-.52l.292.16c1.64.893 3.434-.902 2.54-2.541l-.159-.292a.873.873 0 0 1 .52-1.255l.319-.094c1.79-.527 1.79-3.065 0-3.592l-.319-.094a.873.873 0 0 1-.52-1.255l.16-.292c.893-1.64-.902-3.433-2.541-2.54l-.292.159a.873.873 0 0 1-1.255-.52zm-2.633.283c.246-.835 1.428-.835 1.674 0l.094.319a1.873 1.873 0 0 0 2.693 1.115l.291-.16c.764-.415 1.6.42 1.184 1.185l-.159.292a1.873 1.873 0 0 0 1.116 2.692l.318.094c.835.246.835 1.428 0 1.674l-.319.094a1.873 1.873 0 0 0-1.115 2.693l.16.291c.415.764-.42 1.6-1.185 1.184l-.291-.159a1.873 1.873 0 0 0-2.693 1.116l-.094.318c-.246.835-1.428.835-1.674 0l-.094-.319a1.873 1.873 0 0 0-2.692-1.115l-.292.16c-.764.415-1.6-.42-1.184-1.185l.159-.291A1.873 1.873 0 0 0 1.945 8.93l-.319-.094c-.835-.246-.835-1.428 0-1.674l.319-.094A1.873 1.873 0 0 0 3.06 4.377l-.16-.292c-.415-.764.42-1.6 1.185-1.184l.292.159a1.873 1.873 0 0 0 2.692-1.115z"/></g>',
        "monkeytypegame/monkeytype": '<g fill="#e2b714" transform="translate(-1 4.2) scale(.0866667) translate(680 1030)"><path d="M -430 -910 L -430 -910 C -424.481 -910 -420 -905.519 -420 -900 L -420 -900 C -420 -894.481 -424.481 -890 -430 -890 L -430 -890 C -435.519 -890 -440 -894.481 -440 -900 L -440 -900 C -440 -905.519 -435.519 -910 -430 -910 Z"></path><path d=" M -570 -910 L -510 -910 C -504.481 -910 -500 -905.519 -500 -900 L -500 -900 C -500 -894.481 -504.481 -890 -510 -890 L -570 -890 C -575.519 -890 -580 -894.481 -580 -900 L -580 -900 C -580 -905.519 -575.519 -910 -570 -910 Z "></path><path d="M -590 -970 L -590 -970 C -584.481 -970 -580 -965.519 -580 -960 L -580 -940 C -580 -934.481 -584.481 -930 -590 -930 L -590 -930 C -595.519 -930 -600 -934.481 -600 -940 L -600 -960 C -600 -965.519 -595.519 -970 -590 -970 Z"></path><path d=" M -639.991 -960.515 C -639.72 -976.836 -626.385 -990 -610 -990 L -610 -990 C -602.32 -990 -595.31 -987.108 -590 -982.355 C -584.69 -987.108 -577.68 -990 -570 -990 L -570 -990 C -553.615 -990 -540.28 -976.836 -540.009 -960.515 C -540.001 -960.345 -540 -960.172 -540 -960 L -540 -960 L -540 -940 C -540 -934.481 -544.481 -930 -550 -930 L -550 -930 C -555.519 -930 -560 -934.481 -560 -940 L -560 -960 L -560 -960 C -560 -965.519 -564.481 -970 -570 -970 C -575.519 -970 -580 -965.519 -580 -960 L -580 -960 L -580 -960 L -580 -940 C -580 -934.481 -584.481 -930 -590 -930 L -590 -930 C -595.519 -930 -600 -934.481 -600 -940 L -600 -960 L -600 -960 L -600 -960 L -600 -960 L -600 -960 L -600 -960 L -600 -960 L -600 -960 C -600 -965.519 -604.481 -970 -610 -970 C -615.519 -970 -620 -965.519 -620 -960 L -620 -960 L -620 -940 C -620 -934.481 -624.481 -930 -630 -930 L -630 -930 C -635.519 -930 -640 -934.481 -640 -940 L -640 -960 L -640 -960 C -640 -960.172 -639.996 -960.344 -639.991 -960.515 Z "></path><path d=" M -460 -930 L -460 -900 C -460 -894.481 -464.481 -890 -470 -890 L -470 -890 C -475.519 -890 -480 -894.481 -480 -900 L -480 -930 L -508.82 -930 C -514.99 -930 -520 -934.481 -520 -940 L -520 -940 C -520 -945.519 -514.99 -950 -508.82 -950 L -431.18 -950 C -425.01 -950 -420 -945.519 -420 -940 L -420 -940 C -420 -934.481 -425.01 -930 -431.18 -930 L -460 -930 Z "></path><path d="M -470 -990 L -430 -990 C -424.481 -990 -420 -985.519 -420 -980 L -420 -980 C -420 -974.481 -424.481 -970 -430 -970 L -470 -970 C -475.519 -970 -480 -974.481 -480 -980 L -480 -980 C -480 -985.519 -475.519 -990 -470 -990 Z"></path><path d=" M -630 -910 L -610 -910 C -604.481 -910 -600 -905.519 -600 -900 L -600 -900 C -600 -894.481 -604.481 -890 -610 -890 L -630 -890 C -635.519 -890 -640 -894.481 -640 -900 L -640 -900 C -640 -905.519 -635.519 -910 -630 -910 Z "></path><path d=" M -515 -990 L -510 -990 C -504.481 -990 -500 -985.519 -500 -980 L -500 -980 C -500 -974.481 -504.481 -970 -510 -970 L -515 -970 C -520.519 -970 -525 -974.481 -525 -980 L -525 -980 C -525 -985.519 -520.519 -990 -515 -990 Z "></path><path d=" M -660 -910 L -680 -910 L -680 -980 C -680 -1007.596 -657.596 -1030 -630 -1030 L -430 -1030 C -402.404 -1030 -380 -1007.596 -380 -980 L -380 -900 C -380 -872.404 -402.404 -850 -430 -850 L -630 -850 C -657.596 -850 -680 -872.404 -680 -900 L -680 -920 L -660 -920 L -660 -900 C -660 -883.443 -646.557 -870 -630 -870 L -430 -870 C -413.443 -870 -400 -883.443 -400 -900 L -400 -980 C -400 -996.557 -413.443 -1010 -430 -1010 L -630 -1010 C -646.557 -1010 -660 -996.557 -660 -980 L -660 -910 Z "></path></g>',
        "ResumeForge": '<g transform="scale(.75)" fill="none"><rect x=".5" y=".5" width="31" height="31" rx="8" fill="#1c1715" stroke="#75523d"/><defs><linearGradient id="rf-copper-clip" x1="8" y1="4" x2="24" y2="26" gradientUnits="userSpaceOnUse"><stop offset="0%" stop-color="#f7bd3f"></stop><stop offset="100%" stop-color="#d79c74"></stop></linearGradient></defs><rect x="10.5" y="8.5" width="13.5" height="17.5" rx="1.8" fill="#d79c74" fill-opacity="0.22"></rect><rect x="8" y="6.5" width="14" height="18" rx="1.8" fill="#f3ece2"></rect><rect x="11" y="13.5" width="8" height="1.4" rx="0.7" fill="#2b2320" fill-opacity="0.82"></rect><rect x="11" y="16.8" width="6.2" height="1.2" rx="0.6" fill="#2b2320" fill-opacity="0.45"></rect><rect x="11" y="19.8" width="7.4" height="1.2" rx="0.6" fill="#2b2320" fill-opacity="0.45"></rect><path d="M11.6 10.2V6.3C11.6 5.03 12.63 4 13.9 4C15.17 4 16.2 5.03 16.2 6.3V10.6C16.2 11.43 15.53 12.1 14.7 12.1C13.87 12.1 13.2 11.43 13.2 10.6V7.1" stroke="url(#rf-copper-clip)" stroke-width="1.9" stroke-linecap="round"></path></g>',
        "Ai-Lab": f'<path d="M8 2H16M10 3V9L3 19Q2 22 5 22H19Q22 22 21 19L14 9V3" stroke="{purple}" stroke-width="2" fill="none"/><path fill="{purple}" d="M6 19L9 14Q12 17 15 14L18 19Z"/><circle cx="18" cy="8" r="1.6" fill="{purple}"/>',
        "Ripple": f'<g stroke="{blue}" stroke-width="2" fill="none"><ellipse cx="12" cy="15" rx="10.8" ry="6"/><ellipse cx="12" cy="14" rx="6" ry="3"/></g><path d="M12 1Q5 10 12 10Q19 10 12 1" fill="{blue}"/>',
        "Open Math Lab": f'<g fill="none" stroke="{green}" stroke-width="1.7" stroke-linejoin="round"><path d="M12 3L3 19H21ZM12 9L7 20M12 9L17 20"/><circle cx="12" cy="12.5" r="2" fill="{green}"/></g>',
        "Arcane-Hand-Casting": f'<path fill="{purple}" d="M11 0Q12 11 22 12Q12 13 11 24Q10 13 0 12Q10 11 11 0M20 0L21 3L24 4L21 5L20 8L19 5L16 4L19 3Z"/>',
        "Omni-Architect": f'<path stroke="{blue}" stroke-width="2" fill="none" d="M12 2L22 7V17L12 22L2 17V7ZM2 7L12 12L22 7M12 12V22"/>',
        "Stacktris": f'<path fill="{green}" d="M1 5H8V12H1ZM9 5H16V12H9ZM17 5H24V12H17ZM9 13H16V20H9Z"/>',
        "WC26 Travel Mapper": f'<path fill="{red}" fill-rule="evenodd" d="M12 23Q3 14 3 10A9 9 0 0 1 21 10Q21 14 12 23M8 10A4 4 0 1 0 16 10A4 4 0 1 0 8 10"/>',
    }
    return f'<g transform="translate({x} {y}) scale({size/24})">{icons.get(key,"")}</g>'


def fit_dynamic(label: str, max_px: float, size: float, **kw: Any) -> str:
    """Ellipsize only the visual copy; full text remains in accessible labels."""
    if text_px(label, size, **kw) <= max_px:
        return label
    while label and text_px(label.rstrip() + "…", size, **kw) > max_px:
        label = label[:-1]
    return label.rstrip() + "…"


def render_oss_repo(item: dict[str, Any], cw: float, narrow: bool, t: dict[str, str]) -> str:
    owner, name = item["repo"].split("/", 1)
    if not narrow:
        h = 56
        owner = fit_dynamic(owner, (cw - 44) / 2, 16)
        name = fit_dynamic(name, cw - 44 - text_px(owner + "/", 16), 16, weight=600)
        body = spans(40, 34, [(f"{owner}/", t["muted"], 400), (name, t["text"], 600)], 16)
    else:
        h = 92
        owner = fit_dynamic(owner, cw - 43, 13)
        name = fit_dynamic(name, cw - 38, 16, weight=600)
        body = text(30, 30, f"{owner}/", 13, t["muted"]) + text(30, 53, name, 16, t["text"], weight=600)
    body += hairline(h - 0.5, 0, cw, t)
    body += mark(item["repo"], 0, 25 if narrow else 16, 20 if narrow else 24, t)
    return svg(cw, h, f"Repository {item['repo']}", body, t)


def render_oss_pr(item: dict[str, Any], cw: float, narrow: bool, t: dict[str, str]) -> str:
    num = f"#{item['prNumber']}"
    if not narrow:
        h = 56
        title_x = 72
        short = fit_dynamic(item["title"], cw - title_x - 24, 16)
        body = text(0, 34, num, 15, t["accent"], mono=True, weight=500)
        body += text(title_x, 34, short, 16, t["muted"])
    else:
        h = 92
        words = [fit_dynamic(word, cw - 12, 14) for word in item["title"].split()]
        lines = _greedy(words, cw - 12, 14)
        if len(lines) > 3:
            lines = lines[:2] + [fit_dynamic(lines[2] + "…", cw - 12, 14)]
        body = text(0, 30, num, 15, t["accent"], mono=True, weight=500)
        for i, ln in enumerate(lines):
            body += text(0, 46 + i * 18, ln, 14, t["muted"])
    body += hairline(h - 0.5, 0, cw, t)
    body += arrow(cw, 30 if narrow else 34, t)
    return svg(cw, h, f"Pull request {item['repo']} {num}: {item['title']}", body, t)


def render_project(item: dict[str, Any], row_w: int, narrow: bool, t: dict[str, str]) -> tuple[str, str | None]:
    code_w = row_w * PROJECT_CODE_PERCENT / 100 if item.get("sourceUrl") else 0
    w = row_w - code_w
    if not narrow:
        h, indent = 88, 40
        name_w = text_px(item["name"], 18, weight=600)
        tech_w = text_px(item["tech"], 13.5, mono=True)
        if indent + name_w + 48 + tech_w > w:
            raise FitError(f"Project {item['name']}: name and tech overlap.")
        desc = require_fit(f"Project {item['name']} description", item["description"], w - indent - 8, 15)
        body = [
            mark(item["name"], 0, 15, 20 if narrow else 24, t),
            text(indent, 34, item["name"], 18, t["text"], weight=600),
            text(w-10, 34, item["tech"], 13.5, t["muted"], mono=True, anchor="end"),
            text(indent, 63, desc, 15, t["muted"]),
        ]
    else:
        indent = 30
        lines = wrap(item["description"], w - indent - 8, 16, max_lines=4)
        require_fit(f"Project {item['name']} tech (narrow)", item["tech"], w - indent, 13.5, mono=True)
        body = [
            mark(item["name"], 0, 15, 20 if narrow else 24, t),
            text(indent, 31, item["name"], 18, t["text"], weight=600),
        ]
        y = 57
        for ln in lines:
            body.append(text(indent, y, ln, 16, t["muted"]))
            y += 22
        body.append(text(indent, y + 5, item["tech"], 13.5, t["muted"], mono=True))
        h = y + 27
    body.append(hairline(h - 0.5, 0, w, t))
    y = 31 if narrow else 34
    body.append(arrow(indent + text_px(item["name"], 18, weight=600) + 18, y, t))
    primary = svg(w, h, f"Project {item['name']}: {item['description']}", "".join(body), t)
    code = None
    if code_w:
        label = "</>" if narrow else "Code"
        pad = 1 if narrow else 17
        require_fit("Project source link", label, code_w - pad, 13.5, mono=True)
        body_code = text(code_w - pad, y, label, 13.5, t["muted"], mono=True, anchor="end")
        if not narrow:
            body_code += arrow(code_w, y, t)
        body_code += hairline(h - .5, 0, code_w, t)
        code = svg(code_w, h, f"Source code for {item['name']}", body_code, t)
    return primary, code


def render_also(item: dict[str, Any], cw: float, side: str, narrow: bool, t: dict[str, str]) -> str:
    if not narrow:
        h = 42
        x = 40 if side == "left" else 30
        right = cw - 32 if side == "left" else cw
        name_w = text_px(item["name"], 16, weight=500)
        tech_w = text_px(item["tech"], 11.5, mono=True)
        if x + name_w + 20 + tech_w > right:
            raise FitError(f"Also-built {item['name']}: name and tech overlap.")
        body = text(x, 26, item["name"], 16, t["text"], weight=500)
        body += text(right-22, 26, item["tech"], 11.5, t["muted"], mono=True, anchor="end")
    else:
        h = 60
        x = 24
        require_fit(f"Also-built {item['name']} (narrow)", item["name"], cw - x - 6, 14.5, weight=500)
        require_fit(f"Also-built {item['name']} tech (narrow)", item["tech"], cw - x - 6, 11.5, mono=True)
        body = text(x, 22, item["name"], 14.5, t["text"], weight=500)
        body += text(x, 44, item["tech"], 11.5, t["muted"], mono=True)
    body += mark(item["name"], x-(23 if narrow else 29), 10 if narrow else 12, 15 if narrow else 18, t)
    body += arrow((cw-10 if side == "left" else cw) if narrow else right, 22 if narrow else 26, t)
    return svg(cw, h, f"{item['name']} ({item['tech']})", body, t)


def render_footer(item: dict[str, Any], cw: float, narrow: bool, t: dict[str, str]) -> str:
    if not narrow:
        h = 72
        value_x = 84
        require_fit(f"Footer {item['label']}", item["label"], value_x - 12, 15, weight=500)
        require_fit(f"Footer {item['label']} value", item["value"], cw - value_x - 12, 12.5, mono=True)
        body = text(0, 42, item["label"], 15, t["text"], weight=500)
        body += text(value_x, 42, item["value"], 12.5, t["muted"], mono=True)
    else:
        h = 56
        require_fit(f"Footer {item['label']} (narrow)", item["label"], cw - 8, 16, weight=500)
        body = text(0, 34, item["label"], 16, t["text"], weight=500)
    body += hairline(0.5, 0, cw, t)
    return svg(cw, h, f"{item['label']}: {item['value']}", body, t)


# ---------------------------------------------------------------------------
# skills.svg light-mode derivative (original file is never modified)
# ---------------------------------------------------------------------------

SKILLS_LIGHT_SWAPS = (
    ('<rect width="920" height="580" rx="18" fill="#0d1117"/>', '<rect width="920" height="580" rx="18" fill="#ffffff"/>'),
    (".t{font-size:30px;text-anchor:start;fill:#fff;", ".t{font-size:30px;text-anchor:start;fill:#1f2328;"),
    ('stroke="#2a3558" stroke-width="2"', 'stroke="#d0d7de" stroke-width="2"'),
    ('fill="none" stroke="#141b33"', 'fill="none" stroke="#eaeef2"'),
)


def write_skills_light(src: Path, dst: Path, themes: dict) -> bool:
    if not src.exists():
        print(f"[warn] {src.name} not found; skipping light variant", file=sys.stderr)
        return False
    content = src.read_text(encoding="utf-8")
    for old, new in SKILLS_LIGHT_SWAPS:
        if old not in content:
            print(f"[warn] skills.svg pattern not found, light variant may be incomplete: {old[:48]}", file=sys.stderr)
        content = content.replace(old, new)
    # Preserve Stacktris animation and artwork. Fit the title to each README layout.
    for scheme, source in (("dark", src.read_text(encoding="utf-8")), ("light", content)):
        for layout, width in (("wide", 896), ("narrow", 420)):
            # Tint the empty grid with the profile accent, keeping block faces intact.
            accent = themes[scheme]["accent"]
            def grid_cell(match):
                x, y = map(int, match.groups())
                alternate = ((x - 40) // 56 + (y - 96) // 56) % 2
                tint = ".028" if alternate else "0"
                return (f'<rect x="{x}" y="{y}" width="56" height="56" '
                        f'fill="{accent}" fill-opacity="{tint}" stroke="{accent}" stroke-opacity=".08"/>')

            board = re.sub(r'<rect x="(\d+)" y="(\d+)" width="56" height="56" fill="none" stroke="#(?:141b33|eaeef2)"/>',
                           grid_cell, source)
            board = board.replace("#050814", "#151412" if scheme == "dark" else "#292622")
            board = board.replace('viewBox="0 0 920 580"', 'viewBox="40 0 840 580"')
            board = board.replace('width="920" height="580" role=', 'width="840" height="580" role=')
            board = re.sub(r'text\{font-family:[^;]+;font-weight:800;', f'text{{font-family:{SANS};font-weight:700;', board)
            board = board.replace("stroke-width:3px", "stroke-width:1.6px").replace("letter-spacing:.4px", "letter-spacing:0")
            board = board.replace('font-size="14.0"', 'font-size="15.5"')
            size = 16 * 840 / width
            board = board.replace("font-size:30px", f"font-size:{size}px").replace("letter-spacing:1px", f"letter-spacing:{1.6*840/width}px")
            board = board.replace('y="52">STACK', 'y="43">STACK')
            board = re.sub(r'<line x1="40" y1="74"[^>]*/>', hairline(74, 40, 880, themes[scheme]), board)
            (dst.parent / f"profile-{layout}-{scheme}-stack.svg").write_text(board, encoding="utf-8")
            still = re.sub(r' style="animation:[^"]+"', '', board)
            still = re.sub(r'@media .*?</style>', '</style>', still, flags=re.S)
            (dst.parent / f"profile-{layout}-{scheme}-stack-static.svg").write_text(still, encoding="utf-8")
    dst.write_text(content, encoding="utf-8")
    return True


# ---------------------------------------------------------------------------
# README
# ---------------------------------------------------------------------------

def picture(slice_name: str, alt: str, width: str, *, eager: bool = False, animated: bool = False) -> str:
    sources: list[str] = []
    if animated:
        for scheme in ("dark", "light"):
            for size, query in (("narrow", "max-width: 640px"), ("wide", "min-width: 641px")):
                sources.append(
                    f'<source media="(prefers-color-scheme: {scheme}) and ({query}) and (prefers-reduced-motion: reduce)" '
                    f'type="image/svg+xml" srcset="./assets/profile-{size}-{scheme}-{slice_name}-static.svg">'
                )
    for scheme in ("dark", "light"):
        for size, query in (("narrow", "max-width: 640px"), ("wide", "min-width: 641px")):
            sources.append(
                f'<source media="(prefers-color-scheme: {scheme}) and ({query})" '
                f'type="image/svg+xml" srcset="./assets/profile-{size}-{scheme}-{slice_name}.svg">'
            )
    fallback = f"./assets/profile-wide-dark-{slice_name}{'-static' if animated else ''}.svg"
    loading = 'loading="eager"' if eager else 'loading="lazy"'
    img = f'<img src="{fallback}" width="{width}" alt="{esc(alt)}" {loading} decoding="async" align="top">'
    return f"<picture>{''.join(sources)}{img}</picture>"


def link(url: str, label: str, inner: str) -> str:
    return f'<a href="{esc(url)}" aria-label="{esc(label)}">{inner}</a>'


def row(*cells: str) -> str:
    return f'<div align="center">{"".join(cells)}</div>'


def build_readme(p: dict[str, Any], merged: int, has_light_skills: bool) -> str:
    ident = p["identity"]
    oss = p["openSource"]
    proj = p["projects"]
    portfolio = p["portfolio"]
    vis = p["existingVisuals"]
    meta = " · ".join(m.replace("{mergedPrs}", str(merged)) for m in ident["meta"])
    out: list[str] = []

    out.append(row(link(
        portfolio["url"],
        f"Engineering portfolio of {ident['name']}",
        picture("header", f"{ident['username']} · {ident['name']}. {ident['tagline']} {meta}. {p['testTotal']:,} CI passes across four tracked projects", "100%", eager=True, animated=True),
    )))

    out.append(row(*(link(portfolio[field], label, picture(f"nav-{key}", label, f"{percent}%"))
                     for key, field, label, percent in PORTFOLIO_NAV)))

    out.append(row(picture("projects-heading", f"{proj['title']}: {proj['subtitle']}", "100%")))
    for item in proj["items"]:
        source = item.get("sourceUrl")
        pct = 100 - PROJECT_CODE_PERCENT if source else 100
        main = picture(item["id"], f"{item['name']}: {item['description']} ({item['tech']})", f"{pct}%")
        label = f"Source code for {item['name']}"
        code = picture(item["id"] + "-code", label, f"{PROJECT_CODE_PERCENT}%") if source else ""
        if source == item["url"]:
            # Repository-only project: one keyboard stop for the whole row.
            out.append(row(link(source, label, main + code)))
        else:
            out.append(row(link(item["url"], f"Project {item['name']}", main),
                           link(source, label, code) if source else ""))

    out.append(row(picture("oss-heading", f"{oss['title']}: {oss['subtitle'].replace('{mergedPrs}', str(merged))}", "100%")))
    for item in oss["items"]:
        out.append(row(
            link(item["repoUrl"], f"Repository {item['repo']}",
                 picture(f"{item['id']}-repo", f"Repository {item['repo']}", "50%")),
            link(item["prUrl"], f"Pull request {item['repo']} #{item['prNumber']}",
                 picture(f"{item['id']}-pr", f"Pull request #{item['prNumber']}: {item['title']}", "50%")),
        ))

    out.append(row(picture("also-heading", proj["alsoTitle"], "100%")))
    for left, right in proj["also"]:
        out.append(row(
            link(left["url"], f"Repository {left['name']}", picture(left["id"], f"{left['name']} ({left['tech']})", "50%")),
            link(right["url"], f"Repository {right['name']}", picture(right["id"], f"{right['name']} ({right['tech']})", "50%")),
        ))

    out += ["", "<br>", ""]
    out.append('<div align="center">')
    if has_light_skills:
        out.append(picture("stack", vis["skillsAlt"], "100%", animated=True))
    else:
        out.append("  <picture>")
        out.append(f'    <img src="{esc(vis["skillsSvg"])}" alt="{esc(vis["skillsAlt"])}" width="100%">')
        out.append("  </picture>")
    out.append("  <br>")
    out.append(f'  <sub>Generated with <a href="{esc(vis["skillsCaptionUrl"])}">Stacktris</a></sub>')
    out.append("</div>")
    out += ["", "<br>", ""]
    out.append('<div align="center">')
    out.append("  <picture>")
    out.append(f'    <source media="(prefers-color-scheme: dark)" srcset="{esc(vis["snakeDarkUrl"])}">')
    out.append(f'    <source media="(prefers-color-scheme: light)" srcset="{esc(vis["snakeLightUrl"])}">')
    out.append(f'    <img src="{esc(vis["snakeLightUrl"])}" alt="{esc(vis["snakeAlt"])}" width="100%" loading="lazy" decoding="async">')
    out.append("  </picture>")
    out.append("</div>")
    out += ["", "<br>", ""]

    footer_cells = []
    for item, ratio in zip(p["footer"], FOOTER_RATIOS):
        footer_cells.append(link(item["url"], f"{item['label']}: {item['value']}",
                                 picture(item["id"], f"{item['label']}: {item['value']}", f"{fmt(ratio * 100)}%")))
    out.append(row(*footer_cells))
    state = p["liveStats"]
    prs = state["prs"]
    commits = state.get("authored_commits")
    commit_search = f"https://github.com/search?type=commits&q=is%3Apublic+author%3A{ident['username']}"
    commits_line = (f"**Public commits authored:** [{commits:,}]({commit_search}) on indexed default branches."
                    if commits is not None else "**Public commits authored:** not yet verified.")
    issues = state.get("issues")
    issue_search = f"https://github.com/issues?q=is%3Apublic+is%3Aissue+author%3A{ident['username']}+is%3A"
    issues_line = ("**Public issues authored:** "
                   f"[{issues['open']} open]({issue_search}open) · "
                   f"[{issues['closed']} closed]({issue_search}closed)."
                   if issues is not None else "**Public issues authored:** not yet verified.")
    out.extend(["", "<details><summary>Public GitHub stats and CI sources</summary>", "",
                f"**Public PRs:** {merged} authored and merged · {prs['authored_open']} authored and open · "
                "PR authorship is separate from merging someone else's PR.", "", issues_line, "", commits_line, "",
                (f"**Merged by {ident['username']} in the five projects below:** {prs['merged_by_tracked']}."
                 if prs.get("merged_by_tracked") is not None else
                 "Maintainer merge count for these five projects: not yet verified."), "",
                "¹ Header: passed suite executions across ResumeForge, Ai-Lab, portfolio, and Stacktris. "
                "Repeated matrix runs count once. Each row retains its last verified default-branch push; "
                "the tested revision may lag the current branch. Ripple is listed separately.", "",
                "| Project | Passed | Tested revision | Workflow run (UTC) |",
                "| --- | ---: | --- | --- |"])
    for name in (*HEADER_REPOS, "Ripple"):
        record = state["tests"][name]
        url = "https://github.com/" + ident["username"] + "/" + name
        out.append(f"| {name} | {sum(record['suites'].values()):,} | "
                   f"[{record['sha'][:7]}]({url}/commit/{record['sha']}) | "
                   f"[{record['date'][:10]}]({url}/actions/runs/{record['run']}/attempts/{record['attempt']}) |")
    out.extend(["", "</details>"])
    out.append("")
    return "\n".join(out)


# ---------------------------------------------------------------------------
# Build
# ---------------------------------------------------------------------------

def build(offline: bool, section: str = "all", skip_unchanged: bool = False) -> None:
    p = json.loads(PROFILE_PATH.read_text(encoding="utf-8"))
    state = read_state(STATS_PATH, offline, section)
    if skip_unchanged and state == json.loads(STATS_PATH.read_text(encoding="utf-8")):
        print("[ok] No stats changed; skipped rendering and snapshot writes.")
        return
    prs = state["prs"]
    merged = prs["authored_merged"]
    totals = counts(state)
    p["testTotal"] = sum(totals[n] for n in HEADER_REPOS)
    p["liveStats"] = state
    for item in p["projects"]["items"] + [v for pair in p["projects"]["also"] for v in pair]:
        if item["name"] in totals:
            item["tech"] = item["tech"].replace("{tests}", f"{totals[item['name']]:,}")
    ext = prs["external"]
    p["openSource"]["subtitle"] = f"{ext['total']} upstream PRs merged. Most recent:"
    p["openSource"]["items"] = [
        {"id": f"oss-{i:02}", "repo": row["repo"], "repoUrl": "https://github.com/" + row["repo"],
         "prNumber": row["number"], "prUrl": f"https://github.com/{row['repo']}/pull/{row['number']}",
         "title": " ".join(row["title"].split())}
        for i, row in enumerate(ext["recent"], 1)
    ]
    print(f"[info] public authored merged PRs = {merged}; tracked test passes = {p['testTotal']:,}")

    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    for stale in ASSETS_DIR.glob("profile-*.svg"):
        stale.unlink()

    files: dict[str, str] = {}
    oss = p["openSource"]
    proj = p["projects"]
    variants = [
        ("wide-dark", WIDE_W, False, p["themes"]["dark"]),
        ("wide-light", WIDE_W, False, p["themes"]["light"]),
        ("narrow-dark", NARROW_W, True, p["themes"]["dark"]),
        ("narrow-light", NARROW_W, True, p["themes"]["light"]),
    ]
    for key, w, narrow, t in variants:
        half = w / 2
        emit = lambda name, content: files.__setitem__(f"profile-{key}-{name}.svg", content)  # noqa: E731

        emit("header", render_header(p, merged, w, narrow, t, animated=True))
        emit("header-static", render_header(p, merged, w, narrow, t, animated=False))

        emit("oss-heading", render_section(oss["title"], oss["subtitle"].replace("{mergedPrs}", str(merged)), w, narrow, t))
        for item in oss["items"]:
            emit(f"{item['id']}-repo", render_oss_repo(item, half, narrow, t))
            emit(f"{item['id']}-pr", render_oss_pr(item, half, narrow, t))

        for nav_key, _, label, percent in PORTFOLIO_NAV:
            emit(f"nav-{nav_key}", render_nav(nav_key, label, w * percent / 100, narrow, t))
        emit("projects-heading", render_section(proj["title"], proj["subtitle"], w, narrow, t, compact=True))
        for item in proj["items"]:
            primary, code = render_project(item, w, narrow, t)
            emit(item["id"], primary)
            if code:
                emit(item["id"] + "-code", code)

        emit("also-heading", render_minor_heading(proj["alsoTitle"], w, narrow, t, indent=40 if not narrow else 30))
        for left, right in proj["also"]:
            emit(left["id"], render_also(left, half, "left", narrow, t))
            emit(right["id"], render_also(right, half, "right", narrow, t))

        for item, ratio in zip(p["footer"], FOOTER_RATIOS):
            emit(item["id"], render_footer(item, w * ratio, narrow, t))

    for name, content in files.items():
        (ASSETS_DIR / name).write_text(content, encoding="utf-8")

    vis = p["existingVisuals"]
    has_light = write_skills_light(ROOT / vis["skillsSvg"], ROOT / vis["skillsLightSvg"], p["themes"])
    README_PATH.write_text(build_readme(p, merged, has_light), encoding="utf-8")
    if not offline:
        STATS_PATH.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"[ok] wrote {len(files)} slices{' + skills-light.svg' if has_light else ''} and README.md")


def main() -> None:
    parser = argparse.ArgumentParser(description="Build the sliced-SVG GitHub profile.")
    parser.add_argument("--offline", action="store_true", help="Skip GitHub API calls; use the last verified snapshot.")
    parser.add_argument("--section", choices=SECTIONS, default="all",
                        help="Refresh only this section; keep the other verified snapshots.")
    parser.add_argument("--skip-unchanged", action="store_true",
                        help="Skip all rendering when the refreshed snapshot is unchanged.")
    args = parser.parse_args()
    try:
        build(args.offline, args.section, args.skip_unchanged)
    except FitError as exc:
        print(f"[error] {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
