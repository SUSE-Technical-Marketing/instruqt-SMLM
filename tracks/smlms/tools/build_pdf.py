#!/usr/bin/env python3
"""Build a printable PDF guide from the Instruqt track in tracks/smlms.

Usage (from anywhere):
    python3 tracks/smlms/tools/build_pdf.py [output.pdf]

Requirements: pandoc, a Chromium/Chrome binary, and the Python packages
pyyaml, pillow and pypdf. Intermediate files go to tools/.build (git-ignored).

The script converts every NN-*/assignment.md into a chapter, replaces the
Instruqt runtime variables with placeholders, swaps animated GIFs for a still
frame, renders the HTML with headless Chromium, then stamps page footers and
PDF bookmarks. Two render passes give the table of contents real page numbers.
"""
import html
import re
import shutil
import subprocess
import sys
from datetime import date
from pathlib import Path

import yaml
from PIL import Image
from pypdf import PdfReader, PdfWriter

TOOLS = Path(__file__).resolve().parent
TRACK = TOOLS.parent
BUILD = TOOLS / ".build"
IMG = BUILD / "img"
IMG.mkdir(parents=True, exist_ok=True)
OUT = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else TRACK / "SUSE-Multi-Linux-Hands-on-Workshop.pdf"

CHROMIUM = next(
    (b for b in ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable", "chrome")
     if shutil.which(b)),
    None,
)
if CHROMIUM is None:
    raise SystemExit("No Chromium/Chrome binary found in PATH")
TITLE = "SUSE Multi-Linux Hands-on Workshop"

# Values that Instruqt injects at runtime. Credentials are never embedded;
# they are shown as placeholders that the lab environment provides.
VARS = {
    "COMPANY_NAME": "Chameleon Airlines",
    "SMLM_USERNAME": "‹lab username›",
    "UNIVERSAL_PWD": "‹lab password›",
    "SMLM_URL": "https://smlm.‹sandbox-id›.instruqt.io",
}

_dim_cache: dict[Path, tuple[int, int]] = {}


def dims(p: Path) -> tuple[int, int]:
    if p not in _dim_cache:
        with Image.open(p) as im:
            _dim_cache[p] = im.size
    return _dim_cache[p]


def gif_still(src: Path) -> Path:
    """Extract a representative frame (midpoint) from an animated GIF."""
    out = IMG / (src.stem + ".png")
    if not out.exists():
        with Image.open(src) as im:
            n = getattr(im, "n_frames", 1)
            im.seek(n // 2)
            im.convert("RGB").save(out, optimize=True)
    return out


def hero(src: Path, width: int = 1400) -> Path:
    out = IMG / (src.stem + "_hero.jpg")
    if not out.exists():
        with Image.open(src) as im:
            im = im.convert("RGB")
            h = round(im.height * width / im.width)
            im.resize((width, h), Image.LANCZOS).save(out, quality=82, optimize=True)
    return out


def split_frontmatter(text: str) -> tuple[dict, str]:
    m = re.match(r"^---\n(.*?)\n---\n(.*)$", text, re.S)
    if not m:
        raise ValueError("no frontmatter")
    return yaml.safe_load(m.group(1)), m.group(2)


EMOJI = re.compile("[\U0001F000-\U0001FAFF️]")


def preprocess(md: str) -> str:
    md = re.sub(r"<link[^>]*>", "", md)
    md = re.sub(r"<style.*?</style>", "", md, flags=re.S)
    # First setext H1 duplicates the frontmatter title; the chapter header replaces it.
    md = re.sub(r"^(?:.+)\n=+\n", "", md.lstrip("\n"), count=1)
    # Hero/logo images are rendered by the chapter header instead.
    md = re.sub(r'<img[^>]*class="logos"[^>]*/>', "", md)
    md = re.sub(r"<img style=\"width: 10px;\"[^>]*/>", "", md)
    # Runtime variables.
    md = re.sub(
        r'\[\[\s*Instruqt-Var key="(\w+)"[^\]]*\]\]',
        lambda m: VARS.get(m.group(1), f"‹{m.group(1)}›"),
        md,
    )
    # Instruqt tab buttons -> pill.
    md = re.sub(
        r'\[button label="([^"]+)"[^\]]*\]\(tab-\d+\)',
        lambda m: f'<span class="tab">{m.group(1)}</span>',
        md,
    )
    md = re.sub(r"```(\w+),run", r"```\1", md)
    # Raw <pre> blocks (login banner template) break at blank lines in pandoc; make them fenced code.
    md = re.sub(
        r"<pre>\n?(.*?)</pre>",
        lambda m: "\n```text\n" + html.unescape(m.group(1)).rstrip("\n") + "\n```\n",
        md, flags=re.S,
    )
    # A list that directly follows a "...:" line needs a blank line to be recognised.
    md = re.sub(r"(?m)^([^\n\-+*\s].*:)\n(?=[-+*] )", "\\1\n\n", md)
    # Inline img styles from the web layout (display:block, percentage sizes) fight the print CSS.
    md = re.sub(r"(<img\b[^>]*?)\s+style=(\"[^\"]*\"|'[^']*')", r"\1", md)
    # Chains of inline-block <p> wrappers used to line up button images.
    md = re.sub(
        r'<p style="[^"]*display:\s*inline-block[^"]*">(.*?)</p>',
        lambda m: m.group(1).strip(),
        md,
        flags=re.S,
    )
    # Animated demo GIFs -> still frame figure.
    def fig(m: re.Match) -> str:
        src = (TRACK / "assets" / m.group(1)).resolve()
        still = gif_still(src)
        name = src.stem.split("-", 1)[-1].replace("_", " ")
        return (
            f'\n\n<figure class="demo"><img src="{still.as_uri()}" alt="{html.escape(name)}"/>'
            f'<figcaption>Still frame from the animated walkthrough shown in the lab: '
            f'<em>{html.escape(name)}</em></figcaption></figure>\n\n'
        )
    md = re.sub(
        r"<div style='align: middle; margin: 15px;'>\s*<img class=\"animatedgif\" src=\"\.\./assets/([^\"]+)\"/>\s*</div>",
        fig,
        md,
    )
    md = re.sub(r"<br\s*/?>", "", md)
    md = md.replace("&emsp;", "")
    md = EMOJI.sub("", md)
    # Remaining relative asset paths.
    md = re.sub(
        r"\.\./assets/([^\s\"')]+)",
        lambda m: (TRACK / "assets" / m.group(1)).resolve().as_uri(),
        md,
    )
    return md


def pandoc(md: str) -> str:
    r = subprocess.run(
        ["pandoc", "-f", "markdown+alerts-implicit_figures", "-t", "html5", "--shift-heading-level-by=1",
         "--no-highlight", "--wrap=none"],
        input=md, text=True, capture_output=True, check=True,
    )
    return r.stdout


def postprocess(h: str) -> str:
    """Classify images by size and mark bare-URL links."""
    def img(m: re.Match) -> str:
        tag = m.group(0)
        src = re.search(r'src="file://([^"]+)"', tag)
        if not src:
            return tag
        p = Path(html.unescape(src.group(1)))
        if not p.exists():
            return tag
        w, hgt = dims(p)
        if 'class="' in tag:
            return tag
        if hgt <= 45 and w <= 200:
            cls = "btn"
            style = ""
        else:
            cls = "shot"
            style = f' style="width:min(100%, {round(w * 0.72)}px)"'
        return tag.replace("<img", f'<img class="{cls}"{style}', 1)
    h = re.sub(r"<img[^>]*>", img, h)
    h = re.sub(
        r'<a href="([^"]+)">\1</a>',
        lambda m: f'<a class="bare" href="{m.group(1)}">{m.group(1)}</a>',
        h,
    )
    # Pandoc alert wrapper -> our callout classes.
    h = h.replace('<div class="note">\n<div class="title">\n<p>Note</p>\n</div>',
                  '<div class="callout note"><div class="title">Note</div>')
    return h


CSS = """
@page { size: A4; margin: 18mm 16mm 20mm 16mm; }
:root {
  --green: #30ba78; --pine: #0c322c; --dark-green: #008657;
  --persimmon: #d9611a; --water: #2453ff; --ink: #1c1f1e; --muted: #5c6663;
  --rule: #d9e2de; --bg: #f3f7f5;
}
* { box-sizing: border-box; }
html, body { margin: 0; padding: 0; }
body { font-family: "Inter", "DejaVu Sans", Arial, sans-serif; color: var(--ink);
       font-size: 10.6pt; line-height: 1.5; }
p, li { orphans: 3; widows: 3; }
h1, h2, h3, h4 { color: var(--pine); line-height: 1.2; break-after: avoid; margin: 1.5em 0 .5em; }
h1 { font-size: 26pt; margin-top: 0; }
h2 { font-size: 16pt; margin-top: 1.8em; padding-bottom: .25em; border-bottom: 2px solid var(--green); }
h3 { font-size: 12.5pt; margin-top: 1.4em; }
h3 .hovereffect { border-left: 4px solid var(--green); padding-left: .5em; }
h2 .hovereffect { padding: 0; }
a { color: var(--water); text-decoration: none; }
a:not(.bare)[href^="http"]::after { content: " (" attr(href) ")"; color: var(--muted); font-size: 8.5pt; word-break: break-all; }
code, pre { font-family: "DejaVu Sans Mono", "Liberation Mono", monospace; }
code { background: var(--bg); padding: .05em .35em; border-radius: 3px; font-size: 9.4pt; }
pre { background: var(--bg); border-left: 4px solid var(--green); padding: .6em .9em; margin: .7em 0;
      white-space: pre-wrap; word-break: break-word; font-size: 9.2pt; line-height: 1.4; break-inside: avoid; }
pre code { background: none; padding: 0; font-size: inherit; }
ul, ol { padding-left: 1.4em; }
li { margin: .25em 0; }
li p { margin: .3em 0; }
table { border-collapse: collapse; margin: .8em 0; width: 100%; font-size: 10pt; break-inside: avoid; }
th, td { border: 1px solid var(--rule); padding: .4em .7em; vertical-align: middle; }
th { background: var(--bg); color: var(--pine); }
img { max-width: 100%; }
img.btn { height: 1.9em; vertical-align: middle; margin: 0 .15em; border: 1px solid var(--rule); border-radius: 4px; }
img.bottoms { height: 2em; vertical-align: middle; margin-left: .4em; border: 1px solid var(--rule); border-radius: 4px; }
img.shot { display: block; margin: .6em 0; border: 1px solid var(--rule); border-radius: 4px; break-inside: avoid; }
figure.demo { margin: 1em 0; break-inside: avoid; }
figure.demo img { width: 100%; border: 3px solid var(--green); border-radius: 6px; }
figcaption { font-size: 8.5pt; color: var(--muted); margin-top: .3em; }
.callout { border: 1px solid var(--rule); border-left: 5px solid var(--water); background: #f5f7ff;
           padding: .5em .9em; margin: .9em 0; border-radius: 4px; break-inside: avoid; }
.callout .title { font-weight: 700; color: var(--water); font-size: 9pt; text-transform: uppercase; letter-spacing: .05em; }
.callout p { margin: .3em 0; }
.tab { display: inline-block; background: var(--green); color: #fff; font-weight: 600; font-size: 9pt;
       padding: .05em .6em; border-radius: 999px; vertical-align: baseline; }
.highlightcopy { background: var(--pine); color: #fff; font-family: "DejaVu Sans Mono", monospace; font-weight: 500;
                 font-size: 9.4pt; padding: .1em .5em; border-radius: 3px; }
.smlm, .smlmext { color: var(--persimmon); }
.suse { color: var(--dark-green); }
.smls, .smlsext { color: var(--water); }
.companyname { color: var(--dark-green); }
.liberty { color: var(--pine); }
.sles { color: var(--dark-green); }

/* cover */
.cover { break-after: page; min-height: 240mm; display: flex; flex-direction: column; }
.cover .logo { color: var(--green); font-weight: 800; font-size: 30pt; letter-spacing: .08em; margin-bottom: 18mm; }
.cover .kicker { color: var(--green); font-weight: 700; letter-spacing: .12em; text-transform: uppercase; font-size: 10pt; }
.cover h1 { font-size: 34pt; margin: .2em 0 .6em; }
.cover .desc { font-size: 12pt; max-width: 150mm; color: #2f3a37; }
.cover .desc b { color: var(--dark-green); }
.cover .meta { margin-top: auto; color: var(--muted); font-size: 9.5pt; border-top: 1px solid var(--rule); padding-top: 3mm; }

/* front matter */
.front { break-after: page; }
.env-table td:first-child { font-weight: 600; white-space: nowrap; }
.toc ol { list-style: none; padding: 0; margin: 0; counter-reset: c; }
.toc li { display: flex; align-items: baseline; gap: .6em; padding: .45em 0; border-bottom: 1px dotted var(--rule); margin: 0; }
.toc li::before { counter-increment: c; content: counter(c, decimal-leading-zero); color: var(--green); font-weight: 700; min-width: 2em; }
.toc li .t { flex: 1; }
.toc li .pg { color: var(--muted); font-variant-numeric: tabular-nums; }

/* chapters */
.chapter { break-before: page; }
.chapter-head { margin-bottom: 1.2em; }
.chapter-head .kicker { color: var(--green); font-weight: 700; letter-spacing: .12em; text-transform: uppercase; font-size: 9pt; }
.chapter-head h1 { margin: .15em 0 .6em; }
.chapter-head img.hero { width: 100%; max-height: 62mm; object-fit: cover; border-radius: 8px; display: block; }
.chapter-head .machines { font-size: 9pt; color: var(--muted); margin-top: .5em; }
"""


def chapter_html(idx: int, folder: Path) -> tuple[str, str, str]:
    fm, body = split_frontmatter((folder / "assignment.md").read_text(encoding="utf-8"))
    title = EMOJI.sub("", fm["title"]).strip()
    kicker = f"CHAPTER {idx:02d}"
    hero_match = re.search(r'<img[^>]*class="logos"[^>]*src="\.\./assets/([^"]+)"', body)
    hero_tag = ""
    if hero_match:
        hero_tag = f'<img class="hero" src="{hero(TRACK / "assets" / hero_match.group(1)).as_uri()}" alt=""/>'
    tabs = [t["title"] for t in fm.get("tabs", [])]
    machines = ("Lab tabs used in this chapter: " + ", ".join(tabs)) if tabs else ""
    content = postprocess(pandoc(preprocess(body)))
    sec = (
        f'<section class="chapter" id="ch{idx}">'
        f'<div class="chapter-head"><div class="kicker">{kicker}</div>'
        f'<h1>{html.escape(title)}</h1>{hero_tag}'
        f'<div class="machines">{html.escape(machines)}</div></div>'
        f"{content}</section>"
    )
    return title, kicker, sec


def build_html(chapters: list[tuple[str, str, str]], pages: dict[str, int] | None) -> str:
    track = yaml.safe_load((TRACK / "track.yml").read_text(encoding="utf-8"))
    desc = re.sub(r"</?span[^>]*>", "", track["description"]).strip()
    toc_items = []
    for title, kicker, _ in chapters:
        pg = f'<span class="pg">{pages[kicker]}</span>' if pages and kicker in pages else ""
        toc_items.append(f'<li><span class="t">{html.escape(title)}</span>{pg}</li>')
    hours = round(track.get("timelimit", 0) / 3600, 1)
    head = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<title>{html.escape(TITLE)}</title><style>{CSS}</style></head><body>
<section class="cover">
  <div class="logo">SUSE</div>
  <div class="kicker">Hands-on lab guide</div>
  <h1>{html.escape(track['title'])}</h1>
  <div class="desc">{desc}</div>
  <div class="meta">Printable edition generated from the Instruqt track <code>{track['slug']}</code>
  on {date.today().isoformat()} · SUSE Technical Marketing · Track time limit {hours} h</div>
</section>
<section class="front">
  <h2>About this guide</h2>
  <p>This document is a print version of the interactive Instruqt workshop. The lab platform injects a few
  values at runtime that cannot appear in a static document. They are shown here as placeholders:</p>
  <table class="env-table">
    <tr><th>Placeholder</th><th>Meaning</th></tr>
    <tr><td>‹lab username›</td><td>The SUSE Multi-Linux Manager user created for your lab session</td></tr>
    <tr><td>‹lab password›</td><td>The password shown in the lab environment for that user</td></tr>
    <tr><td>‹sandbox-id›</td><td>The unique identifier of your Instruqt sandbox, part of every lab hostname</td></tr>
  </table>
  <p>Green pills such as <span class="tab">SMLM UI</span> refer to the tabs at the top of the Instruqt lab panel.
  Commands shown in shaded boxes are meant to be run in the terminal tab named in the surrounding text.
  Where the interactive lab plays an animated walkthrough, this guide shows a single still frame from it.</p>
  <h2>Lab environment</h2>
  <table class="env-table">
    <tr><th>Machine</th><th>Role</th></tr>
    <tr><td>SUSE Multi-Linux Manager</td><td>The management server, reached through the <span class="tab">SMLM UI</span> tab</td></tr>
    <tr><td>Ubuntu 24.04 LTS</td><td>Marketing workstation onboarded in chapter 2</td></tr>
    <tr><td>CentOS 7 QA and CentOS 7 Prod</td><td>Legacy systems patched and liberated in chapter 3</td></tr>
    <tr><td>SLES 15</td><td>SLES 15 SP5 system upgraded to SP6 in chapter 4 and used for automation in chapter 7</td></tr>
  </table>
  <h2>Contents</h2>
  <nav class="toc"><ol>{''.join(toc_items)}</ol></nav>
</section>
"""
    return head + "".join(sec for _, _, sec in chapters) + "</body></html>"


def render(html_path: Path, pdf_path: Path) -> None:
    profile = BUILD / "profile"
    profile.mkdir(exist_ok=True)
    cmd = [
        CHROMIUM, "--headless=new", "--no-sandbox", "--disable-gpu", "--hide-scrollbars",
        f"--user-data-dir={profile}", "--allow-file-access-from-files",
        "--run-all-compositor-stages-before-draw", "--virtual-time-budget=8000",
        "--no-pdf-header-footer", f"--print-to-pdf={pdf_path}", html_path.as_uri(),
    ]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    if not pdf_path.exists():
        print(r.stdout, r.stderr, file=sys.stderr)
        raise SystemExit("chromium did not produce a PDF")


def find_chapter_pages(pdf_path: Path, kickers: list[str]) -> dict[str, int]:
    reader = PdfReader(str(pdf_path))
    found: dict[str, int] = {}
    for i, page in enumerate(reader.pages, start=1):
        text = page.extract_text() or ""
        for k in kickers:
            if k not in found and k in text:
                found[k] = i
    return found


def footer_pdf(n: int) -> Path:
    fh = BUILD / "footer.html"
    fp = BUILD / "footer.pdf"
    pages = []
    for i in range(1, n + 1):
        txt = "" if i == 1 else (
            f'<span class="l">{html.escape(TITLE)}</span><span class="r">Page {i} of {n}</span>')
        pages.append(f'<div class="p">{f"<div class=\"f\">{txt}</div>" if txt else ""}</div>')
    fh.write_text(f"""<!doctype html><html><head><meta charset="utf-8"><style>
@page {{ size: A4; margin: 0; }}
body {{ margin: 0; font-family: "Inter", "DejaVu Sans", sans-serif; }}
.p {{ width: 210mm; height: 297mm; position: relative; break-after: page; }}
.p:last-child {{ break-after: auto; }}
.f {{ position: absolute; left: 16mm; right: 16mm; bottom: 9mm; display: flex; justify-content: space-between;
     font-size: 8pt; color: #5c6663; border-top: 1px solid #d9e2de; padding-top: 1.5mm; }}
</style></head><body>{''.join(pages)}</body></html>""", encoding="utf-8")
    if fp.exists():
        fp.unlink()
    render(fh, fp)
    return fp


def main() -> None:
    folders = sorted(p for p in TRACK.iterdir() if p.is_dir() and re.match(r"^\d\d-", p.name))
    chapters = [chapter_html(i, f) for i, f in enumerate(folders, start=1)]
    kickers = [k for _, k, _ in chapters]

    html_path = BUILD / "book.html"
    pdf1 = BUILD / "book_pass1.pdf"
    pdf2 = BUILD / "book_pass2.pdf"
    for p in (pdf1, pdf2):
        if p.exists():
            p.unlink()

    html_path.write_text(build_html(chapters, None), encoding="utf-8")
    render(html_path, pdf1)
    pages = find_chapter_pages(pdf1, kickers)
    missing = [k for k in kickers if k not in pages]
    if missing:
        raise SystemExit(f"could not locate chapter start pages for: {missing}")

    html_path.write_text(build_html(chapters, pages), encoding="utf-8")
    render(html_path, pdf2)
    pages2 = find_chapter_pages(pdf2, kickers)
    if pages2 != pages:
        # TOC numbers shifted layout; one more pass with the corrected numbers.
        pages = pages2
        html_path.write_text(build_html(chapters, pages), encoding="utf-8")
        pdf2.unlink()
        render(html_path, pdf2)

    reader = PdfReader(str(pdf2))
    n = len(reader.pages)
    foot = PdfReader(str(footer_pdf(n)))
    writer = PdfWriter()
    for i, page in enumerate(reader.pages):
        page.merge_page(foot.pages[i])
        writer.add_page(page)
    writer.add_outline_item("Cover", 0)
    writer.add_outline_item("About this guide and contents", 1)
    for title, kicker, _ in chapters:
        writer.add_outline_item(title, pages[kicker] - 1)
    writer.add_metadata({"/Title": TITLE, "/Author": "SUSE Technical Marketing",
                         "/Subject": "Printable guide for the Instruqt track smlms"})
    with OUT.open("wb") as fh:
        writer.write(fh)
    print(f"pages={n}")
    for title, kicker, _ in chapters:
        print(f"  p{pages[kicker]:>3}  {title}")
    print(f"wrote {OUT} ({OUT.stat().st_size/1024/1024:.1f} MB)")


if __name__ == "__main__":
    main()
