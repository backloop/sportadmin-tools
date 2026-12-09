#!/usr/bin/python3
"""Shared SQLite schema and read/write helpers for the three scraped-data
tables (matches, training, narvaro), used by sportadmin_scraper.py (writer),
sportadmin_analyzer.py (reader), classify_absences.py (reader/writer of
training.excused), and migrate_to_sqlite.py (one-time/occasional bootstrap
from legacy CSVs).

Natural keys and why each table's is shaped the way it is:
  - matches:  UNIQUE(match_number, player_name) - verified 0 collisions in
    every scraped match file.
  - training: UNIQUE(activity_id, player_name) - verified 0 collisions;
    excused is deliberately never overwritten by an upsert (see
    upsert_training()) since it's the one column a human/LLM classification
    pass writes, not the scraper.
  - narvaro:  UNIQUE(date, activity_id, player_name, state) - the narrower
    (activity_id, player_name) key has real, legitimate duplicates in the
    source data (two rows, different `state`, same key - confirmed
    concentrated on a handful of names, likely coaches/leaders double-listed
    on the roster). Keying on the full row instead keeps those genuine
    distinct observations apart while still collapsing exact repeats.
"""

import sqlite3


SEASONS = ("vår", "höst", "vinter")


SCHEMA = """
CREATE TABLE IF NOT EXISTS matches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    date TEXT NOT NULL,
    year INTEGER NOT NULL,
    season TEXT,
    match_number TEXT NOT NULL,
    series_name TEXT NOT NULL,
    player_name TEXT NOT NULL,
    report_state TEXT NOT NULL,
    location TEXT,
    UNIQUE(match_number, player_name)
);
CREATE INDEX IF NOT EXISTS idx_matches_season_year ON matches(season, year);
CREATE INDEX IF NOT EXISTS idx_matches_player ON matches(player_name);

CREATE TABLE IF NOT EXISTS training (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    date TEXT NOT NULL,
    iso_year INTEGER NOT NULL,
    iso_week INTEGER NOT NULL,
    weekday INTEGER NOT NULL,
    activity_id TEXT NOT NULL,
    activity_name TEXT NOT NULL,
    player_name TEXT NOT NULL,
    state TEXT NOT NULL,
    location TEXT,
    excused TEXT NOT NULL DEFAULT '',
    comment TEXT,
    UNIQUE(activity_id, player_name)
);
CREATE INDEX IF NOT EXISTS idx_training_isoweek ON training(iso_year, iso_week);
CREATE INDEX IF NOT EXISTS idx_training_player ON training(player_name);

CREATE TABLE IF NOT EXISTS narvaro (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    date TEXT NOT NULL,
    activity_id TEXT NOT NULL,
    player_name TEXT NOT NULL,
    state TEXT NOT NULL,
    UNIQUE(date, activity_id, player_name, state)
);
CREATE INDEX IF NOT EXISTS idx_narvaro_date_player ON narvaro(date, player_name);
CREATE INDEX IF NOT EXISTS idx_narvaro_activity ON narvaro(activity_id);

-- How far each scrape scope has actually been SCANNED, which is not the
-- same thing as the latest row it happens to hold. Inferring a cursor from
-- MAX(date) is unsound: a future-dated row (as every pre-incremental full
-- scrape produced) becomes "past" as time passes and drags the inferred
-- cursor forward over dates that were never scanned, silently skipping
-- them forever. Recording the scanned-through date as a fact about
-- scraping instead closes that hole, and makes the first run after an
-- upgrade bootstrap itself (no state row -> full past scan).
CREATE TABLE IF NOT EXISTS scrape_state (
    scope TEXT PRIMARY KEY,
    scanned_through TEXT NOT NULL
);
"""


# Columns added for the Sportadmin 3 API scraper (sportadmin_scraper.py), which
# stores *every* activity with the facts needed to classify it later,
# instead of filtering at scrape time. Rows written by the old DOM scraper
# have NULL in all of them - read NULL as "legacy row, already filtered the
# old way" (a series match / a plain Träning / a group member).
V3_COLUMNS = {
    "matches": [
        ("activity_id", "TEXT"),        # SportAdmin activity id (legacy id space)
        ("group_id", "INTEGER"),
        ("period_year", "INTEGER"),     # year of the group's period, e.g. 2027
        ("collection_id", "INTEGER"),   # series id; NULL/0 = no series
        ("start_time", "TEXT"),         # local HH:MM
        ("home_team", "TEXT"),
        ("away_team", "TEXT"),
        ("description", "TEXT"),        # the calling's free text ("Champions Cup ...")
        ("activity_type", "TEXT"),      # e.g. "Match"
        ("is_cancelled", "INTEGER"),
        ("opponent_org_id", "INTEGER"),
        ("place_updated_at", "TEXT"),   # set when the venue was changed
        ("comment", "TEXT"),            # the player's RSVP comment
        ("is_leader", "INTEGER"),
        ("is_temporary", "INTEGER"),
    ],
    "training": [
        ("legacy_activity_id", "TEXT"), # = narvaro.activity_id of the same session
        ("group_id", "INTEGER"),
        ("period_year", "INTEGER"),
        ("activity_category", "TEXT"),  # training/other/meeting/multiday/...
        ("activity_type", "TEXT"),      # the type label, e.g. "Träning", "Övrigt"
        ("start_time", "TEXT"),
        ("description", "TEXT"),
        ("is_leader", "INTEGER"),
        ("is_temporary", "INTEGER"),
    ],
    "narvaro": [
        ("activity_category", "TEXT"),
        ("activity_name", "TEXT"),
        ("is_leader", "INTEGER"),
        ("is_temporary", "INTEGER"),
    ],
}

# The training rows the reports count and classify_absences.py classifies:
# a plain "Träning" for a group member. Coerver/Lewicki (named otherwise)
# and type-Övrigt sessions are stored but not counted. Weekday rules are
# per tab and live in the analyzer, not here.
COUNTED_TRAINING_SQL = (
    "(activity_category IS NULL OR (activity_category='training' "
    "AND activity_name='Träning' AND COALESCE(is_leader,0)=0 "
    "AND COALESCE(is_temporary,0)=0))")


def _add_missing_columns(conn):
    for table, columns in V3_COLUMNS.items():
        have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        for name, sqltype in columns:
            if name not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {sqltype}")
    conn.commit()


def connect(db_path):
    """Open (creating if needed) the database and ensure the schema exists.
    Safe to call on every scrape run, not just once at migration time -
    every statement is CREATE ... IF NOT EXISTS, and the V3_COLUMNS are
    only added when missing."""
    conn = sqlite3.connect(db_path)
    conn.executescript(SCHEMA)
    _add_missing_columns(conn)
    return conn


def detect_row_season(series_name):
    for season in SEASONS:
        if season in series_name:
            return season
    return None


def pending_classification_counts(conn):
    """(no_reason, needs_judgment): "Kommer ej" training rows still
    unclassified, split by whether classifying them needs a judgment call.
    Scraping never fills `excused` in, so this is what's left for
    classify_absences.py afterwards."""
    no_reason = conn.execute(
        "SELECT COUNT(*) FROM training WHERE state='Kommer ej' AND excused='' "
        f"AND (comment IS NULL OR TRIM(comment)='') AND {COUNTED_TRAINING_SQL}").fetchone()[0]
    needs_judgment = conn.execute(
        "SELECT COUNT(*) FROM training WHERE state='Kommer ej' AND excused='' "
        f"AND TRIM(comment)<>'' AND {COUNTED_TRAINING_SQL}").fetchone()[0]
    return no_reason, needs_judgment


def scrape_scope(kind, year, season=None):
    """Stable key for one scrape scope: 'matches:vår:2026' (per tab) or
    'training:2026' (per calendar year, matching Kallelser's Grupp
    selector, which has no season concept)."""
    return f"{kind}:{season}:{year}" if season else f"{kind}:{year}"


def get_scanned_through(conn, scope):
    """The date this scope has been scanned through ('YYYY-MM-DD'), or None
    if it never has - which means a caller should scan the scope's whole
    history (bootstrap)."""
    row = conn.execute(
        "SELECT scanned_through FROM scrape_state WHERE scope=?",
        (scope,)).fetchone()
    return row[0] if row else None


def set_scanned_through(conn, scope, date_str):
    """Record that `scope` is now fully scanned through date_str. Only ever
    moves forward, so an aborted run that got less far can't walk the
    watermark backwards."""
    conn.execute(
        "INSERT INTO scrape_state (scope, scanned_through) VALUES (?, ?) "
        "ON CONFLICT(scope) DO UPDATE SET "
        "scanned_through=MAX(scrape_state.scanned_through, excluded.scanned_through)",
        (scope, date_str))


def upsert_matches(conn, rows):
    """rows: [date, match_number, series_name, player_name, report_state,
    location] (location optional, defaults to ""). Returns the number of
    rows inserted-or-updated."""
    n = 0
    for row in rows:
        date_str, match_number, series_name, player_name, report_state = row[:5]
        location = row[5] if len(row) > 5 else ""
        year = int(date_str[:4])
        season = detect_row_season(series_name)
        conn.execute(
            """
            INSERT INTO matches
                (date, year, season, match_number, series_name, player_name,
                 report_state, location)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(match_number, player_name) DO UPDATE SET
                date=excluded.date,
                year=excluded.year,
                season=excluded.season,
                series_name=excluded.series_name,
                report_state=excluded.report_state,
                location=excluded.location
            """,
            (date_str, year, season, str(match_number), series_name, player_name,
             report_state, location))
        n += 1
    return n


def _isocalendar(date_str):
    import datetime
    date = datetime.datetime.strptime(date_str, "%Y-%m-%d")
    iso_year, iso_week, iso_weekday = date.isocalendar()
    return iso_year, iso_week, iso_weekday - 1


def upsert_training(conn, rows):
    """rows: 8-field [date, activity_id, activity_name, player_name, state,
    location, excused, comment] (a bare 7-field row with no `excused` is
    also accepted, matching sportadmin_scraper.py's own output shape -
    `excused` then defaults to ""). `excused` IS bound on first insert
    (so migrate_to_sqlite.py's import of an already-classified legacy CSV
    isn't silently discarded), but deliberately excluded from the
    ON CONFLICT UPDATE - a re-scrape must never blank out a classification
    a prior classify_absences.py pass wrote, even though a freshly
    scraped row's own `excused` is always "" anyway."""
    n = 0
    for row in rows:
        if len(row) == 7:
            date_str, activity_id, activity_name, player_name, state, location, comment = row
            excused = ""
        else:
            date_str, activity_id, activity_name, player_name, state, location, excused, comment = row[:8]
        iso_year, iso_week, weekday = _isocalendar(date_str)
        conn.execute(
            """
            INSERT INTO training
                (date, iso_year, iso_week, weekday, activity_id, activity_name,
                 player_name, state, location, excused, comment)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(activity_id, player_name) DO UPDATE SET
                date=excluded.date,
                iso_year=excluded.iso_year,
                iso_week=excluded.iso_week,
                weekday=excluded.weekday,
                activity_name=excluded.activity_name,
                state=excluded.state,
                location=excluded.location,
                comment=excluded.comment
            """,
            (date_str, iso_year, iso_week, weekday, activity_id, activity_name,
             player_name, state, location, excused, comment))
        n += 1
    return n


def upsert_narvaro(conn, rows):
    """rows: [date, activity_id, player_name, state]. Plain INSERT OR
    IGNORE against UNIQUE(date, activity_id, player_name, state) - see the
    module docstring for why this key (not the narrower (activity_id,
    player_name)) is the safe one here. Returns the number of rows actually
    inserted (an exact repeat is a no-op, not counted)."""
    n = 0
    for row in rows:
        date_str, activity_id, player_name, state = row[:4]
        cur = conn.execute(
            "INSERT OR IGNORE INTO narvaro (date, activity_id, player_name, state) "
            "VALUES (?, ?, ?, ?)",
            (date_str, activity_id, player_name, state))
        if cur.rowcount:
            n += 1
    return n


# --- Sportadmin 3 rows (dicts, as built by sportadmin_scraper.py) ------------------

def _upsert(conn, table, key_cols, row, never_update=()):
    cols = list(row)
    updates = ", ".join(f"{c}=excluded.{c}" for c in cols
                        if c not in key_cols and c not in never_update)
    conn.execute(
        f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))}) "
        f"ON CONFLICT({', '.join(key_cols)}) DO UPDATE SET {updates}",
        [row[c] for c in cols])


def upsert_matches_v3(conn, rows):
    """rows: dicts with the matches columns (date, match_number, series_name,
    player_name, report_state, location + V3_COLUMNS). year/season are
    derived here exactly as upsert_matches() does, so legacy readers keep
    working; tab membership is decided by the analyzer from the facts."""
    for row in rows:
        row = dict(row)
        row["year"] = int(row["date"][:4])
        row["season"] = detect_row_season(row["series_name"])
        _upsert(conn, "matches", ("match_number", "player_name"), row)
    return len(rows)


def upsert_training_v3(conn, rows):
    """rows: dicts with the training columns. `excused` is never written by
    an update (only defaulted on insert), so classifications survive any
    re-scrape - same rule as upsert_training()."""
    for row in rows:
        row = dict(row)
        row["iso_year"], row["iso_week"], row["weekday"] = _isocalendar(row["date"])
        _upsert(conn, "training", ("activity_id", "player_name"), row,
                never_update=("excused",))
    return len(rows)


def replace_narvaro_activity(conn, activity_id, rows):
    """Replace every narvaro row of one activity with a fresh, complete
    observation of it. The old scraper's rows carry display artefacts in
    the name ("- " for temporary participants, "S " prefixes, ".."
    truncation) that would otherwise sit next to the clean API names as
    duplicates; the API's roster for an activity is complete, so the new
    observation supersedes the old one."""
    conn.execute("DELETE FROM narvaro WHERE activity_id=?", (str(activity_id),))
    for row in rows:
        conn.execute(
            "INSERT OR IGNORE INTO narvaro (date, activity_id, player_name, state, "
            "activity_category, activity_name, is_leader, is_temporary) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (row["date"], str(activity_id), row["player_name"], row["state"],
             row["activity_category"], row["activity_name"],
             row["is_leader"], row["is_temporary"]))
    return len(rows)
