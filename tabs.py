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

Since the Sportadmin 3 scraper (sportadmin_scraper.py) stores every game and every
activity, a tab also says which of them it counts - all optional:

`match_dates` ("YYYY-MM-DD..YYYY-MM-DD"): the dates a tab's games may fall
on. Defaults to the tab's calendar year, which is what the old season/year
columns meant; a winter tab spanning New Year spells it out.

`derived_series` ([{"name": ..., "description_pattern": ...}]): gives a game
that has no series in SportAdmin (a cup, a friendly) a series name when its
calling's description matches the regex (case-insensitive), so
series_pattern/series_order and the per-series tables treat it like a
league series. E.g. Champions Cup games, which SportAdmin files as
friendlies.

`training_weekdays` ("mån,tis,ons,tor"): only sessions on these weekdays
count toward the training-attendance report - e.g. to leave out voluntary
Friday sessions. Omit to count every weekday; the analyzer's --weekdays
flag overrides it.
"""

import json
import os
import re

from settings import load_settings, default_tabs_path
from sportadmin_db import SEASONS


SEASON_WEEK_RANGE_RE = re.compile(r"^(\d{2})(\d{2})-(\d{2})(\d{2})$")
MATCH_DATES_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})\.\.(\d{4}-\d{2}-\d{2})$")

WEEKDAY_MAP = {"mån": 0, "tis": 1, "ons": 2, "tor": 3, "fre": 4, "lör": 5, "sön": 6}


def parse_weekdays(spec):
    """None -> None (no filter). 'mån,ons' -> {0, 2}. Comma-separated,
    case-insensitive, whitespace-trimmed 3-letter Swedish abbreviations.
    Raises ValueError naming the bad token if one isn't recognized."""
    if not spec:
        return None
    days = set()
    for token in spec.split(","):
        key = token.strip().lower()
        if key not in WEEKDAY_MAP:
            raise ValueError(f"unrecognized weekday {token.strip()!r} "
                             f"(expected one of: {', '.join(WEEKDAY_MAP)})")
        days.add(WEEKDAY_MAP[key])
    return days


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
            tab["training_weekdays"] = parse_weekdays(tab.get("training_weekdays"))
        except ValueError as e:
            raise ValueError(f"tab {tab!r} in {path!r}: {e}")

        dates = tab.get("match_dates") or f"{tab['year']}-01-01..{tab['year']}-12-31"
        m = MATCH_DATES_RE.match(dates)
        if not m or m.group(1) > m.group(2):
            raise ValueError(f"tab {tab!r} in {path!r}: 'match_dates' must be "
                             f"YYYY-MM-DD..YYYY-MM-DD, start first")
        tab["match_dates"] = (m.group(1), m.group(2))

        derived = tab.get("derived_series") or []
        try:
            tab["derived_series"] = [(d["name"], re.compile(d["description_pattern"], re.I))
                                     for d in derived]
        except (KeyError, TypeError, re.error) as e:
            raise ValueError(f"tab {tab!r} in {path!r}: 'derived_series' entries need "
                             f"'name' and a valid 'description_pattern' regex ({e})")
        tab["series_regex"] = re.compile(tab["series_pattern"])

    return tabs


def distinct_years(tabs):
    """Sorted distinct years across a list of tabs - training/Närvaro are
    scraped once per calendar year, not once per tab (Kallelser has no
    season concept, so two tabs sharing a year, e.g. vår 2025 + höst
    2025, share one training scrape)."""
    return sorted({tab["year"] for tab in tabs})
