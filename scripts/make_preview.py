"""Render README.md into preview.html for dark/light desktop and mobile frames.

For each <picture>, pick the <source> GitHub would choose for a given
colour scheme + viewport (ignoring reduced-motion), and inline it as <img>.
"""
import re
from pathlib import Path

root = Path(__file__).resolve().parents[1]
readme = (root / "README.md").read_text(encoding="utf-8")


def resolve(html_str: str, scheme: str, narrow: bool) -> str:
    def pick(m: re.Match) -> str:
        block = m.group(0)
        img = re.search(r"<img\b[^>]*>", block).group(0)
        for src in re.finditer(r'<source media="([^"]+)"[^>]*srcset="([^"]+)"', block):
            media, url = src.group(1), src.group(2)
            if "reduced-motion" in media:
                continue
            if f"prefers-color-scheme: {scheme}" not in media:
                continue
            if "max-width: 640px" in media and not narrow:
                continue
            if "min-width: 641px" in media and narrow:
                continue
            return re.sub(r'src="[^"]+"', f'src="{url}"', img, count=1)
        return img

    return re.sub(r"<picture>.*?</picture>", pick, html_str, flags=re.S)


CSS = """
* { box-sizing: border-box; }
body { margin: 0; padding: clamp(12px, 3vw, 32px); background: #24292f; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; }
h2 { font-size: 12px; letter-spacing: .08em; text-transform: uppercase; color: #8b949e; margin: 32px 0 10px; }
.row { display: flex; gap: 32px; flex-wrap: wrap; align-items: flex-start; }
.gh { max-width: 100%; border-radius: 6px; padding: 32px; }
.gh.dark { background: #0d1117; border: 1px solid #30363d; }
.gh.light { background: #ffffff; border: 1px solid #d0d7de; }
.gh.wide { width: 962px; }   /* 896px content + 2 x 32px padding + border */
.gh.narrow { width: 454px; padding: 16px; }  /* 420px content */
.gh div[align="center"] { text-align: center; }
.gh img { max-width: 100%; vertical-align: middle; border: 0; }
.gh img[align="top"] { vertical-align: top; }
.gh a { text-decoration: none; }
.gh sub { font-size: 12px; }
.gh.dark sub { color: #8b949e; } .gh.dark sub a { color: #4493f8; }
.gh.light sub { color: #59636e; } .gh.light sub a { color: #0969da; }
"""

page = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>ZenzerJs profile preview</title><style>{CSS}</style></head>
<body>
<h2>GitHub Dark · 896px</h2>
<div id="dark-view" class="gh dark wide">{resolve(readme, "dark", False)}</div>
<h2>GitHub Light · 896px</h2>
<div id="light-view" class="gh light wide">{resolve(readme, "light", False)}</div>
<h2>Mobile · 420px (dark / light)</h2>
<div class="row">
  <div id="mobile-dark" class="gh dark narrow">{resolve(readme, "dark", True)}</div>
  <div id="mobile-light" class="gh light narrow">{resolve(readme, "light", True)}</div>
</div>
</body></html>"""

(root / "preview.html").write_text(page, encoding="utf-8")
print("preview.html written")
