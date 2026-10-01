#!/usr/bin/python3
"""Build an aggregating index.html for the analyzer's output directory.

Scans a directory for *.html files (as sportadmin_analyzer.py writes them,
one per scraped CSV) and writes an index.html into the same directory with
a horizontal tab bar - one tab per file - that swaps an iframe to show the
selected page. Re-run this any time after adding/removing analyzer output
files to refresh the tab list.
"""

import argparse
import glob
import html
import os
import re

from settings import load_settings

INDEX_FILENAME = "index.html"


SEASON_ORDER = {"vår": 0, "höst": 1, "vinter": 2}


def _tab_label(path):
    """Derive "<season> <year>" from the filename (e.g.
    sportadmin_vår_2025.html -> "vår 2025"); fall back to a cleaned-up
    filename if it doesn't carry a recognizable season/year."""
    name = os.path.splitext(os.path.basename(path))[0]
    m = re.search(r"(vår|höst|vinter).*?(\d{4})", name, re.IGNORECASE)
    if m:
        return f"{m.group(1).lower()} {m.group(2)}"
    name = re.sub(r"^sportadmin_?", "", name)
    return name.replace("_", " ") or os.path.basename(path)


def _sort_key(label):
    """Newest first: decreasing year, then vinter/höst/vår within a year,
    so the current season is the leftmost tab and the one that opens by
    default. Labels that don't carry a recognizable season/year (e.g. a
    hand-edited title) still sort after everything else, alphabetically -
    hence the leading group flag rather than sorting the whole list in
    reverse, which would float them to the front."""
    m = re.search(r"(vår|höst|vinter)\s+(\d{4})", label, re.IGNORECASE)
    if not m:
        return (1, 0, 0, label)
    season = m.group(1).lower()
    year = int(m.group(2))
    return (0, -year, -SEASON_ORDER[season], label)


def build_index(out_dir):
    pattern = os.path.join(out_dir, "*.html")
    files = [
        f for f in glob.glob(pattern)
        if os.path.basename(f) != INDEX_FILENAME
    ]
    if not files:
        raise SystemExit(f"No .html files found in {out_dir!r} - nothing to index")

    tabs = [{"label": _tab_label(path), "filename": os.path.basename(path)} for path in files]
    tabs.sort(key=lambda t: _sort_key(t["label"]))
    for i, t in enumerate(tabs):
        t["active"] = i == 0

    tab_buttons = "\n".join(
        f'      <button class="tab{" active" if t["active"] else ""}" role="tab" '
        f'aria-selected="{"true" if t["active"] else "false"}" '
        f'data-src="{html.escape(t["filename"])}">{html.escape(t["label"])}</button>'
        for t in tabs
    )
    first_src = html.escape(tabs[0]["filename"])

    page = f"""<!doctype html>
<html lang="sv">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Spelmönster - alla säsonger</title>
<style>
  :root {{
    color-scheme: light dark;
    --bg: #f5f5f5;
    --tabbar-bg: #e2e2e2;
    --tab-fg: #444;
    --tab-active-bg: #ffffff;
    --tab-active-fg: #111;
    --border: #ccc;
  }}
  @media (prefers-color-scheme: dark) {{
    :root {{
      --bg: #1c1c1c;
      --tabbar-bg: #2a2a2a;
      --tab-fg: #bbb;
      --tab-active-bg: #111;
      --tab-active-fg: #fff;
      --border: #444;
    }}
  }}
  * {{ box-sizing: border-box; }}
  /* Flex column shell: the tab bar takes what it needs and the iframe
     takes exactly the rest, so nothing hardcodes the bar's height (it
     wraps to several rows on a phone). 100dvh rather than 100% so the
     mobile URL bar showing/hiding doesn't leave the iframe too tall. */
  html {{ height: 100%; }}
  body {{
    margin: 0;
    height: 100dvh;
    display: flex;
    flex-direction: column;
    background: var(--bg);
    font-family: system-ui, sans-serif;
  }}
  #tabbar {{
    display: flex;
    flex-wrap: wrap;
    gap: 2px;
    background: var(--tabbar-bg);
    border-bottom: 1px solid var(--border);
    padding: 6px 6px 0 6px;
    flex: none;
  }}
  .tab {{
    border: 1px solid var(--border);
    border-bottom: none;
    border-radius: 6px 6px 0 0;
    background: var(--tabbar-bg);
    color: var(--tab-fg);
    padding: 8px 16px;
    font-size: 14px;
    cursor: pointer;
    white-space: nowrap;
  }}
  .tab.active {{
    background: var(--tab-active-bg);
    color: var(--tab-active-fg);
    font-weight: 600;
  }}
  .tab:hover {{ color: var(--tab-active-fg); }}
  #frame {{
    display: block;
    width: 100%;
    flex: 1;
    min-height: 0;
    border: none;
    background: var(--tab-active-bg);
  }}

  /* Narrow screens: one swipeable row instead of wrapping to three,
     which would eat a third of a phone screen (and worsens as seasons
     accumulate). */
  @media (max-width: 700px) {{
    #tabbar {{
      flex-wrap: nowrap;
      overflow-x: auto;
      scroll-snap-type: x proximity;
      -webkit-overflow-scrolling: touch;
      scrollbar-width: none;
    }}
    #tabbar::-webkit-scrollbar {{ display: none; }}
    .tab {{ scroll-snap-align: center; flex: none; }}
  }}
  /* Touch pointers get a proper target instead of ~35px. */
  @media (hover: none) {{
    .tab {{ min-height: 44px; padding: 10px 16px; }}
  }}
</style>
</head>
<body>
  <div id="tabbar" role="tablist" aria-label="Säsonger">
{tab_buttons}
  </div>
  <iframe id="frame" src="{first_src}" title="Spelmönster"></iframe>
  <script>
    const tabbar = document.getElementById("tabbar");

    // On a narrow screen the strip scrolls, so the active tab can sit off
    // screen - keep it in view both on load and after a switch.
    const reveal = (btn) => btn.scrollIntoView({{inline: "center", block: "nearest"}});

    tabbar.addEventListener("click", (e) => {{
      const btn = e.target.closest(".tab");
      if (!btn) return;
      document.querySelectorAll(".tab").forEach(t => {{
        t.classList.remove("active");
        t.setAttribute("aria-selected", "false");
      }});
      btn.classList.add("active");
      btn.setAttribute("aria-selected", "true");
      document.getElementById("frame").src = btn.dataset.src;
      reveal(btn);
    }});

    const active = tabbar.querySelector(".tab.active");
    if (active) reveal(active);
  </script>
</body>
</html>
"""

    out_path = os.path.join(out_dir, INDEX_FILENAME)
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(page)
    print(f"wrote {len(files)} tab(s) -> {out_path}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(
        description="Build a tabbed index.html over sportadmin_analyzer.py's output HTML files.")
    ap.add_argument("--dir", default=None,
                    help="Directory to scan (default: ANALYZER_OUT_DIR from "
                         ".settings, or the current directory if unset)")
    args = ap.parse_args()

    out_dir = args.dir
    if out_dir is None:
        out_dir = load_settings().get("ANALYZER_OUT_DIR", "").strip() or "."

    build_index(out_dir)
