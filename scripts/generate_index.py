#!/usr/bin/env python3
"""Generate an academic index.html catalog for all HTML/PDF notes in this repo.

Can be run in two modes:
1. Local update (default): writes `index.html` in the repository root.
2. Staging build (`--out-dir _site`): copies publishable files into `_site`
   and writes `_site/index.html` for GitHub Pages deployment.
"""

from __future__ import annotations

import argparse
import html
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import quote

EXCLUDED_DIRS = {".git", ".github", "scripts", "_site", "__pycache__", "node_modules", ".vscode"}
EXCLUDED_ROOT_FILES = {"index.html", "404.html", "README.md", ".gitignore"}
NOTE_EXTENSIONS = {".html", ".htm", ".pdf"}


@dataclass
class NoteMeta:
    rel_path: str
    href: str
    title: str
    subtitle: str
    description: str
    category: str
    ext: str
    updated: str


class NoteHTMLParser(HTMLParser):
    """Extract title, doc-title, doc-subtitle, meta description, and overview text."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.in_title = False
        self.title_parts: list[str] = []

        self.doc_title_depth = 0
        self.doc_title_parts: list[str] = []

        self.h1_depth = 0
        self.h1_parts: list[str] = []
        self.got_h1 = False

        self.subtitle_depth = 0
        self.subtitle_parts: list[str] = []

        self.callout_depth = 0
        self.callout_label_depth = 0
        self.callout_p_depth = 0
        self.callout_p_parts: list[str] = []
        self.got_callout_p = False

        self.body_depth = 0
        self.p_depth = 0
        self.first_p_parts: list[str] = []
        self.got_first_p = False

        self.meta_description = ""
        self.skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        classes = set(attr_map.get("class", "").split())
        tag_l = tag.lower()

        if tag_l in {"script", "style", "noscript", "svg"}:
            self.skip_depth += 1
            return
        if self.skip_depth > 0:
            return

        if tag_l == "meta" and attr_map.get("name", "").lower() == "description":
            content = attr_map.get("content", "").strip()
            if content and not self.meta_description:
                self.meta_description = content

        if tag_l == "title":
            self.in_title = True

        if tag_l == "body":
            self.body_depth += 1

        if tag_l == "h1" and "doc-title" in classes and self.doc_title_depth == 0:
            self.doc_title_depth = 1
        elif self.doc_title_depth > 0:
            self.doc_title_depth += 1

        if tag_l == "h1" and not self.got_h1 and self.h1_depth == 0:
            self.h1_depth = 1
        elif self.h1_depth > 0:
            self.h1_depth += 1

        if "doc-subtitle" in classes and self.subtitle_depth == 0:
            self.subtitle_depth = 1
        elif self.subtitle_depth > 0:
            self.subtitle_depth += 1

        if "callout" in classes and not self.got_callout_p and self.callout_depth == 0:
            self.callout_depth = 1
        elif self.callout_depth > 0:
            self.callout_depth += 1
            if "callout-label" in classes and self.callout_label_depth == 0:
                self.callout_label_depth = 1
            elif self.callout_label_depth > 0:
                self.callout_label_depth += 1
            if tag_l == "p" and self.callout_label_depth == 0 and self.callout_p_depth == 0:
                self.callout_p_depth = 1
            elif self.callout_p_depth > 0:
                self.callout_p_depth += 1

        if self.body_depth > 0 and not self.got_first_p:
            if tag_l == "p" and self.callout_depth == 0 and self.p_depth == 0:
                self.p_depth = 1
            elif self.p_depth > 0:
                self.p_depth += 1

    def handle_endtag(self, tag: str) -> None:
        tag_l = tag.lower()
        if tag_l in {"script", "style", "noscript", "svg"} and self.skip_depth > 0:
            self.skip_depth -= 1
            return
        if self.skip_depth > 0:
            return

        if tag_l == "title":
            self.in_title = False
        if tag_l == "body" and self.body_depth > 0:
            self.body_depth -= 1

        if self.doc_title_depth > 0:
            self.doc_title_depth -= 1

        if self.h1_depth > 0:
            self.h1_depth -= 1
            if self.h1_depth == 0:
                self.got_h1 = True

        if self.subtitle_depth > 0:
            self.subtitle_depth -= 1

        if self.callout_depth > 0:
            if self.callout_p_depth > 0:
                self.callout_p_depth -= 1
                if self.callout_p_depth == 0 and self.callout_p_parts:
                    self.got_callout_p = True
            if self.callout_label_depth > 0:
                self.callout_label_depth -= 1
            self.callout_depth -= 1

        if self.p_depth > 0:
            self.p_depth -= 1
            if self.p_depth == 0 and self.first_p_parts:
                self.got_first_p = True

    def handle_data(self, data: str) -> None:
        if self.skip_depth > 0:
            return
        if self.in_title:
            self.title_parts.append(data)
        if self.doc_title_depth > 0:
            self.doc_title_parts.append(data)
        if self.h1_depth > 0:
            self.h1_parts.append(data)
        if self.subtitle_depth > 0:
            self.subtitle_parts.append(data)
        if self.callout_p_depth > 0 and self.callout_label_depth == 0:
            self.callout_p_parts.append(data)
        if self.p_depth > 0:
            self.first_p_parts.append(data)


def clean_ws(text: str) -> str:
    text = re.sub(r"\s*•\s*", " • ", text)
    return re.sub(r"\s+", " ", text).strip()


def truncate_safe(text: str, max_len: int = 460) -> str:
    """Truncate prose without splitting inside inline $...$ KaTeX expressions."""
    if len(text) <= max_len:
        return text
    # Avoid breaking inside $...$ math delimiters
    in_math = False
    last_safe_space = -1
    for i, ch in enumerate(text):
        if i >= max_len and not in_math:
            break
        if ch == "$" and (i == 0 or text[i - 1] != "\\"):
            in_math = not in_math
        elif ch == " " and not in_math and i <= max_len:
            last_safe_space = i
    if last_safe_space > max_len // 2:
        return text[:last_safe_space].rstrip(" ,;:") + "…"
    return text[:max_len].rstrip() + "…"


def filename_to_title(path: Path) -> str:
    stem = path.stem.replace("_", " ").replace("-", " ")
    return clean_ws(stem).title()


def get_git_updated_date(root: Path, rel_posix: str, abs_path: Path) -> str:
    try:
        res = subprocess.run(
            ["git", "log", "-1", "--format=%cs", "--", rel_posix],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=5,
        )
        date_str = res.stdout.strip()
        if res.returncode == 0 and re.fullmatch(r"\d{4}-\d{2}-\d{2}", date_str):
            return date_str
    except Exception:
        pass
    return datetime.fromtimestamp(abs_path.stat().st_mtime).strftime("%Y-%m-%d")


def parse_note(root: Path, path: Path) -> NoteMeta:
    rel = path.relative_to(root)
    rel_posix = rel.as_posix()
    href = quote(rel_posix, safe="/")
    ext = path.suffix.lower().lstrip(".")
    category = (
        clean_ws(rel.parts[0].replace("_", " ").replace("-", " ")).title()
        if len(rel.parts) > 1
        else "General"
    )
    updated = get_git_updated_date(root, rel_posix, path)

    if path.suffix.lower() == ".pdf":
        return NoteMeta(
            rel_path=rel_posix,
            href=href,
            title=filename_to_title(path),
            subtitle="PDF Document",
            description="",
            category=category,
            ext="PDF",
            updated=updated,
        )

    raw_html = path.read_text(encoding="utf-8", errors="replace")
    parser = NoteHTMLParser()
    parser.feed(raw_html)
    parser.close()

    doc_title = clean_ws("".join(parser.doc_title_parts))
    h1_title = clean_ws("".join(parser.h1_parts))
    head_title = clean_ws("".join(parser.title_parts))
    title = doc_title or h1_title or head_title or filename_to_title(path)

    subtitle = clean_ws("".join(parser.subtitle_parts))
    if not subtitle and head_title and head_title != title:
        subtitle = head_title

    desc = (
        clean_ws(parser.meta_description)
        or clean_ws("".join(parser.callout_p_parts))
        or clean_ws("".join(parser.first_p_parts))
    )
    desc = truncate_safe(desc, 620) if desc else ""

    return NoteMeta(
        rel_path=rel_posix,
        href=href,
        title=title,
        subtitle=subtitle,
        description=desc,
        category=category,
        ext="HTML",
        updated=updated,
    )


def discover_notes(root: Path) -> list[NoteMeta]:
    notes: list[NoteMeta] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(
            d for d in dirnames if d not in EXCLUDED_DIRS and not d.startswith(".")
        )
        current = Path(dirpath)
        for fname in sorted(filenames):
            if fname.startswith("."):
                continue
            fpath = current / fname
            if current == root and fname in EXCLUDED_ROOT_FILES:
                continue
            if fpath.suffix.lower() not in NOTE_EXTENSIONS:
                continue
            notes.append(parse_note(root, fpath))

    notes.sort(key=lambda n: (n.category != "General", n.category.lower(), n.title.lower()))
    return notes


def render_index_html(notes: list[NoteMeta]) -> str:
    count = len(notes)
    count_label = f"{count} Note" if count == 1 else f"{count} Notes"
    categories = sorted({n.category for n in notes})
    show_categories = len(categories) > 1 or (len(categories) == 1 and categories[0] != "General")

    cards_html: list[str] = []
    for idx, note in enumerate(notes, start=1):
        title_esc = html.escape(note.title)
        subtitle_esc = html.escape(note.subtitle)
        desc_esc = html.escape(note.description)
        rel_esc = html.escape(note.rel_path)
        href_esc = html.escape(note.href, quote=True)
        cat_esc = html.escape(note.category)
        updated_esc = html.escape(note.updated)

        meta_parts: list[str] = []
        if show_categories:
            meta_parts.append(f'<span class="note-badge">{cat_esc}</span>')
        if note.ext != "HTML":
            meta_parts.append(f'<span class="note-badge">{html.escape(note.ext)}</span>')
        if subtitle_esc:
            meta_parts.append(f"<span>{subtitle_esc}</span>")
        meta_line = '<span class="sep">&bull;</span>'.join(meta_parts)

        search_blob = html.escape(
            f"{note.title} {note.subtitle} {note.category} {note.rel_path} {note.description}".lower(),
            quote=True,
        )

        desc_block = f'<p class="note-desc">{desc_esc}</p>' if desc_esc else ""
        meta_block = f'<div class="note-meta">{meta_line}</div>' if meta_line else ""

        cards_html.append(
            f"""      <article class="note-card" data-search="{search_blob}">
        <div class="note-head">
          <h2 class="note-title">
            <span class="note-num">{idx:02d}.</span>
            <a href="{href_esc}">{title_esc}</a>
          </h2>
          <span class="note-file">{rel_esc}</span>
        </div>
        {meta_block}
        {desc_block}
        <div class="note-actions">
          <a class="note-open" href="{href_esc}">Open Notes &rarr;</a>
          <span class="note-updated">Updated: {updated_esc}</span>
        </div>
      </article>"""
        )

    if not cards_html:
        notes_section = """      <div class="callout">
        <div class="callout-label">No Notes Yet</div>
        <p>Add an <code>.html</code> or <code>.pdf</code> file to this repository and push to automatically publish it here.</p>
      </div>"""
    else:
        notes_section = "\n".join(cards_html)

    toc_items: list[str] = []
    for idx, note in enumerate(notes, start=1):
        toc_items.append(
            f'        <li class="toc-item">'
            f'<a href="{html.escape(note.href, quote=True)}">{idx:02d}. {html.escape(note.title)}</a>'
            f'<span class="toc-dots"></span>'
            f'<span class="toc-tag">{html.escape(note.subtitle or note.ext)}</span>'
            f"</li>"
        )
    toc_block = (
        "\n".join(toc_items)
        if toc_items
        else '        <li class="toc-item"><span>No notes indexed yet.</span></li>'
    )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Course Notes &amp; Study Archive</title>

  <!-- Computer Modern Web Fonts -->
  <link rel="stylesheet" href="https://cdn.jsdelivr.net/gh/dreampulse/computer-modern-web-font@master/fonts.css" />

  <!-- KaTeX for inline math in note abstracts -->
  <link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/katex.min.css" />
  <script defer src="https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/katex.min.js"></script>
  <script defer src="https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/contrib/auto-render.min.js"></script>

  <style>
    :root {{
      --ink: #000000;
      --ink-muted: #333333;
      --paper: #ffffff;
      --rule: #000000;
      --rule-light: #cccccc;
      --soft-bg: #fafafa;
    }}

    * {{
      box-sizing: border-box;
    }}

    body {{
      margin: 0;
      padding: 32px 18px 64px;
      background-color: var(--paper);
      color: var(--ink);
      font-family: "Computer Modern Sans", "CMU Sans Serif", "Latin Modern Sans", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      font-size: 15.5px;
      line-height: 1.65;
      -webkit-font-smoothing: antialiased;
    }}

    .page {{
      max-width: 900px;
      margin: 0 auto;
      background: var(--paper);
    }}

    .doc-header {{
      text-align: center;
      margin-bottom: 28px;
    }}

    .doc-title {{
      font-size: 30px;
      font-weight: 700;
      letter-spacing: 0.01em;
      margin: 0 0 12px;
      line-height: 1.2;
    }}

    .header-rule {{
      border: 0;
      border-top: 1.5px solid var(--rule);
      margin: 0;
    }}

    .doc-subtitle {{
      font-size: 14.5px;
      color: var(--ink);
      margin: 10px 0;
      line-height: 1.45;
    }}

    .doc-subtitle span.sep,
    .note-meta span.sep {{
      margin: 0 8px;
    }}

    .toc-box {{
      border: 1px solid var(--rule);
      border-radius: 0;
      padding: 16px 20px;
      margin: 20px 0 24px;
      background: #ffffff;
    }}

    .toc-title {{
      font-size: 15px;
      font-weight: 700;
      text-transform: uppercase;
      letter-spacing: 0.06em;
      margin: 0 0 12px;
      border-bottom: 1px solid var(--rule);
      padding-bottom: 6px;
    }}

    .toc-list {{
      list-style: none;
      margin: 0;
      padding: 0;
    }}

    .toc-item {{
      display: flex;
      align-items: baseline;
      margin: 6px 0;
      font-size: 14.5px;
    }}

    .toc-item a {{
      color: var(--ink);
      text-decoration: none;
      font-weight: 700;
    }}

    .toc-item a:hover {{
      text-decoration: underline;
    }}

    .toc-dots {{
      flex: 1;
      border-bottom: 1px dotted #555555;
      margin: 0 8px;
      min-width: 16px;
      transform: translateY(-3px);
    }}

    .toc-tag {{
      font-family: "Computer Modern Typewriter", "CMU Typewriter Text", monospace;
      font-size: 12.5px;
      color: var(--ink-muted);
      white-space: nowrap;
    }}

    .search-bar {{
      display: flex;
      align-items: center;
      gap: 10px;
      margin: 0 0 22px;
    }}

    .search-input {{
      flex: 1;
      border: 1px solid var(--rule);
      border-radius: 0;
      padding: 9px 12px;
      font-family: inherit;
      font-size: 14.5px;
      background: #ffffff;
      color: var(--ink);
      outline: none;
    }}

    .search-input:focus {{
      border-width: 1.5px;
      background: var(--soft-bg);
    }}

    .search-count {{
      font-family: "Computer Modern Typewriter", "CMU Typewriter Text", monospace;
      font-size: 12.5px;
      color: var(--ink-muted);
      white-space: nowrap;
    }}

    .notes-list {{
      display: flex;
      flex-direction: column;
      gap: 16px;
    }}

    .note-card {{
      border: 1px solid var(--rule);
      border-left: 3.5px solid var(--rule);
      padding: 15px 18px;
      background: #ffffff;
    }}

    .note-card.hidden {{
      display: none;
    }}

    .note-head {{
      display: flex;
      flex-wrap: wrap;
      align-items: baseline;
      justify-content: space-between;
      gap: 8px 14px;
      margin-bottom: 4px;
    }}

    .note-title {{
      margin: 0;
      font-size: 19px;
      font-weight: 700;
      line-height: 1.3;
    }}

    .note-num {{
      font-family: "Computer Modern Typewriter", "CMU Typewriter Text", monospace;
      font-size: 15px;
      margin-right: 4px;
    }}

    .note-title a {{
      color: var(--ink);
      text-decoration: none;
    }}

    .note-title a:hover {{
      text-decoration: underline;
    }}

    .note-file {{
      font-family: "Computer Modern Typewriter", "CMU Typewriter Text", monospace;
      font-size: 12.5px;
      color: var(--ink-muted);
    }}

    .note-meta {{
      font-size: 13.5px;
      color: var(--ink-muted);
      margin-bottom: 8px;
    }}

    .note-badge {{
      display: inline-block;
      border: 1px solid var(--rule);
      padding: 1px 6px;
      font-size: 11.5px;
      font-weight: 700;
      text-transform: uppercase;
      letter-spacing: 0.04em;
      color: var(--ink);
      background: var(--soft-bg);
    }}

    .note-desc {{
      margin: 0 0 11px;
      font-size: 14.5px;
    }}

    .note-actions {{
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
      padding-top: 8px;
      border-top: 1px dotted var(--rule-light);
      font-size: 13.5px;
    }}

    .note-open {{
      display: inline-block;
      border: 1px solid var(--rule);
      padding: 4px 12px;
      color: #ffffff;
      background: #000000;
      text-decoration: none;
      font-weight: 700;
      font-size: 13.5px;
    }}

    .note-open:hover {{
      background: #222222;
    }}

    .note-updated {{
      font-family: "Computer Modern Typewriter", "CMU Typewriter Text", monospace;
      font-size: 12.5px;
      color: var(--ink-muted);
    }}

    .callout {{
      border: 1px solid var(--rule);
      padding: 12px 16px;
      margin: 14px 0 18px;
      background: #ffffff;
    }}

    .callout-label {{
      font-weight: 700;
      text-transform: uppercase;
      font-size: 12.5px;
      letter-spacing: 0.05em;
      display: inline-block;
      border-bottom: 1px solid var(--rule);
      margin-bottom: 7px;
      padding-bottom: 1px;
    }}

    .doc-footer {{
      margin-top: 40px;
      padding-top: 12px;
      border-top: 1.5px solid var(--rule);
      font-size: 13px;
      color: var(--ink-muted);
      text-align: center;
    }}

    @media print {{
      .search-bar {{
        display: none;
      }}
      body {{
        padding: 0;
        font-size: 11pt;
      }}
      a {{
        color: #000000 !important;
        text-decoration: none !important;
      }}
    }}

    @media (max-width: 600px) {{
      body {{
        padding: 16px 12px 48px;
        font-size: 15px;
      }}
      .doc-title {{
        font-size: 24px;
      }}
      .toc-dots,
      .toc-tag {{
        display: none;
      }}
    }}
  </style>
</head>
<body>
  <main class="page">
    <header class="doc-header">
      <h1 class="doc-title">Course Notes</h1>
      <hr class="header-rule" />
      <div class="doc-subtitle">
        Study Notes &amp; Reference Archive<span class="sep">&bull;</span>{count_label}
      </div>
      <hr class="header-rule" />
    </header>

    <nav class="toc-box" aria-label="Notes Directory">
      <div class="toc-title">Contents</div>
      <ul class="toc-list">
{toc_block}
      </ul>
    </nav>

    <div class="search-bar">
      <input
        type="search"
        id="note-search"
        class="search-input"
        placeholder="Filter notes by title, topic, or filename..."
        aria-label="Filter notes"
      />
      <span class="search-count" id="note-count">{count_label}</span>
    </div>

    <section class="notes-list" id="notes-list">
{notes_section}
    </section>

    <footer class="doc-footer">
      Automatically indexed from repository HTML/PDF notes on every push.
    </footer>
  </main>

  <script>
    (function () {{
      window.addEventListener("load", function () {{
        if (typeof window.renderMathInElement === "function") {{
          window.renderMathInElement(document.body, {{
            delimiters: [
              {{ left: "$$", right: "$$", display: true }},
              {{ left: "$", right: "$", display: false }}
            ],
            throwOnError: false
          }});
        }}
      }});

      var input = document.getElementById("note-search");
      var cards = document.querySelectorAll(".note-card");
      var countEl = document.getElementById("note-count");

      if (input && cards.length > 0) {{
        input.addEventListener("input", function () {{
          var q = input.value.trim().toLowerCase();
          var visible = 0;
          for (var i = 0; i < cards.length; i++) {{
            var hay = cards[i].getAttribute("data-search") || "";
            var match = !q || hay.indexOf(q) !== -1;
            cards[i].classList.toggle("hidden", !match);
            if (match) visible++;
          }}
          if (countEl) {{
            countEl.textContent = visible + (visible === 1 ? " Note" : " Notes");
          }}
        }});
      }}
    }})();
  </script>
</body>
</html>
"""


def copy_publishable_files(root: Path, out_dir: Path) -> None:
    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [
            d for d in dirnames if d not in EXCLUDED_DIRS and not d.startswith(".")
        ]
        current = Path(dirpath)
        rel_dir = current.relative_to(root)
        target_dir = out_dir / rel_dir
        target_dir.mkdir(parents=True, exist_ok=True)

        for fname in filenames:
            if current == root and fname in {"README.md", ".gitignore", "index.html"}:
                continue
            if fname.startswith(".") and fname != ".nojekyll":
                continue
            src = current / fname
            dst = target_dir / fname
            shutil.copy2(src, dst)


def main() -> None:
    parser = argparse.ArgumentParser(description="Build index.html for repository notes.")
    parser.add_argument(
        "--root",
        type=Path,
        default=Path(__file__).resolve().parent.parent,
        help="Repository root directory.",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=None,
        help="Optional staging output directory (e.g., _site) for GitHub Pages artifact.",
    )
    args = parser.parse_args()

    root = args.root.resolve()
    notes = discover_notes(root)
    index_html = render_index_html(notes)

    if args.out_dir is not None:
        out_dir = args.out_dir if args.out_dir.is_absolute() else (root / args.out_dir)
        copy_publishable_files(root, out_dir)
        (out_dir / "index.html").write_text(index_html, encoding="utf-8")
        print(f"Built {out_dir / 'index.html'} with {len(notes)} note(s).")
    else:
        (root / "index.html").write_text(index_html, encoding="utf-8")
        print(f"Updated {root / 'index.html'} with {len(notes)} note(s).")


if __name__ == "__main__":
    main()
