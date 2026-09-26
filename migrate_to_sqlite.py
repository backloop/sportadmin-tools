#!/usr/bin/python3
"""One-time (or occasional) import of the CSVs in output_scraper/ into the
SQLite database sportadmin_scraper.py now writes directly - useful for
bootstrapping from CSVs scraped before the database-backed pipeline
existed, or for folding in a CSV produced some other way. Schema and the
actual insert/upsert logic live in sportadmin_db.py, shared with the
scraper/analyzer/classify_absences.py.

output_scraper/'s training/Närvaro CSVs are hand-copied across every
season sibling for a given year (byte-identical, verified by checksum);
matches files are genuine per-season scrapes. Training/Närvaro files are
grouped by content checksum first so a re-copied season sibling is only
ever read once, never concatenated in.
"""

import argparse
import collections
import csv
import glob
import hashlib
import os

import sportadmin_analyzer as sa
import sportadmin_db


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
        if not any(season in name for season in sportadmin_db.SEASONS):
            return path
    return paths[0]


def import_matches(conn, scraper_dir):
    files = sa.resolve_input_files(scraper_dir)
    total = 0
    for path in files:
        rows = []
        with open(path, newline="") as f:
            reader = csv.reader(f, delimiter=",", quotechar="|", quoting=csv.QUOTE_MINIMAL)
            for row in reader:
                if len(row) < 6:
                    continue
                rows.append(row[:6])
        sportadmin_db.upsert_matches(conn, rows)
        total += len(rows)
        print(f"  matches: {path} -> {len(rows)} rows read")
    return total


def import_training(conn, scraper_dir):
    paths = glob.glob(os.path.join(scraper_dir, "*_training.csv"))
    groups = group_by_checksum(paths)
    total = 0
    for checksum, members in groups.items():
        rep = pick_representative(members)
        print(f"  training group ({checksum[:8]}): {sorted(os.path.basename(p) for p in members)} "
              f"-> loading {os.path.basename(rep)}")
        rows = []
        with open(rep, newline="") as f:
            reader = csv.reader(f, delimiter=",", quotechar="|", quoting=csv.QUOTE_MINIMAL)
            for row in reader:
                rows.append(row)
        sportadmin_db.upsert_training(conn, rows)
        total += len(rows)
    return total


def import_narvaro(conn, scraper_dir):
    paths = glob.glob(os.path.join(scraper_dir, "*_narvaro.csv"))
    groups = group_by_checksum(paths)
    total_read = 0
    total_inserted = 0
    conflicting_keys = 0
    for checksum, members in groups.items():
        rep = pick_representative(members)
        print(f"  narvaro group ({checksum[:8]}): {sorted(os.path.basename(p) for p in members)} "
              f"-> loading {os.path.basename(rep)}")
        rows = []
        states_by_key = collections.defaultdict(set)
        with open(rep, newline="") as f:
            reader = csv.reader(f, delimiter=",", quotechar="|", quoting=csv.QUOTE_MINIMAL)
            for row in reader:
                if len(row) < 4:
                    continue
                rows.append(row[:4])
                states_by_key[(row[1], row[2])].add(row[3])
        total_read += len(rows)
        total_inserted += sportadmin_db.upsert_narvaro(conn, rows)
        conflicting_keys += sum(1 for states in states_by_key.values() if len(states) > 1)
    collapsed = total_read - total_inserted
    if collapsed:
        print(f"  NOTE: {collapsed} exact-repeat narvaro row(s) collapsed "
              f"(same date/activity_id/player_name/state seen twice)")
    if conflicting_keys:
        print(f"  NOTE: {conflicting_keys} (activity_id, player_name) key(s) have "
              f"conflicting present/absent states in the source data - both kept "
              f"as distinct rows (narvaro's unique key includes `state`; see "
              f"sportadmin_db.py's module docstring)")
    return total_inserted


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

    conn = sportadmin_db.connect(db_path)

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
