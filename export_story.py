#!/usr/bin/env python3
"""
Převodník příběhového Markdownu (.md) na čistý tiskový HTML/PDF scénář (A4).

Použití:
    python export_story.py stories/rubinova_hraze          # složka příběhu (najde story.md)
    python export_story.py stories/rubinova_hraze/story.md # konkrétní .md soubor
    python export_story.py                                 # převede všechny příběhy ve složce stories/
    python export_story.py stories/rubinova_hraze --no-open

Podporované zápisy kláves v textu:
    [[>]]  nebo  [[]]  nebo  <kbd></kbd>  -> obecná ikona tlačítka (▶ další krok)
    [[⚡]] nebo  <kbd>⚡</kbd>             -> vlastní symbol/popisek uvnitř klávesy
    <!-- poznámka pro YAML -->            -> v tisku skryto (čte AI při generování YAMLu)
"""

from __future__ import annotations

import argparse
from collections import Counter
import html
from pathlib import Path
import re
import webbrowser


KEY_PATTERN = re.compile(r"<kbd>(.*?)</kbd>|\[\[(.*?)\]\]", re.IGNORECASE)
COMMENT_PATTERN = re.compile(r"<!--(.*?)-->", re.DOTALL)
GENERIC_KEY_TOKENS = {"", ">", "▶", "►", "cue", "next", "step", "btn"}
GENERIC_KEY_SVG = (
    '<svg class="keycap-icon" viewBox="0 0 12 12" aria-hidden="true">'
    '<polygon points="3,1.8 10.5,6 3,10.2" fill="currentColor"/>'
    "</svg>"
)


def _render_keycap(label: str, *, small: bool = False) -> str:
    cls = "keycap small" if small else "keycap"
    if label == "__GENERIC__":
        return f'<kbd class="{cls} keycap-generic" title="Stiskni tlačítko scénáře">{GENERIC_KEY_SVG}</kbd>'
    return f'<kbd class="{cls}">{html.escape(label)}</kbd>'


def _format_inline(text: str, key_counts: Counter[str]) -> str:
    """Converts inline markdown, keycaps, and hidden HTML comments into print HTML."""
    tokens: list[str] = []

    def _stash(rendered_html: str) -> str:
        idx = len(tokens)
        tokens.append(rendered_html)
        return f"\x00TOK{idx}\x00"

    # 1. Stash HTML comments so they stay hidden in print (toggleable on screen)
    def _replace_comment(match: re.Match[str]) -> str:
        note = html.escape(match.group(1).strip())
        if not note:
            return ""
        return _stash(f'<span class="yaml-note" title="Skrytá poznámka (netiskne se)">{note}</span>')

    text = COMMENT_PATTERN.sub(_replace_comment, text)

    # 2. Stash keycap tags (<kbd>X</kbd> or [[X]])
    def _replace_key(match: re.Match[str]) -> str:
        raw_label = match.group(1) if match.group(1) is not None else match.group(2)
        label = raw_label.strip()
        if label.lower() in GENERIC_KEY_TOKENS:
            key_counts["__GENERIC__"] += 1
            return _stash(_render_keycap("__GENERIC__"))
        key_counts[label] += 1
        return _stash(_render_keycap(label))

    text = KEY_PATTERN.sub(_replace_key, text)

    # 3. Stash inline code
    def _replace_code(match: re.Match[str]) -> str:
        return _stash(f"<code>{html.escape(match.group(1))}</code>")

    text = re.sub(r"`([^`]+)`", _replace_code, text)

    # 4. Escape remaining raw HTML
    text = html.escape(text)

    # 5. Basic emphasis (**bold**, *italic*, ~~strike~~)
    text = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", text)
    text = re.sub(r"__(.+?)__", r"<strong>\1</strong>", text)
    text = re.sub(r"(?<!\*)\*(?!\*)(.+?)(?<!\*)\*(?!\*)", r"<em>\1</em>", text)
    text = re.sub(r"~~(.+?)~~", r"<del>\1</del>", text)

    # 6. Restore stashed HTML tokens
    for idx, rendered in enumerate(tokens):
        text = text.replace(f"\x00TOK{idx}\x00", rendered)

    return text


def markdown_to_html(md_text: str) -> tuple[str, str, Counter[str]]:
    """
    Lightweight zero-dependency Markdown -> HTML converter tailored for printed stories.
    Returns (body_html, document_title, key_counts).
    """
    # Normalize line endings and collapse multi-line HTML comments into single-line placeholders
    md_text = md_text.replace("\r\n", "\n").replace("\r", "\n")

    lines = md_text.split("\n")
    blocks: list[str] = []
    key_counts: Counter[str] = Counter()
    doc_title = ""

    paragraph_lines: list[str] = []
    list_items: list[str] = []
    quote_lines: list[str] = []

    def flush_paragraph():
        if paragraph_lines:
            joined = "<br>\n".join(_format_inline(ln, key_counts) for ln in paragraph_lines)
            blocks.append(f"<p>{joined}</p>")
            paragraph_lines.clear()

    def flush_list():
        if list_items:
            items_html = "\n".join(f"  <li>{_format_inline(item, key_counts)}</li>" for item in list_items)
            blocks.append(f"<ul>\n{items_html}\n</ul>")
            list_items.clear()

    def flush_quote():
        if quote_lines:
            joined = "<br>\n".join(_format_inline(ln, key_counts) for ln in quote_lines)
            blocks.append(f"<blockquote>{joined}</blockquote>")
            quote_lines.clear()

    def flush_all():
        flush_paragraph()
        flush_list()
        flush_quote()

    i = 0
    while i < len(lines):
        raw_line = lines[i]
        stripped = raw_line.strip()

        # Blank line separates blocks
        if not stripped:
            flush_all()
            i += 1
            continue

        # Multi-line standalone comment block
        if stripped.startswith("<!--") and "-->" not in stripped:
            flush_all()
            comment_buf = [stripped]
            i += 1
            while i < len(lines):
                comment_buf.append(lines[i])
                if "-->" in lines[i]:
                    break
                i += 1
            full_comment = "\n".join(comment_buf)
            rendered = _format_inline(full_comment, key_counts)
            if rendered:
                blocks.append(f'<div class="yaml-note-block">{rendered}</div>')
            i += 1
            continue

        # Standalone single-line comment
        if stripped.startswith("<!--") and stripped.endswith("-->") and stripped.count("<!--") == 1:
            flush_all()
            rendered = _format_inline(stripped, key_counts)
            if rendered:
                blocks.append(f'<div class="yaml-note-block">{rendered}</div>')
            i += 1
            continue

        # Horizontal rule
        if re.match(r"^(-{3,}|\*{3,}|_{3,})$", stripped):
            flush_all()
            blocks.append("<hr>")
            i += 1
            continue

        # Headings (# .. ####)
        heading_match = re.match(r"^(#{1,4})\s+(.*)$", stripped)
        if heading_match:
            flush_all()
            level = len(heading_match.group(1))
            heading_text = heading_match.group(2).strip()
            if level == 1 and not doc_title:
                doc_title = COMMENT_PATTERN.sub("", heading_text).strip()
            blocks.append(f"<h{level}>{_format_inline(heading_text, key_counts)}</h{level}>")
            i += 1
            continue

        # Blockquote
        if stripped.startswith(">"):
            flush_paragraph()
            flush_list()
            quote_lines.append(stripped[1:].lstrip())
            i += 1
            continue

        # Unordered list item
        list_match = re.match(r"^[-*+]\s+(.*)$", stripped)
        if list_match:
            flush_paragraph()
            flush_quote()
            list_items.append(list_match.group(1))
            i += 1
            continue

        # Regular paragraph line
        flush_list()
        flush_quote()
        paragraph_lines.append(stripped)
        i += 1

    flush_all()
    return "\n".join(blocks), doc_title, key_counts


def build_html_document(title: str, body_html: str, key_counts: Counter[str], source_name: str) -> str:
    if key_counts:
        summary_parts = [
            f'<span class="summary-chip">{_render_keycap(k, small=True)} × {v}</span>'
            for k, v in key_counts.items()
        ]
        summary_html = " ".join(summary_parts)
    else:
        summary_html = '<span class="summary-empty">Žádné klávesy nenalezeny</span>'

    safe_title = html.escape(title or source_name)

    return f"""<!DOCTYPE html>
<html lang="cs">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>{safe_title}</title>
  <style>
    @page {{
      size: A4;
      margin: 13mm 15mm 14mm 15mm;
    }}

    :root {{
      --font-size: 11.5pt;
      --line-height: 1.48;
      --text-color: #161616;
      --muted-color: #555555;
      --border-color: #d8d4cc;
      --key-bg: #181818;
      --key-fg: #ffffff;
      --key-border: #000000;
      --key-shadow: #4a4a4a;
    }}

    body.light-keys {{
      --key-bg: #f4f4f4;
      --key-fg: #111111;
      --key-border: #222222;
      --key-shadow: #222222;
    }}

    * {{
      box-sizing: border-box;
    }}

    body {{
      margin: 0;
      padding: 0;
      background: #eceae4;
      color: var(--text-color);
      font-family: Georgia, "Palatino Linotype", "Book Antiqua", serif;
      font-size: var(--font-size);
      line-height: var(--line-height);
      -webkit-print-color-adjust: exact;
      print-color-adjust: exact;
    }}

    /* Horní lišta jen na obrazovce (při tisku zmizí) */
    .toolbar {{
      position: sticky;
      top: 0;
      z-index: 100;
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      padding: 12px 22px;
      background: #1f2328;
      color: #f5f5f5;
      font-family: system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
      font-size: 14px;
      box-shadow: 0 2px 10px rgba(0, 0, 0, 0.25);
    }}

    .toolbar-left {{
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 10px;
    }}

    .toolbar-actions {{
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 10px;
    }}

    .summary-chip {{
      display: inline-flex;
      align-items: center;
      gap: 5px;
      background: rgba(255, 255, 255, 0.1);
      padding: 3px 9px;
      border-radius: 6px;
      font-size: 13px;
    }}

    .summary-empty {{
      color: #b0b8c0;
      font-style: italic;
    }}

    .btn {{
      border: 1px solid rgba(255, 255, 255, 0.25);
      background: rgba(255, 255, 255, 0.1);
      color: #ffffff;
      padding: 7px 13px;
      border-radius: 6px;
      font-size: 13.5px;
      font-weight: 600;
      cursor: pointer;
    }}

    .btn:hover {{
      background: rgba(255, 255, 255, 0.2);
    }}

    .btn-primary {{
      background: #c62828;
      border-color: #b71c1c;
    }}

    .btn-primary:hover {{
      background: #d32f2f;
    }}

    /* A4 stránka */
    .page {{
      max-width: 210mm;
      min-height: 297mm;
      margin: 20px auto 32px auto;
      padding: 13mm 15mm 14mm 15mm;
      background: #ffffff;
      box-shadow: 0 8px 30px rgba(0, 0, 0, 0.14);
    }}

    h1, h2, h3, h4 {{
      font-family: system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
      color: #111111;
      line-height: 1.22;
      break-after: avoid;
      page-break-after: avoid;
    }}

    h1 {{
      font-size: 17pt;
      margin: 0 0 10pt 0;
      padding-bottom: 4pt;
      border-bottom: 2px solid #222222;
    }}

    h2 {{
      font-size: 13pt;
      margin: 13pt 0 6pt 0;
      padding-bottom: 2pt;
      border-bottom: 1px solid var(--border-color);
    }}

    h3 {{
      font-size: 11.5pt;
      margin: 10pt 0 4pt 0;
      color: #333333;
    }}

    p {{
      margin: 0 0 7.5pt 0;
      orphans: 3;
      widows: 3;
    }}

    ul {{
      margin: 0 0 8pt 0;
      padding-left: 18pt;
    }}

    li {{
      margin-bottom: 3.5pt;
    }}

    blockquote {{
      margin: 12pt 0;
      padding: 6pt 12pt;
      border-left: 3px solid #888888;
      color: #333333;
      font-style: italic;
      background: #faf9f6;
    }}

    hr {{
      border: 0;
      border-top: 1px solid var(--border-color);
      margin: 16pt 0;
    }}

    /* Ikona klávesy (výrazná i v přítmí u luceren) */
    kbd.keycap {{
      display: inline-flex;
      align-items: center;
      justify-content: center;
      min-width: 1.55em;
      height: 1.45em;
      padding: 0 0.42em;
      margin: 0 0.18em;
      vertical-align: 0.06em;
      font-family: system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
      font-size: 0.82em;
      font-weight: 800;
      line-height: 1;
      letter-spacing: 0.02em;
      color: var(--key-fg);
      background: var(--key-bg);
      border: 1.5px solid var(--key-border);
      border-bottom-width: 3px;
      border-radius: 5px;
      box-shadow: 0 1px 0 var(--key-shadow);
      -webkit-print-color-adjust: exact;
      print-color-adjust: exact;
    }}

    kbd.keycap.small {{
      font-size: 12px;
      min-width: 1.4em;
      height: 1.4em;
      border-bottom-width: 2px;
      background: #111111;
      color: #ffffff;
      border-color: #ffffff;
      box-shadow: none;
    }}

    kbd.keycap-generic {{
      min-width: 1.7em;
      padding: 0 0.35em;
    }}

    .keycap-icon {{
      width: 0.78em;
      height: 0.78em;
      display: block;
    }}

    /* Skryté poznámky <!-- ... --> (v tisku vždy neviditelné) */
    .yaml-note,
    .yaml-note-block {{
      display: none;
    }}

    body.show-notes .yaml-note {{
      display: inline;
      font-family: system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
      font-size: 0.72em;
      color: #7c4d00;
      background: #fff4d6;
      border: 1px dashed #d8a63a;
      border-radius: 4px;
      padding: 1px 6px;
      margin: 0 4px;
      vertical-align: 0.05em;
    }}

    body.show-notes .yaml-note-block {{
      display: block;
      margin: 6pt 0;
    }}

    @media print {{
      body {{
        background: #ffffff;
      }}
      .toolbar {{
        display: none !important;
      }}
      .page {{
        max-width: none;
        min-height: 0;
        margin: 0;
        padding: 0;
        box-shadow: none;
      }}
      .yaml-note,
      .yaml-note-block {{
        display: none !important;
      }}
    }}
  </style>
</head>
<body>
  <div class="toolbar">
    <div class="toolbar-left">
      <strong>{html.escape(source_name)}</strong>
      <span>|</span>
      <span>Klávesy: {summary_html}</span>
    </div>
    <div class="toolbar-actions">
      <button class="btn" type="button" onclick="adjustFont(-0.5)" title="Zmenšit písmo">A−</button>
      <span id="fontSizeLabel" style="font-size: 13px; min-width: 44px; text-align: center;">11.5pt</span>
      <button class="btn" type="button" onclick="adjustFont(0.5)" title="Zvětšit písmo">A+</button>
      <button class="btn" type="button" onclick="document.body.classList.toggle('show-notes')">
        Zobrazit / skrýt poznámky
      </button>
      <button class="btn" type="button" onclick="document.body.classList.toggle('light-keys')">
        Tmavé / světlé klávesy
      </button>
      <button class="btn btn-primary" type="button" onclick="window.print()">
        Uložit jako PDF / Tisk (Ctrl+P)
      </button>
    </div>
  </div>

  <main class="page">
{body_html}
  </main>

  <script>
    let currentPt = 11.5;
    function adjustFont(delta) {{
      currentPt = Math.max(8.5, Math.min(16, Math.round((currentPt + delta) * 10) / 10));
      document.documentElement.style.setProperty('--font-size', currentPt + 'pt');
      document.getElementById('fontSizeLabel').textContent = currentPt + 'pt';
    }}
  </script>
</body>
</html>
"""


def export_file(md_path: Path, output_path: Path | None = None, open_browser: bool = True) -> Path:
    md_text = md_path.read_text(encoding="utf-8")
    body_html, title, key_counts = markdown_to_html(md_text)
    out_path = output_path or md_path.with_suffix(".html")
    html_doc = build_html_document(title, body_html, key_counts, md_path.name)
    out_path.write_text(html_doc, encoding="utf-8")

    counts_str = ", ".join(
        f"[{'▶' if k == '__GENERIC__' else k}]×{v}" for k, v in key_counts.items()
    ) or "žádné"
    print(f"[Export] {md_path} -> {out_path} (klávesy: {counts_str})")

    if open_browser:
        webbrowser.open(out_path.resolve().as_uri())

    return out_path


def _resolve_md_targets(raw_paths: list[str], repo_root: Path) -> list[Path]:
    targets: list[Path] = []
    if raw_paths:
        for raw in raw_paths:
            p = Path(raw)
            if p.is_dir():
                preferred = p / "story.md"
                if preferred.is_file():
                    targets.append(preferred)
                else:
                    md_files = sorted(p.glob("*.md"))
                    if md_files:
                        targets.extend(md_files)
                    else:
                        print(f"[Export] VAROVÁNÍ: Ve složce '{p}' nebyl nalezen žádný .md soubor.")
            else:
                targets.append(p)
        return targets

    stories_dir = repo_root / "stories"
    if not stories_dir.is_dir():
        return targets

    for entry in sorted(stories_dir.iterdir()):
        if entry.is_dir():
            preferred = entry / "story.md"
            if preferred.is_file():
                targets.append(preferred)
            else:
                targets.extend(sorted(entry.glob("*.md")))
        elif entry.is_file() and entry.suffix.lower() == ".md" and entry.name.lower() != "readme.md":
            targets.append(entry)
    return targets


def main():
    parser = argparse.ArgumentParser(
        description="Převede příběhový Markdown (.md) na tiskový A4 HTML/PDF scénář."
    )
    parser.add_argument(
        "files",
        nargs="*",
        help="Cesta ke složce příběhu nebo .md souborům (bez argumentu převede vše v stories/).",
    )
    parser.add_argument(
        "--no-open",
        action="store_true",
        help="Neotevírat vygenerované HTML automaticky v prohlížeči.",
    )
    args = parser.parse_args()

    repo_root = Path(__file__).resolve().parent
    targets = _resolve_md_targets(args.files, repo_root)

    if not targets:
        print("[Export] Nebyly nalezeny žádné .md soubory k exportu.")
        return

    for md_path in targets:
        if not md_path.is_file():
            print(f"[Export] CHYBA: Soubor neexistuje: {md_path}")
            continue
        export_file(md_path, open_browser=not args.no_open)


if __name__ == "__main__":
    main()
