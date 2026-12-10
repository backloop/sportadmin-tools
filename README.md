# sportadmin-tools
Scrape a youth team's SportAdmin data (games, trainings, attendance) into SQLite through
Sportadmin 3's read-only web API, and analyze who plays, who's available and who trains.

## How it fits together

```text
   .credentials
        │
        ▼
 ┌──────────────────────────┐     logs in     ┌──────────────────────────────┐
 │ Headless Chromium        │────────────────▶│ identity.sportadmin.se       │
 │ (Playwright)             │                 │ login page                   │
 └─────────────┬────────────┘                 └──────────────────────────────┘
               │ calls run inside the logged-in page
               │ (its cookies and CSRF token)
               ▼
 ┌──────────────────────────┐ framed protobuf ┌──────────────────────────────┐
 │ sa3_api.py               │◀───────────────▶│ office.sportadmin.se/club    │
 │ schema checked each run  │                 │ gRPC-Web API (Sportadmin 3)  │
 │ read-only: Get* calls    │                 └──────────────────────────────┘
 └─────────────┬────────────┘
               ▼
 ┌──────────────────────────┐  which periods  ┌──────────────────────────────┐
 │ sportadmin_scraper.py    │◀────────────────┤ tabs.json                    │
 │ incremental, past-only   │                 │ seasons + counting rules     │
 │ dry-run diff / --write   │                 └─────────────────────────┬────┘
 └─────────────┬────────────┘                                           │
               │ upserts every game,                                    │
               │ activity and Närvaro mark                              │
               ▼                                                        │
 ┌──────────────────────────┐  excused  ┌──────────────────────┐        │
 │ SQLite: sportadmin.db    │◀─────────▶│ classify_absences.py │        │
 │ matches · training       │           │ + LLM judgment       │        │
 │ narvaro · scrape_state   │           └──────────────────────┘        │
 └─────────────┬────────────┘                                           │
               ▼                                                        │
 ┌──────────────────────────┐              which rows count             │
 │ sportadmin_analyzer.py   │◀──────────────────────────────────────────┘
 │ pandas, one report       │
 │ per tabs.json tab        │◀── .settings: home venues, paths
 └─────────────┬────────────┘
               ▼
 ┌──────────────────────────┐
 │ HTML reports             │
 │ + generate_index.py      │
 │ tabbed index.html        │
 └─────────────┬────────────┘
               ▼
 ┌──────────────────────────┐
 │ private claude.ai        │
 │ artifact (by hand)       │
 └──────────────────────────┘
```

The scraper stores facts, never policy: every game and activity goes into
the database with what's needed to classify it, and which rows a season
counts is decided by `tabs.json` rules in the analyzer. The only step that
needs judgment, whether an absence is excused, sits between the two and
writes one column (`training.excused`).

## Setup
### Use pipenv to create a sandbox environment
    pipenv install

### Credentials
The scraper reads the SportAdmin login from an untracked `.credentials` file
in the current directory (git-ignored, keep it `chmod 600`):

    SPORTADMIN_EMAIL=you@example.com
    SPORTADMIN_PASSWORD=your-password

    chmod 600 .credentials

File lookup order: `--credentials <path>` / `./.credentials` / `.credentials`
next to the script. This file is the only source — credentials cannot be
passed as command-line arguments or environment variables.

### Settings
Both tools read optional defaults from an untracked `.settings` file
(git-ignored, `KEY=VALUE` lines, `#` comments), looked up in the same order
as `.credentials` (current directory, then next to the script). Nothing in
it is required — everything below has a fallback if the file or a given key
is missing.

    # sportadmin_analyzer.py: regex fragments matched against a match's
    # location; a match counts as "home" if any of them match, else "away".
    HOME_LOCATIONS="<location1>","<location2>"

    # sportadmin_scraper.py: SQLite database to write scraped data to.
    # Falls back to output_scraper/sportadmin.db if unset.
    SCRAPER_DB=output_scraper/sportadmin.db

    # sportadmin_analyzer.py: directory to write the network graph HTML
    # to, named after the report (e.g. sportadmin_vår_2025.html). Falls
    # back to the current directory if unset.
    ANALYZER_OUT_DIR=output_analyzer

    # Both tools: path to tabs.json (see "tabs.json" below). Falls back to ./tabs.json if unset.
    TABS_CONFIG=tabs.json

Each key can also be set for a single run via a matching CLI flag
(`--home-locations`, scraper's `--db-path`, analyzer's `--out-dir`), which
takes precedence over `.settings`.

### Run commands inside pipenv
    pipenv run python3 sportadmin_scraper.py           # dry run: diff against the DB
    pipenv run python3 sportadmin_scraper.py --write   # scrape and store
    pipenv run python3 sportadmin_analyzer.py output_scraper/sportadmin.db

`./run.sh` is the same as the `--write` line. The browser runs headless
(`--headful` to watch it); no Xvfb needed.

### tabs.json: seasons and what they count
A club's season calendar - which (season, year) "tabs" exist, what calendar
weeks scope each one's training data, and which games and sessions it
counts - lives in one JSON file, `tabs.json` (path: `TABS_CONFIG` in
`.settings`, default `./tabs.json`). Unlike `.settings`/`.credentials` it's
not git-ignored: it isn't secret, and its year-to-year history is worth
keeping.

    [
      {"season": "vår", "year": 2026, "weeks": "2612-2625",
       "training_weekdays": "mån,tis,ons,tor"},
      {"season": "höst", "year": 2026, "weeks": "2630-2645",
       "training_weekdays": "mån,tis,ons,tor", "series_order": ["A2", "A", "C4"]},
      {"season": "vinter", "year": 2026, "weeks": "2646-2711",
       "training_weekdays": "mån,tis,ons,tor",
       "series_pattern": "vinter|Champions Cup", "match_dates": "2026-10-01..2027-03-31",
       "derived_series": [{"name": "Champions Cup", "description_pattern": "Champions Cup"}]}
    ]

| key | meaning |
|---|---|
| `season`, `year` | required; one report per tab |
| `weeks` | required; comma-separated `YYWW-YYWW` ranges (2-digit year + 2-digit ISO week, so a range can cross New Year, e.g. `2546-2611`) scoping the training-attendance report |
| `series_pattern` | regex matched against a game's series name; default: the season word (`vår` matches "P12 Sydvästra C4, vår") |
| `match_dates` | `YYYY-MM-DD..YYYY-MM-DD` the tab's games may fall on; default: the tab's calendar year. A winter tab crossing New Year spells it out |
| `derived_series` | gives a game *without* a series in SportAdmin (a cup, a friendly) a series name when its calling's description matches `description_pattern` (case-insensitive regex) - then `series_pattern`, `series_order` and the per-series tables treat it like a league series |
| `training_weekdays` | only sessions on these weekdays count toward the training report (Fridays are voluntary in this team); default: every weekday. The analyzer's `--weekdays` overrides it |
| `series_order` | display order of the tab's series (and the player sort priority in series-by-series rankings); default alphabetical, unlisted series appended |

The scraper reads `tabs.json` only to know which SportAdmin periods to
cover (every year a tab's `year` or `weeks` touches - vinter 2026 needs
2026 and 2027). Everything about *which rows count* is applied by the
analyzer, so changing a rule never needs a rescrape.

## Tools
### sportadmin_scraper.py
SportAdmin moved to **Sportadmin 3** in December 2026. Its member-group
pages (Matcher, Kallelser, Närvaro) are React pages that load everything
through gRPC-Web calls, and the scraper now makes those same calls
directly (`sa3_api.py`) instead of walking the DOM. Playwright is still
used to log in like a person; after that every request is made from
inside the logged-in page, so cookies, origin and CSRF are the site's own.

`sa3_api.py` is **read-only by construction**: it refuses any method not
named `Get*`. It encodes and decodes with a small hand-written schema of
just the fields the scraper reads (`sa3_handwritten.py`) - that is all of
the API this repo carries. **Each scrape first checks it** against the
site's current full schema (`sa3_schema.py`, below): a field the scraper
reads that was renumbered, retyped or removed stops the scrape before
anything is read. `--no-schema-check` skips that. The endpoints:

| call | gives |
|---|---|
| `GetGroupGamesContext` | the user's groups per period ("Fotboll 2026" ...) |
| `GetGroupGamesPageData` | every game of a group: date, venue, teams, series, match number, cancelled |
| `GetGroupCallings` | every activity with a calling (training, Coerver, kiosk duty, ...) |
| `GetCallingEditPage` | one activity's per-person answers: status, comment, pre-report, leader/temporary flags, the description |
| `GetAttendancePageData` | the whole Närvaro grid of a period in one call |

**It scrapes everything** for the groups of every period `tabs.json`
touches, and stores next to each row the facts needed to decide later
whether it counts:

- `matches`: every game - series, cups, friendlies - one row per person
  per game, with `series_name` (blank when SportAdmin has none),
  `description`, `home_team`/`away_team`, `is_cancelled`, `start_time`,
  `is_leader`/`is_temporary`, the RSVP `comment`. `report_state` is the old
  UI's wording: invited players are `Kommer`/`Kommer ej`/`Ej svarat`; not
  invited, the pre-report shows: `Tillgänglig`/`Ej tillgänglig`/`Ej
  förhandsrapporterad`, or `Ej kallad` for a game without pre-reporting.
  Games with no match number (friendlies, cups) are keyed `sa-<activity id>`.
- `training`: every non-game activity, with `activity_category`
  (training/other/meeting/multiday), `activity_type` (the type label, e.g.
  "Träning", "Övrigt"), `activity_name`, `description`, `start_time`, all
  answer states including `Ej svarat`/`Ej kallad`, and every comment.
  `excused` is never written by a scrape (see `classify_absences.py`).
- `narvaro`: the coach's presence marks for every confirmed activity -
  `present`/`absent` per person - with `activity_category` and
  `is_leader`/`is_temporary`. Each activity's rows are replaced by its
  fresh observation (the old grid's `- `/`S ` name prefixes and `..`
  truncation are gone).

Rows from the old DOM scraper have NULL in those fact columns; the
analyzer reads NULL as "already filtered the old way".

**Default is a dry run**: it builds every row, diffs it against the
database (new rows by kind, changed fields with examples, rows not
re-observed, Närvaro present-sets), and writes nothing. `--write` upserts.
Upserts never delete: a player who has left the group drops out of the
API's lists, and their old rows stay.

Incremental and past-only: nothing that hasn't started is read, and per
group the scan starts 14 days (`RESCRAPE_BUFFER_DAYS`) before the date it
was last scanned through (`sa3:<group_id>` in `scrape_state`), so late RSVP
changes land. A group never scanned by this tool is scanned over its whole
history - the first run backfilled 31 training sessions the old scraper
had missed. `--force` re-scans everything (still past-only). Närvaro is one
call per period and always refreshed in full.

| flag | meaning |
|---|---|
| `--write` | store the result (default: dry-run diff) |
| `--force` | ignore the scanned-through watermark |
| `--dump JSON` | also write every built row to a JSON file, for inspection |
| `--db-path PATH` | database (default: `SCRAPER_DB` from `.settings`, or `output_scraper/sportadmin.db`) |
| `--headful`, `--debug` | watch the browser / verbose logging |

A full scan of three periods is about 500 calls and four minutes.

#### classify_absences.py
An intermediate step between scraping and analysis, in two commands and
with no API key or extra dependency required — classification is done by
whichever LLM is driving the script (e.g. Claude Code itself, reading the
export and judging each comment directly), not by a separate API call.
Works against either a training CSV (legacy) or a database's `training`
table (dispatched by file extension - a `.db` path uses SQL):

    pipenv run python3 classify_absences.py export sportadmin.db comments.json
    # the LLM reads comments.json and writes classifications.json:
    #     {"<id>": "ok"|"not"|"", ...}
    pipenv run python3 classify_absences.py apply sportadmin.db classifications.json

`export` collects every un-reviewed `Kommer ej` row with a comment (blank
`excused`) that the reports count - a plain "Träning" for a group member,
not kiosk duty or a Coerver session - into a JSON file, one `{id, date, player, comment}` per row.
Each `id` should then be classified `ok` (illness, injury, or a
conflicting organized activity — an excused absence), `not` (travel, a
social event, or another discretionary reason), or `""` if genuinely
unclear — leaving it for a human to decide. `apply` writes those
classifications back. Already-classified rows are never re-exported, so
it's safe to run export+apply again after scraping new sessions — only
what's new comes up.

A `Kommer ej` row with **no comment at all** - no reason given - needs no
judgment call, so it's handled separately, deterministically:

    pipenv run python3 classify_absences.py no-reason sportadmin.db

marks every such row `not` (a `Kommer ej` with nothing said in its
defense is treated as not excused). Only touches rows still blank, so
it's likewise safe to re-run.

**Scraping never classifies anything** — it writes every `Kommer ej` row's
`excused` blank. A scrape that harvested training rows therefore ends by
reporting what's still unclassified, split into the deterministic half
(no comment) and the half needing a judgment call, with the command for
each. It deliberately doesn't write classifications itself. `CLAUDE.md`
records the follow-up as a required step so a scrape isn't treated as
finished while rows are pending.

`excused == "ok"` rows are what the analyzer's "Registrerad närvaro +
anmäld Kommer ej" attendance curve credits as attendance on top of actual
Närvaro presence — see below.


### sa3_schema.py
SportAdmin's club pages are built with connect-es / protobuf-es, which
embed every `.proto` file in the JS bundle as a base64
`FileDescriptorProto`. At the start of every scrape, after login, the
scraper fetches the club app's scripts (plain asset GETs - no page is
rendered), decodes those descriptors and:

- **checks** every field in `sa3_handwritten.py` against them - number,
  name and wire type. A mismatch stops the scrape. If the bundle carries
  no schema any more (SportAdmin can change its build any day), it warns
  and scrapes unverified: the hand-written codec doesn't need it.
- **archives** the full schema **locally** - never in git - when it differs
  from the last download, and logs what changed:

      output_scraper/sa3_schema/
        downloads.log                    every download: time, hash, bundle
        latest -> 2026-12-10T10-40-23_05090c031bfe
        2026-12-10T10-40-23_05090c031bfe/
          SOURCE.txt                     download time, sha256, bundle URLs
          sa3.binpb                      FileDescriptorSet
          proto/*.proto                  readable .proto text

  `diff -r` two versions' `proto/` to see exactly what SportAdmin changed.
  When a check fails, that is where to look up the new field numbers.

It runs on its own too (`pipenv run python3 sa3_schema.py`, or `--js-dir`
for saved bundles); exit code 0 verified, 1 mismatch, 2 no schema found.

protobuf-es strips each embedded file's imports, so they are rebuilt from
the types each file references; well-known types the bundle lacks come from
the protobuf package. When a bundle carries two versions of one file (it
does: two protovalidate releases), the copy the other files import is kept.

### sportadmin_analyzer.py
Reads scraped data and prints player statistics to the console:
* Total reported availability, pre-reported or actually played.
* How many times each player played in each series.
* Which weekends players played multiple games.

    pipenv run python3 sportadmin_analyzer.py output_scraper/sportadmin.db

`INPUT` is a required positional argument, dispatched by extension:
- a path ending in `.db` reads from that SQLite database. With no
  `--season`/`--year`, batch mode writes one report per `tabs.json` tab
  (each its own network graph HTML, plus one shared `index.html` — see
  `generate_index.py` below); giving both together analyzes just that tab
  (giving only one is an error - ambiguous). A tab's games are those on
  its `match_dates` whose series (or `derived_series` name) matches its
  `series_pattern`, not cancelled, without leaders' rows; its training is
  plain "Träning" for group members on its `training_weekdays`.
- anything else is the legacy CSV path: a single scraped CSV file, or a
  directory of them (every `*.csv` file directly inside it, excluding
  `_training.csv`/`_narvaro.csv` siblings); with `--season`, a file
  missing that season is skipped with a warning rather than aborting the
  batch.

Flags: `--season {vår,höst,vinter}` (CSV input: only analyze that season
out of the file, labeling anything else `alla`; `.db` input: paired with
`--year`, select a single report - see above), `--year YYYY` (`.db`
input only), `--list` (print the seasons present - CSV: in the input
file(s); `.db`: the `tabs.json` tabs - and exit, instead of analyzing), `-o`/`--obfuscate` (replace player names
with `Player_NN` everywhere, as in the samples below), and
`--home-locations PATTERN [PATTERN ...]` (regex fragments matched
against each match's venue; a match is "home" if any pattern matches,
else "away" — the availability and played-per-series tables split their
bars into home/away). With no `--home-locations` given, it falls back to
`HOME_LOCATIONS` (comma-separated) in a `.settings` file next to the
script, e.g.:

    HOME_LOCATIONS="<location1>","<location2>"

`--out-dir DIR` (output directory for the network graph HTML; default:
`ANALYZER_OUT_DIR` from `.settings`, or the current directory if unset;
the directory is created if missing), and `--weekdays LIST` (comma-
separated Swedish abbreviations, e.g. `mån,ons`; restricts which weekdays'
*training* sessions count toward the attendance-trend report below — it
has no effect on the match-based reports).

It also writes an HTML file into that directory, named after the report
(e.g. `sportadmin_vår_2025.html`): an
interactive force-directed graph of which players actually played matches
together, clustered live in the browser — a k-clique-percolation algorithm
re-runs as you drag the "Minst
antal matcher ihop" (minimum matches together) slider, so tightening or
loosening the threshold regroups and recolors players on the fly (a player
can end up in zero, one, or several groups). The same page opens with
three season-overview tables — reported availability, matches played per
series, and double-booked weeks — the same data as the three console
reports above, rendered as bar tables. Open the file directly in a
browser; it needs no server.

#### Training attendance trend
Training/Närvaro data is picked up automatically for every report — no
flag needed — and adds one more console report plus a chart panel in
the HTML page: a glidande (sliding) 4-week average of each player's
training attendance, one point per calendar week. (CSV input: from a
sibling `..._training.csv`/`..._narvaro.csv` file next to `INPUT`, e.g.
`sportadmin_vår_2025.csv` -> `sportadmin_vår_2025_training.csv`.)

Unlike matches, training/Närvaro has no season marker of its own — it's
scraped as one continuous stream per calendar year (or, database-backed,
one shared table spanning every year ever scraped). Which season a
report belongs to is detected the same way `--list` does (from the
season word appearing in its own match rows, or from the `(season, year)`
being built directly in `.db` batch mode), and that `(season, year)`
tab's `weeks` range from `tabs.json` (see "tabs.json" above) is used to keep only training sessions in those calendar weeks —
so vår/höst/vinter each get their own scoped slice rather than all three
showing the identical full history. A `(season, year)` with no matching
tab in `tabs.json` (or one with no `weeks`), or a tab whose range doesn't
cover any session actually in the data (e.g. the wrong year), is a fatal
error: the tool refuses to build a training-attendance trend that would
otherwise silently include the wrong weeks. A report with no detectable
season at all (rare — a hand-supplied CSV `--output`) skips this filter
entirely and uses the whole file, as before.

If Närvaro data is *also* present, up to
three curves are shown instead of one:

* **Anmäld Kommer** (blue) — the player's self-reported "Kommer" rate: `(their
  Kommer count in the trailing 8 weeks) / (every training session that
  actually happened in those 8 weeks)`. Always present, and its own
  denominator is unaffected by whether Närvaro data exists — a player
  absent from Kallelser for a whole window shows 0%, not blank (a window
  with zero sessions at all shows blank).
* **Registrerad närvaro** (green) and **Registrerad närvaro + anmäld
  "Kommer ej" med godkänd anledning** (red) — only shown when Närvaro
  data was loaded, and only for training dates that
  appear in *both* sources (a training Kallelser knows about but the coach
  hasn't logged attendance for yet is excluded from these two curves'
  denominator entirely, rather than counting as 0 sessions or an automatic
  absence). Green is the actual-presence rate; red additionally credits
  `Kommer ej` rows marked `excused == "ok"` (see `classify_absences.py`
  above) — a player counted in both (present *and* separately excused for
  the same session) is only counted once, never twice. Green and red share
  one denominator, so red >= green pointwise by construction; that
  denominator is generally *smaller* than blue's, since it's restricted to
  sessions with matched Närvaro data — the two are deliberately not
  directly comparable, being two different rates (self-report vs. actual
  presence) rather than one rate with an adjustment on top.

The console report's sparkline/percentage columns show whichever curves
are available (blue always; green/red only alongside loaded Närvaro
data), sorted by the most complete curve's latest value (red if present,
else blue) descending. The HTML page mirrors this with a legend (red,
then green, then blue, stacked vertically) and up to three lines — blue,
then green, then red layered on top — name left / chart center / latest
value (same "most complete curve" choice) right, with a gap in any line
wherever a week had no data rather than interpolating across it.

### generate_index.py
Builds `index.html` in the analyzer's output directory: a horizontal tab
bar with one tab per `sportadmin_analyzer.py` output file found there
(labeled `"<season> <year>"`, parsed from the filename), switching an
iframe between them. Re-run it after adding/removing analyzer output to
refresh the tab list.

    pipenv run python3 generate_index.py

`--dir DIR` overrides which directory to scan (default: `ANALYZER_OUT_DIR`
from `.settings`, or the current directory if unset).

## Output samples
```
======================================
Fördelning av spelade matcher per
serie. Varje streck är en match.

series             A1       B3      D1
player name                           
Player_01    ||||||||    |||||        
Player_41    ||||||||      |||        
Player_10    ||||||||       ||        
Player_18    ||||||||        |        
Player_20    ||||||||        |        
Player_06     |||||||    |||||        
Player_31     |||||||     ||||        
Player_43        ||||                 
Player_02         |||    |||||       |
Player_40         |||      |||       |
Player_24         |||      |||        
Player_14         |||       ||        
Player_11          ||  |||||||        
Player_04          ||    |||||       |
Player_08          ||    |||||        
Player_25          ||     ||||      ||
Player_15          ||      |||       |
Player_29          ||        |       |
Player_42          ||        |        
Player_26           |   ||||||       |
Player_07           |   ||||||        
Player_36           |       ||       |
Player_12           |        |      ||
Player_45           |        |        
Player_21           |              |||
Player_23               ||||||      ||
Player_09                   ||   |||||
Player_27                   ||   |||||
Player_05                    |   |||||
Player_03                    |    ||||
Player_19                    |    ||||
Player_17                    |     |||
Player_35                    |       |
Player_44                    |        
Player_22                       ||||||
Player_28                         ||||
Player_33                         ||||
Player_38                         ||||
Player_13                          |||
Player_16                          |||
Player_37                          |||
======================================
```

```
========================================================
Lista veckor som spelare dubblerat matcher och i vilka
serier de dubblerat vid varje tillfälle. (matcher i
andra åldersgrupper ej inräknade))

player name  count                          series_names
  Player_01      5 A1,B3 : A1,B3 : A1,B3 : A1,B3 : A1,B3
  Player_06      4         A1,B3 : A1,B3 : A1,B3 : A1,B3
  Player_31      4         A1,B3 : A1,B3 : A1,B3 : A1,B3
  Player_41      3                 A1,B3 : A1,B3 : A1,B3
  Player_10      2                         A1,B3 : A1,B3
  Player_02      1                                 B3,D1
  Player_04      1                                 B3,D1
  Player_11      1                                 A1,B3
  Player_18      1                                 A1,B3
  Player_20      1                                 A1,B3
  Player_19      1                                 B3,D1
  Player_25      1                                 B3,D1
  Player_23      1                                 B3,D1
========================================================
```

```
=====================================================================================================================================================
Fördelning av spelade matcher per serie och vecka.

week_series 33_A1 33_B3 33_D1 34_A1 34_B3 34_D1 35_A1 35_B3 35_D1 36_A1 36_B3 36_D1 37_A1 37_B3 38_A1 38_B3 38_D1 39_A1 39_B3 39_D1 40_A1 40_B3 40_D1
player name                                                                                                                                          
Player_01      A1    B3          A1    B3          A1                A1                A1    B3    A1                A1    B3          A1    B3      
Player_02            B3                B3    D1    A1                      B3                B3    A1                      B3          A1            
Player_03            B3                                        D1                D1                            D1                                  D1
Player_04            B3          A1                      B3    D1          B3                B3          B3                            A1            
Player_05            B3                      D1                                  D1                            D1                D1                D1
Player_06      A1    B3          A1                A1    B3                B3          A1    B3    A1    B3          A1                A1            
Player_07            B3                B3          A1                      B3                            B3                B3                B3      
Player_08            B3                B3          A1                                        B3          B3          A1                      B3      
Player_09            B3                      D1                D1                D1                      B3                      D1                D1
Player_10      A1    B3          A1                A1    B3          A1                A1          A1                A1                A1            
Player_11            B3                B3                B3                B3          A1                B3          A1    B3                B3      
Player_12      A1                                                          B3                                                    D1                D1
Player_13                  D1                D1                                                                                  D1                  
Player_14      A1                      B3                B3                                                          A1                A1            
Player_15                  D1    A1                      B3                B3          A1                B3                                          
Player_16                                                      D1                D1                                              D1                  
Player_17                  D1                D1                D1                                                                            B3      
Player_18      A1                A1                A1                A1                A1          A1                A1                A1    B3      
Player_19                                    D1                                  D1                      B3    D1                D1                  
Player_20      A1                A1    B3          A1                A1                A1          A1                A1                A1            
Player_21                  D1    A1                                                                                              D1                D1
Player_22                  D1                D1                D1                D1                            D1                D1                  
Player_23                  D1          B3                B3                B3                B3          B3    D1          B3                        
Player_24      A1                A1                A1                      B3                B3                                              B3      
Player_25                  D1          B3                B3    D1    A1                A1                B3                B3                        
Player_26                  D1          B3                B3          A1                      B3          B3                B3                B3      
Player_27                  D1                D1          B3                      D1                            D1                D1          B3      
Player_28                  D1                                                    D1                                              D1                D1
Player_29                                                                              A1          A1                      B3                      D1
Player_31      A1                A1    B3          A1                A1                            A1    B3          A1    B3          A1    B3      
Player_33                                    D1                D1                                              D1                D1                  
Player_35                                                                                                                  B3                      D1
Player_36                        A1                      B3                                                                B3                      D1
Player_37                                    D1                                  D1                                                                D1
Player_38                                    D1                D1                D1                                              D1                  
Player_40      A1                      B3                            A1                      B3                D1    A1                      B3      
Player_41      A1                A1                A1    B3          A1                A1    B3    A1                A1                A1    B3      
Player_42                                                            A1                      B3                                        A1            
Player_43                                                            A1                A1                            A1                A1            
Player_44                                                                  B3                                                                        
Player_45                                                                  B3                      A1                                                
=====================================================================================================================================================
```

Only printed when a sibling `_training.csv` was found; the Närvaro/
Närvaro+ursäkt columns only when a sibling `_narvaro.csv` was *also* found
(synthetic data, showing all three — Player_10 and Player_41 are absent
from a couple of the underlying Kommer/Närvaro sessions but were excused,
which is why Närvaro+ursäkt reads higher than either Kommer or Närvaro):

```
====================================================================================
player name     Kommer Kommer %    Närvaro Närvaro % Närvaro+ursäkt Närvaro+ursäkt %
  Player_01 ██████████     100% ██████████      100%     ██████████             100%
  Player_06 ▁▁▃▅▅▅▅▅▆▇      88% ▁▁▃▅▅▅▅▅▆▇       88%     ██████████             100%
  Player_31 ██████████     100% ██████████      100%     ██████████             100%
  Player_10 ▁▅▃▅▅▆▅▅▅▄      38% ██▆▆▇▇▆▅▅▄       38%     ██▆▆▇▇▆▆▆▆              75%
  Player_41 ██▆▅▅▅▅▅▄▄      38% ██▆▅▅▅▅▅▄▄       38%     █████▇▇▇▆▆              75%
====================================================================================
```
