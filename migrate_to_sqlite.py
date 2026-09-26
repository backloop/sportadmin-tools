#!/usr/bin/python3
"""One-time import of the CSVs in output_scraper/ into a SQLite database
with three tables (matches, training, narvaro) holding the full scrape
history, instead of one CSV per (season, year) with training/narvaro
hand-copied across season siblings. See the migration plan for the
schema rationale and the checksum-based dedup this script relies on.

Does not touch sportadmin_scraper.py/sportadmin_analyzer.py — this is
the data-layer migration only; reading from the database is a separate,
later change.
"""

import argparse
import collections
import csv
import datetime
import glob
import hashlib
import os
import sqlite3

import sportadmin_analyzer as sa


SCHEMA = """
CREATE TABLE matches (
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
CREATE INDEX idx_matches_season_year ON matches(season, year);
CREATE INDEX idx_matches_player ON matches(player_name);

CREATE TABLE training (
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
CREATE INDEX idx_training_isoweek ON training(iso_year, iso_week);
CREATE INDEX idx_training_player ON training(player_name);

CREATE TABLE narvaro (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    date TEXT NOT NULL,
    activity_id TEXT NOT NULL,
    player_name TEXT NOT NULL,
    state TEXT NOT NULL
);
CREATE INDEX idx_narvaro_date_player ON narvaro(date, player_name);
CREATE INDEX idx_narvaro_activity ON narvaro(activity_id);
"""


def md5_of(path):
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def group_by_checksum(paths):
    """{checksum: [paths, ...]}, insertion order preserved within a group."""
    groups = collections.OrderedDict()
    for path in sorted(paths):
        checksum = md5_of(path)
        groups.setdefault(checksum, []).append(path)
    return groups


def pick_representative(paths):
    """Prefer a filename with no season word in it (the "master" per-year
    file, e.g. sportadmin_2025_training.csv over the season-suffixed
    copies) - else the alphabetically first (paths is already sorted)."""
    for path in paths:
        name = os.path.basename(path)
        if not any(season in name for season in sa.SEASONS):
            return path
    return paths[0]


def detect_row_season(series_name):
    for season in sa.SEASONS:
        if season in series_name:
            return season
    return None


def import_matches(conn, scraper_dir):
    files = sa.resolve_input_files(scraper_dir)
    inserted = 0
    skipped = 0
    for path in files:
        with open(path, newline="") as f:
            reader = csv.reader(f, delimiter=",", quotechar="|", quoting=csv.QUOTE_MINIMAL)
            for row in reader:
                if len(row) < 6:
                    continue
                date_str, match_number, series_name, player_name, report_state, location = row[:6]
                year = datetime.datetime.strptime(date_str, "%Y-%m-%d").year
                season = detect_row_season(series_name)
                cur = conn.execute(
                    "INSERT OR IGNORE INTO matches "
                    "(date, year, season, match_number, series_name, player_name, "
                    " report_state, location) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (date_str, year, season, match_number, series_name, player_name,
                     report_state, location))
                if cur.rowcount:
                    inserted += 1
                else:
                    skipped += 1
        print(f"  matches: {path} -> {sum(1 for _ in open(path))} rows read")
    if skipped:
        print(f"  WARNING: {skipped} match row(s) skipped as duplicate "
              f"(match_number, player_name) keys - unexpected, investigate")
    return inserted


def import_training(conn, scraper_dir):
    paths = glob.glob(os.path.join(scraper_dir, "*_training.csv"))
    groups = group_by_checksum(paths)
    inserted = 0
    skipped = 0
    for checksum, members in groups.items():
        rep = pick_representative(members)
        print(f"  training group ({checksum[:8]}): {sorted(os.path.basename(p) for p in members)} "
              f"-> loading {os.path.basename(rep)}")
        with open(rep, newline="") as f:
            reader = csv.reader(f, delimiter=",", quotechar="|", quoting=csv.QUOTE_MINIMAL)
            for row in reader:
                if len(row) == 7:
                    date_str, activity_id, activity_name, player_name, state, location, comment = row
                    excused = ""
                else:
                    if len(row) < 8:
                        row = row + [""] * (8 - len(row))
                    date_str, activity_id, activity_name, player_name, state, location, excused, comment = row[:8]
                date = datetime.datetime.strptime(date_str, "%Y-%m-%d")
                iso_year, iso_week, iso_weekday = date.isocalendar()
                weekday = iso_weekday - 1
                cur = conn.execute(
                    "INSERT OR IGNORE INTO training "
                    "(date, iso_year, iso_week, weekday, activity_id, activity_name, "
                    " player_name, state, location, excused, comment) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (date_str, iso_year, iso_week, weekday, activity_id, activity_name,
                     player_name, state, location, excused, comment))
                if cur.rowcount:
                    inserted += 1
                else:
                    skipped += 1
    if skipped:
        print(f"  WARNING: {skipped} training row(s) skipped as duplicate "
              f"(activity_id, player_name) keys - unexpected, investigate")
    return inserted


def import_narvaro(conn, scraper_dir):
    paths = glob.glob(os.path.join(scraper_dir, "*_narvaro.csv"))
    groups = group_by_checksum(paths)
    inserted = 0
    conflicting_keys = 0
    for checksum, members in groups.items():
        rep = pick_representative(members)
        print(f"  narvaro group ({checksum[:8]}): {sorted(os.path.basename(p) for p in members)} "
              f"-> loading {os.path.basename(rep)}")
        states_by_key = collections.defaultdict(set)
        with open(rep, newline="") as f:
            reader = csv.reader(f, delimiter=",", quotechar="|", quoting=csv.QUOTE_MINIMAL)
            for row in reader:
                if len(row) < 4:
                    continue
                date_str, activity_id, player_name, state = row[:4]
                states_by_key[(activity_id, player_name)].add(state)
                conn.execute(
                    "INSERT INTO narvaro (date, activity_id, player_name, state) "
                    "VALUES (?, ?, ?, ?)",
                    (date_str, activity_id, player_name, state))
                inserted += 1
        conflicting_keys += sum(1 for states in states_by_key.values() if len(states) > 1)
    if conflicting_keys:
        print(f"  NOTE: {conflicting_keys} (activity_id, player_name) key(s) have "
              f"conflicting present/absent states in the source data - both rows "
              f"kept as-is (no uniqueness enforced on narvaro; see migration plan)")
    return inserted


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scraper-dir", default="output_scraper",
                         help="Directory holding the scraped CSVs (default: output_scraper)")
    parser.add_argument("--db-path", default=None,
                         help="Output SQLite file (default: <scraper-dir>/sportadmin.db)")
    parser.add_argument("--overwrite", action="store_true",
                         help="Delete an existing database at --db-path before importing")
    args = parser.parse_args()

    db_path = args.db_path or os.path.join(args.scraper_dir, "sportadmin.db")

    if os.path.exists(db_path):
        if not args.overwrite:
            raise SystemExit(f"ERROR: {db_path!r} already exists - pass --overwrite to replace it")
        os.remove(db_path)

    conn = sqlite3.connect(db_path)
    conn.executescript(SCHEMA)

    print("Importing matches...")
    n_matches = import_matches(conn, args.scraper_dir)
    print("Importing training...")
    n_training = import_training(conn, args.scraper_dir)
    print("Importing narvaro...")
    n_narvaro = import_narvaro(conn, args.scraper_dir)

    conn.commit()
    conn.close()

    print()
    print(f"Wrote {db_path}")
    print(f"  matches:  {n_matches} rows")
    print(f"  training: {n_training} rows")
    print(f"  narvaro:  {n_narvaro} rows")


if __name__ == "__main__":
    main()
