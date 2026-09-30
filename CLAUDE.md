# Working in this repo

## Always finish classification after scraping

Scraping never fills in `training.excused` — it writes every `Kommer ej`
row blank. So **a scrape is not finished until the classification
follow-up is done**, in this order. The scraper prints what's pending at
the end of a run; don't stop while that count is non-zero.

1. **No reason given** (blank comment) — deterministic, needs no judgment.
   Policy: an absence with nothing said in its defense is not excused.

       pipenv run python3 classify_absences.py no-reason output_scraper/sportadmin.db

2. **Has a comment** — needs a judgment call per row, which is why this
   step exists at all (no script can do it).

       pipenv run python3 classify_absences.py export output_scraper/sportadmin.db comments.json
       # read each comment, write {"<id>": "ok"|"not"|""} to classifications.json
       pipenv run python3 classify_absences.py apply output_scraper/sportadmin.db classifications.json

   **Apply the clear ones; only bring genuinely borderline ones back to
   the user.** Then report what was decided so a wrong call can be
   corrected.

### Classification policy

- `ok` — illness, injury, or a conflicting *organized* activity (another
  sport's training/match, a scheduled commitment). Vague "needs rest" /
  "vilar" counts as `ok`. A funeral counts as `ok`.
- `not` — travel, social events, school-only activities (class party,
  class reunion, tired after a school run), or any other discretionary
  reason. Also everything with no comment at all (step 1).
- `""` (blank) — genuinely unclear. Leave it and raise it with the user
  rather than guessing.

Only `excused == "ok"` rows are credited by the analyzer's red curve, so
a wrong call here changes the reported attendance.

## Other things worth knowing

- The database (`output_scraper/sportadmin.db`) is the source of truth;
  the CSVs under `output_scraper/old/` are legacy. Scraping is
  incremental and past-only — see README's "Incremental, past-only
  scraping".
- `tabs.json` defines the season calendar (which season/year tabs exist,
  their week ranges, optional series display order) for both the scraper
  and the analyzer.
- Run everything through `pipenv run`.
