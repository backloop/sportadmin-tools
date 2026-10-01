# sportadmin-tools
Scrape website using Playwright+Python to easily traverse login/password page and iframes.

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

    # sportadmin_scraper.py --verify only: path+filename prefix for
    # PREFIX_verify.jsonl (the one remaining file-based output - a QA
    # artifact for the scrape process itself, not scraped data; see
    # "Verification" below). Falls back to ./sportadmin if unset.
    SCRAPER_OUTPUT=output_scraper/sportadmin

    # sportadmin_scraper.py: SQLite database to write scraped data to.
    # Falls back to output_scraper/sportadmin.db if unset.
    SCRAPER_DB=output_scraper/sportadmin.db

    # sportadmin_analyzer.py: directory to write the network graph HTML
    # to, named after the report (e.g. sportadmin_vår_2025.html). Falls
    # back to the current directory if unset.
    ANALYZER_OUT_DIR=output_analyzer

    # Both tools: path to tabs.json (see "Config-driven batch mode"
    # below). Falls back to ./tabs.json if unset.
    TABS_CONFIG=tabs.json

Each key can also be set for a single run via a matching CLI flag
(`--home-locations`, scraper's `--db-path`, analyzer's `--out-dir`), which
takes precedence over `.settings`.

### Run commands inside pipenv
    pipenv run python3 sportadmin_scraper.py       # scrapes every tab in tabs.json
    pipenv run python3 sportadmin_analyzer.py output_scraper/sportadmin.db

Headful under Xvfb via `./run.sh`. Set `HEADLESS=1` to run headless.

### Config-driven batch mode: tabs.json
A club's season calendar - which (season, year) "tabs" exist, and what
calendar weeks scope each one's training-attendance data - lives in one
JSON file, `tabs.json` (path: `TABS_CONFIG` in `.settings`, default
`./tabs.json`). Unlike `.settings`/`.credentials` it's not git-ignored:
it isn't secret, and its year-to-year history is worth keeping.

    [
      {"season": "vår", "year": 2025, "weeks": "2501-2525"},
      {"season": "höst", "year": 2025, "weeks": "2530-2545"},
      {"season": "vinter", "year": 2025, "weeks": "2546-2611"},
      {"season": "vår", "year": 2026, "weeks": "2612-2625"},
      {"season": "höst", "year": 2026, "weeks": "2630-2645",
       "series_order": ["A2", "A", "C4"]}
    ]

`weeks` is a comma-separated list of `YYWW-YYWW` ranges (2-digit year +
2-digit ISO week at both ends, so a range can cross a year boundary
cleanly, e.g. `2546-2611` for a vinter season running November into
February) - almost always one range, since a tab is already one specific
year. `series_pattern` is optional and defaults to `season` - spell it
out only for a tab that needs a different regex (e.g. a specific
team/age group).

`series_order` is optional too: the order that tab's match series appear
in, for both the console reports and the HTML tables (e.g. `["A2", "A",
"C4"]` to lead with the strongest team rather than the alphabetically
first). Omit it for alphabetical, as before. A series the data has but the
list doesn't is appended after it alphabetically, so one appearing
mid-season still shows up; a name the data doesn't have is just absent.
Note it also sets the *player* sort priority in the reports that rank
players series-by-series - leading with `A2` ranks by A2 participation
first, which is generally the point of setting it.

Running `sportadmin_scraper.py` with **no scrape-scope flag at all**
(neither `--series-pattern` nor `--trainings`) loads `tabs.json` and, in
one invocation: scrapes each tab's matches, then scrapes training +
Närvaro once per *distinct year* across all tabs (not once per tab -
Kallelser has no season concept, so vår 2025 and höst 2025 share one
training scrape). Giving `--series-pattern`/`--trainings` explicitly
still works exactly as a single one-off scrape, bypassing `tabs.json`
entirely - useful for re-scraping just one season without touching every
tab. `sportadmin_analyzer.py` reads the same file for training's
week-range scoping (see "Training attendance trend" below) - one source
of truth for both scripts.

#### Incremental, past-only scraping
Batch mode scrapes **only past events, and only the part it doesn't
already have**, because a big extraction is exactly what makes this site
flaky:

- **Nothing in the future.** The scan always ends at today. Future
  fixtures/sessions are never opened (their RSVPs aren't wanted anyway).
- **A trailing re-verification window.** The scan starts 14 days
  (`RESCRAPE_BUFFER_DAYS`) before the date that scope was last *scanned
  through*, so recently-scraped rows get re-checked every run - late RSVP
  changes and corrections land - while the settled bulk of a season is
  never re-opened.
- **First scrape of a scope** has no watermark to work from, so it scans
  that scope's whole history up to today (still past-capped). This is also
  what makes the upgrade automatic: an existing database has no watermarks
  yet, so the first run after this change bootstraps itself.
- `--force` ignores the watermark and re-scans everything up to today.

The watermark lives in a `scrape_state` table and is a record of what was
actually **scanned**, not an inference from the rows present. That
distinction matters: a future-dated row (as every pre-incremental full
scrape produced) becomes "past" as time passes, and a `MAX(date)`-style
cursor would be dragged forward over dates that were never scanned,
skipping them permanently. It also only ever moves forward, and only after
a scrape that actually covered its whole window - a run cut short by
`--max-matches`, an aborted walk (`row_walk_overrun`,
`walk_aborted_by_exception`) or a crash leaves it where it was, so the
uncovered remainder is picked up next time.

What makes this cheap rather than cosmetic: the per-row date check runs
*before* the row's detail page is opened, and a row skipped that way
doesn't cost a list rebuild either (the list is only rebuilt when a detail
page actually replaced it). When a training walk reaches the end of a
page it advances Kallelser's paginator *in place* rather than re-entering
the list, so a window that legitimately skips everything it scans costs
one page advance per page instead of a full re-entry each time — and,
more importantly, can get past page 2 at all (a re-entry returns to page
1, so on a 3+ page list it would otherwise oscillate). Every run logs the ratio - measured live on
one real tab, the same training walk went from **48 activities opened / 50
list rebuilds** covering its whole history (~12 min) to **6 opened / 8
rebuilds** for a three-week incremental window (~1.7 min). Before this
change, a list rebuild happened once per *scanned* row regardless of
whether anything was opened, and `load_trainings_page()` - the rebuild for
training - is the flakiest call in the scraper.

The tab's `weeks` range is deliberately **not** used as a scrape bound -
it stays an analyzer-side concern, so a match rescheduled into a break, or
off-season training, is still captured exactly as before.

## Tools
### sportadmin_scraper.py
Scrapes every match in the matching series/period and writes to the
`matches` table of a SQLite database (`sportadmin_db.py`'s schema;
`--db-path`, default `SCRAPER_DB` from `.settings` or
`output_scraper/sportadmin.db`) - upserted by `(match_number,
player_name)`, so re-scraping any range is idempotent, never duplicating
rows. One row per club member per match, taken from the four attendance
tabs (`Kommer`, `Kommer ej`, `Ej svarat`, `Ej kallad`).

Key flags:

| flag | meaning |
|---|---|
| `--series-pattern RE` | regex matched against series link names (e.g. `vår`); omit along with `--trainings` for config-driven batch mode (see above) |
| `--year YYYY` | Period dropdown selection (default: current year) |
| `--start-date` / `--end-date` | keep only matches in the range; checked *before* a row's detail page is opened, so an out-of-range row is nearly free. Overrides the computed window in batch mode |
| `--force` | batch mode only: ignore the incremental cursor and re-scan everything up to today (still no future events) |
| `--runs N` | scrape N times; upsert a majority-vote merge of the N attempts (guards against transient per-run site flakiness) |
| `--db-path PATH` | SQLite database to write to (default: `SCRAPER_DB` from `.settings`, or `output_scraper/sportadmin.db`) |
| `--verify` | run per-match consistency checks; write `PREFIX_verify.jsonl` (the one remaining file-based output) |
| `--max-matches N` | stop after N matches/activities actually *opened* (tuning aid); rows skipped before their detail page opens don't count |
| `--debug` | verbose logging |

The attendance grid is Blazor Server (server-rendered DOM over a SignalR
WebSocket) inside a cross-origin iframe and uses row virtualization.
`blazor_idle.js` (installed via `add_init_script`) instruments the socket so
`wait_for_blazor_idle()` can tell when a render batch has settled; each tab is
then scroll-harvested until every row is read.

#### Training sessions (`--trainings`)
`--trainings` switches the whole run to scrape training sessions from the
"Kallelser" tab instead of matches from "Matcher" — upserts
`date,activity_id,activity_name,player_name,state,location,excused,comment`
rows into the `training` table, by `(activity_id, player_name)` - a
re-scrape never overwrites an existing `excused` classification, since a
freshly scraped row's own `excused` is always blank anyway. Only
`Kommer`/`Kommer ej` are collected (not `Ej svarat`/`Ej kallad`); for
`Kommer ej` rows the member's free-text "Kommentar" is captured too.
`excused` is always written blank by the scraper — see
`classify_absences.py` below for how it gets filled in.

`--activity-type`/`--activity-name` (both default `Träning`) select the
"Typ" filter on the Kallelser page and the expected activity name. These are
**not** always 1:1 in practice — a club can file inter-club friendlies or
named sessions (e.g. "Ambitionsträning - Coerver") under the same activity
*type* as plain training. Every activity whose type matches but whose name
doesn't is skipped and logged as a warning, so the exclusion is auditable
rather than silently assumed. `--verify` is not supported together with
`--trainings` (the consistency-check machinery is match-specific).

`--trainings` also scrapes actual attendance from the separate "Närvaro" ->
"Rapportera närvaro" grid (the coach's real, ground-truth presence marks —
distinct from the self-reported "Kommer"/"Kommer ej" above), upserting
`date,activity_id,player_name,state` (`state` is `present` or `absent`)
into the `narvaro` table - keyed on the *full row*, not just
`(activity_id, player_name)`, since the source data has genuine duplicate
`(activity_id, player_name)` pairs with conflicting present/absent states
(concentrated on a handful of names, likely coaches/leaders double-listed
on the roster) that a narrower key would silently collapse. This runs
automatically, once per invocation regardless of `--runs N` (it's a
single read of already coach-confirmed data, not subject to the
live-tab-race flakiness `--runs` exists for elsewhere). Its `activity_id`
is a different id namespace than the training table's - the two are only
ever cross-referenced by date, at analysis time (see "Training attendance
trend" below).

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
`excused`) into a JSON file, one `{id, date, player, comment}` per row.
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

### Verification

`--verify` writes one JSON record per match to `PREFIX_verify.jsonl` with the
tab labels `(N/M)`, parsed member/leader counts, and the result of eight
consistency assertions (`sa_checks.py`) — e.g. Σ parsed members == Σ label N,
every `(matchid, player)` unique across tabs, every state in the known set,
no dirty names. Nothing is ever discarded: all harvested rows are written and
anything suspect is flagged in the jsonl (`grep '"result": "warn"'`).

`verify_scrape.py`/`run_verify.sh`/`run_10x.sh` re-run the CSV-checkable
subset offline, plus cross-run determinism and an optional `--baseline`
diff - **currently broken**: they still call the scraper's old
`--output PREFIX` flag, removed when scraping became database-backed.
Fixing their CSV-era workflow for the database is a separate, not yet
done task; `--verify`'s own `PREFIX_verify.jsonl` above is unaffected and
still works.

Note: when re-scraping a past season, the `Ej kallad` tab reflects *current* club
membership — players who have since left will be absent (and the tab labels
exclude them too), so an old baseline can legitimately differ by those names.

### sportadmin_analyzer.py
Reads scraped data and prints player statistics to the console:
* Total reported availability, pre-reported or actually played.
* How many times each player played in each series.
* Which weekends players played multiple games.

    pipenv run python3 sportadmin_analyzer.py output_scraper/sportadmin.db

`INPUT` is a required positional argument, dispatched by extension:
- a path ending in `.db` reads from that SQLite database. With no
  `--season`/`--year`, batch mode analyzes every `(season, year)` found
  in the `matches` table (each writing its own network graph HTML, plus
  one shared `index.html` — see `generate_index.py` below); giving both
  together analyzes just that one instead (giving only one is an error -
  ambiguous).
- anything else is the legacy CSV path: a single scraped CSV file, or a
  directory of them (every `*.csv` file directly inside it, excluding
  `_training.csv`/`_narvaro.csv` siblings); with `--season`, a file
  missing that season is skipped with a warning rather than aborting the
  batch.

Flags: `--season {vår,höst,vinter}` (CSV input: only analyze that season
out of the file, labeling anything else `alla`; `.db` input: paired with
`--year`, select a single report - see above), `--year YYYY` (`.db`
input only), `--list` (print the seasons present - CSV: in the input
file(s); `.db`: `"season year"` pairs across the whole database - and
exit, instead of analyzing), `-o`/`--obfuscate` (replace player names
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
tab's `weeks` range from `tabs.json` (see "Config-driven batch mode"
above) is used to keep only training sessions in those calendar weeks —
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
