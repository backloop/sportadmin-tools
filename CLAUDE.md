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
  "vilar" counts as `ok`. A funeral counts as `ok`. So does a transport
  failure outside the family's control ("Inställd buss" - the bus was
  cancelled): the player meant to come.
- `not` — travel, social events, school-only activities (class party,
  class reunion, tired after a school run), or any other discretionary
  reason. Also everything with no comment at all (step 1).
- `""` (blank) — genuinely unclear. Leave it and raise it with the user
  rather than guessing.

**A bare club or sport name does not decide it — ask whether the comment
says the player was *doing* something.** "MFF sommar fotboll" is a camp he
attends, so `ok`; a lone "Mff" on the evening Malmö FF played at home is
most likely a trip to watch a match, which is a social outing and `not`.
The tell is a verb or an activity, not the name itself. Don't let an
earlier `ok` on a comment that merely *contains* the same word carry the
decision — check that the precedent described the same kind of
involvement. (This cost a wrong call on 2026-11-02, caught by the user.)

**Weigh the player's own history.** Someone in another club's academy
reports it regularly; a name that appears once, ever, in two years of that
player's comments is a one-off, not a standing commitment.

Only `excused == "ok"` rows are credited by the analyzer's red curve, so
a wrong call here changes the reported attendance.

## Other things worth knowing

- Scrape with `pipenv run python3 sportadmin_scraper.py --write`. Without
  `--write` it is a dry run that only prints a diff against the database -
  run that first after any change to the scraper, and read it.
- SportAdmin is on Sportadmin 3 (since 2026-12): the scraper calls the
  site's read-only gRPC-Web API (`sa3_api.py`), and stores *every* game and
  activity with the facts to classify it. Which rows a season counts
  (series, Champions Cup, weekday rules) is decided by `tabs.json` rules in
  the analyzer - change a rule there, never by filtering in the scraper.
- The repo carries only a minimal hand-written API schema
  (`sa3_handwritten.py`); never commit the site's full schema. Each scrape
  checks the hand-written one against the site's current schema and
  archives that locally in `output_scraper/sa3_schema/` (`sa3_schema.py`).
  If the check fails, look up the new field numbers in
  `output_scraper/sa3_schema/latest/proto/` and update `sa3_handwritten.py`
  (then dry-run and compare the diff with the last good one). Don't reach
  for `--no-schema-check` to get past a failure - it exists for when the
  bundle can't be fetched, not for a mismatch.
- The repo is public on GitHub, so anything committed is published: no
  player names, credentials, scraped data or SportAdmin's internal API.
- The database (`output_scraper/sportadmin.db`) is the source of truth;
  the CSVs under `output_scraper/old/` are legacy. Scraping is
  incremental and past-only — see README's "sportadmin_scraper.py".
- `tabs.json` defines the season calendar (which season/year tabs exist,
  their week ranges) and each tab's counting rules (`series_pattern`,
  `match_dates`, `derived_series`, `training_weekdays`, `series_order`).
- Run everything through `pipenv run`. Keep the venv on `Pipfile.lock`
  (`pipenv sync`); add or bump one package with `pipenv upgrade <pkg>` -
  `pipenv install <pkg>` re-locks and upgrades everything. Playwright
  needs the browser build matching its locked version: after a Playwright
  change run `pipenv run playwright install chromium-headless-shell`
  (plus `chromium` for `--headful`).
