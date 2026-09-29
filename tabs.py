#!/usr/bin/python3
"""Load tabs.json - the one per-(season, year) tab list shared by
sportadmin_scraper.py (which season/year to scrape, and with what series
pattern) and sportadmin_analyzer.py (what week range scopes that tab's
training-attendance data). Replaces the old SEASON_WEEKS_VÅR/HÖST/VINTER
.settings keys, which needed a "which of this season's several ranges is
for this year" rule since one season name could list several years'
ranges - a tab is already one specific year, so that ambiguity doesn't
exist here.

File path: TABS_CONFIG in .settings, or ./tabs.json (see
settings.default_tabs_path()) if unset. Tracked in git, unlike
.settings/.credentials - a club's season calendar isn't secret, and its
year-to-year history is worth keeping.

Schema (a JSON array of objects):
    [
      {"season": "vår", "year": 2025, "weeks": "2501-2525"},
      ...
    ]
`series_pattern` is optional and defaults to `season` - true for every
tab that exists in practice; only spell it out for a tab that needs a
different regex (e.g. a specific team/age group).

`series_order` is optional too: the order the tab's match series should be
displayed in (e.g. ["A2", "A", "C4"] to lead with the strongest team
rather than the alphabetically first). Omit it for today's behavior,
alphabetical. Series present in the data but missing from the list are
appended after it, alphabetically, so one appearing mid-season still shows
up; names in the list that the data doesn't have are ignored.
"""

import json
import os
import re

from settings import load_settings, default_tabs_path
from sportadmin_db import SEASONS


SEASON_WEEK_RANGE_RE = re.compile(r"^(\d{2})(\d{2})-(\d{2})(\d{2})$")


def parse_season_weeks(spec):
    """None/'' -> None (no range configured). '2612-2625' -> a single
    ((2026,12),(2026,25)) range. '2612-2625,2712-2726' -> that plus a
    second range. Each token is YYWW-YYWW (2-digit year + 2-digit ISO week
    at both ends, so a range can cross a year boundary, e.g. '2546-2611'
    for a winter season running November into February). Raises
    ValueError naming the bad token for a malformed range or one whose
    start is after its end."""
    if not spec:
        return None
    ranges = []
    for token in spec.split(","):
        token = token.strip()
        m = SEASON_WEEK_RANGE_RE.match(token)
        if not m:
            raise ValueError(f"unrecognized season week range {token!r} "
                              f"(expected YYWW-YYWW, e.g. 2612-2625)")
        start_year, start_week, end_year, end_week = (int(g) for g in m.groups())
        start = (2000 + start_year, start_week)
        end = (2000 + end_year, end_week)
        if start > end:
            raise ValueError(f"season week range {token!r} starts after it ends")
        ranges.append((start, end))
    return ranges


def load_tabs(path=None):
    """Return a list of dicts, each guaranteed to have season/year/weeks/
    series_pattern keys (weeks already parsed via parse_season_weeks()).
    Missing file -> empty list (not an error, mirrors load_settings()).
    Raises ValueError (naming the tab) for a malformed entry - missing
    season/year/weeks, an unrecognized season, or a `weeks` string
    parse_season_weeks() itself rejects."""
    if path is None:
        path = load_settings().get("TABS_CONFIG", "").strip() or default_tabs_path()
    if not os.path.exists(path):
        return []

    with open(path, encoding="utf-8") as f:
        tabs = json.load(f)

    for tab in tabs:
        for field in ("season", "year", "weeks"):
            if field not in tab:
                raise ValueError(f"tab {tab!r} in {path!r} is missing {field!r}")
        if tab["season"] not in SEASONS:
            raise ValueError(f"tab {tab!r} in {path!r} has unrecognized season "
                              f"{tab['season']!r} (expected one of: {', '.join(SEASONS)})")
        tab.setdefault("series_pattern", tab["season"])
        order = tab.setdefault("series_order", None)
        if order is not None and not (isinstance(order, list)
                                     and all(isinstance(s, str) for s in order)):
            raise ValueError(f"tab {tab!r} in {path!r}: 'series_order' must be a "
                              f"list of series names, e.g. [\"A2\", \"A\", \"C4\"]")
        try:
            tab["weeks"] = parse_season_weeks(tab["weeks"])
        except ValueError as e:
            raise ValueError(f"tab {tab!r} in {path!r}: {e}")

    return tabs


def distinct_years(tabs):
    """Sorted distinct years across a list of tabs - training/Närvaro are
    scraped once per calendar year, not once per tab (Kallelser has no
    season concept, so two tabs sharing a year, e.g. vår 2025 + höst
    2025, share one training scrape)."""
    return sorted({tab["year"] for tab in tabs})
