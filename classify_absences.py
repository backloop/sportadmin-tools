#!/usr/bin/python3
"""Categorize "Kommer ej" comments as excused or not, filling in the
"excused" column (ok/not) sportadmin_scraper.py --trainings leaves blank
at scrape time. Works against either a training CSV or the training table
of a database-backed sportadmin.db (dispatched by file extension - a
".db" path uses SQL, anything else the original CSV path, unchanged).

Two-step, no API key needed - classification is done by whichever LLM is
driving this script (e.g. Claude Code itself, reading the exported
comments and judging them directly), not by a separate API call:

    pipenv run python3 classify_absences.py export training.csv comments.json
    # (or: export sportadmin.db comments.json)
    # ... the LLM reads comments.json and writes classifications.json:
    #     {"<id>": "ok"|"not"|"", ...}  (one entry per id in comments.json;
    #     "" for a genuinely unclear comment - leaves it blank for a human)
    pipenv run python3 classify_absences.py apply training.csv classifications.json

Only "Kommer ej" rows with a non-empty comment and a blank "excused" are
ever touched by export/apply; already-classified rows are left alone, so
export+apply is safe to re-run after scraping new sessions - it'll only
ever surface what's new.

A "Kommer ej" row with NO comment at all - no reason given - needs no
judgment call, so it's handled separately, deterministically, by:

    pipenv run python3 classify_absences.py no-reason training.csv
    # (or: no-reason sportadmin.db)

which marks every such row "not" (a "Kommer ej" with nothing said in its
defense is treated as not excused). Only touches rows with a blank
comment AND a blank "excused", so it's likewise safe to re-run.

Manual alternative (CSV mode only): "excused" is a plain CSV field - just
open the file in a spreadsheet and type "ok"/"not" directly; neither step
here is required for that path. For a .db input, edit the training
table's excused column directly with any SQLite client instead.
"""

import csv
import json
import sys

import sportadmin_db


def load_rows(path):
    with open(path, newline="") as f:
        reader = csv.reader(f, delimiter=",", quotechar="|", quoting=csv.QUOTE_MINIMAL)
        return [row for row in reader]


def write_rows(path, rows):
    with open(path, "w", newline="") as f:
        writer = csv.writer(f, delimiter=",", quotechar="|", quoting=csv.QUOTE_MINIMAL)
        writer.writerows(rows)


def row_id(row):
    """(activity_id, player name) is unique per training CSV."""
    return f"{row[1]}:{row[3]}"


CLASSIFY_HINT = (
    'Now classify each "id" as "ok" (illness/injury/conflicting organized '
    'activity), "not" (travel/social/other discretionary reason), or "" '
    '(genuinely unclear) and write {"id": category, ...} to a JSON file.'
)


def cmd_export(training_path, out_json):
    if training_path.endswith(".db"):
        _cmd_export_db(training_path, out_json)
    else:
        _cmd_export_csv(training_path, out_json)


def _cmd_export_csv(training_csv, out_json):
    rows = load_rows(training_csv)
    unclassified = [row for row in rows
                    if len(row) > 7 and row[4] == "Kommer ej" and row[6] == "" and row[7].strip()]
    if not unclassified:
        print("Nothing to classify (no unreviewed 'Kommer ej' comments).")
        return

    payload = [{"id": row_id(row), "date": row[0], "player": row[3], "comment": row[7]}
               for row in unclassified]
    with open(out_json, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    print(f"Exported {len(payload)} unreviewed comment(s) -> {out_json}")
    print(CLASSIFY_HINT)


def _cmd_export_db(db_path, out_json):
    conn = sportadmin_db.connect(db_path)
    rows = conn.execute(
        "SELECT id, date, player_name, comment FROM training "
        "WHERE state='Kommer ej' AND excused='' AND comment != '' "
        f"AND {sportadmin_db.COUNTED_TRAINING_SQL}").fetchall()
    if not rows:
        print("Nothing to classify (no unreviewed 'Kommer ej' comments).")
        return

    payload = [{"id": str(rid), "date": date, "player": player, "comment": comment}
               for rid, date, player, comment in rows]
    with open(out_json, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    print(f"Exported {len(payload)} unreviewed comment(s) -> {out_json}")
    print(CLASSIFY_HINT)


def cmd_apply(training_path, classifications_json):
    if training_path.endswith(".db"):
        _cmd_apply_db(training_path, classifications_json)
    else:
        _cmd_apply_csv(training_path, classifications_json)


def _cmd_apply_csv(training_csv, classifications_json):
    rows = load_rows(training_csv)
    with open(classifications_json, encoding="utf-8") as f:
        classifications = json.load(f)

    by_id = {row_id(row): row for row in rows if len(row) > 7}
    applied = {"ok": 0, "not": 0, "": 0}
    missing = []
    for rid, category in classifications.items():
        row = by_id.get(rid)
        if row is None:
            missing.append(rid)
            continue
        row[6] = category
        applied[category] = applied.get(category, 0) + 1

    write_rows(training_csv, rows)
    print(f"Applied {sum(applied.values())} classification(s) -> {training_csv}")
    print(f"  ok: {applied.get('ok', 0)}  not: {applied.get('not', 0)}  "
          f"unclear (left blank): {applied.get('', 0)}")
    if missing:
        print(f"  WARNING: {len(missing)} id(s) in {classifications_json} "
              f"not found in {training_csv}: {missing}")


def _cmd_apply_db(db_path, classifications_json):
    conn = sportadmin_db.connect(db_path)
    with open(classifications_json, encoding="utf-8") as f:
        classifications = json.load(f)

    applied = {"ok": 0, "not": 0, "": 0}
    missing = []
    for rid, category in classifications.items():
        cur = conn.execute("UPDATE training SET excused=? WHERE id=?", (category, int(rid)))
        if cur.rowcount == 0:
            missing.append(rid)
        else:
            applied[category] = applied.get(category, 0) + 1
    conn.commit()

    print(f"Applied {sum(applied.values())} classification(s) -> {db_path}")
    print(f"  ok: {applied.get('ok', 0)}  not: {applied.get('not', 0)}  "
          f"unclear (left blank): {applied.get('', 0)}")
    if missing:
        print(f"  WARNING: {len(missing)} id(s) in {classifications_json} "
              f"not found in {db_path}: {missing}")


def cmd_no_reason(training_path):
    if training_path.endswith(".db"):
        _cmd_no_reason_db(training_path)
    else:
        _cmd_no_reason_csv(training_path)


def _cmd_no_reason_csv(training_csv):
    rows = load_rows(training_csv)
    n = 0
    for row in rows:
        if len(row) > 7 and row[4] == "Kommer ej" and row[6] == "" and not row[7].strip():
            row[6] = "not"
            n += 1
    if n:
        write_rows(training_csv, rows)
    print(f"Marked {n} reason-less 'Kommer ej' row(s) 'not' -> {training_csv}")


def _cmd_no_reason_db(db_path):
    conn = sportadmin_db.connect(db_path)
    cur = conn.execute(
        "UPDATE training SET excused='not' WHERE state='Kommer ej' AND excused='' "
        "AND (comment IS NULL OR TRIM(comment)='') "
        f"AND {sportadmin_db.COUNTED_TRAINING_SQL}")
    conn.commit()
    print(f"Marked {cur.rowcount} reason-less 'Kommer ej' row(s) 'not' -> {db_path}")


def main():
    if len(sys.argv) == 3 and sys.argv[1] == "no-reason":
        cmd_no_reason(sys.argv[2])
        return
    if len(sys.argv) != 4 or sys.argv[1] not in ("export", "apply"):
        sys.exit("usage:\n"
                 "  classify_absences.py export    TRAINING_CSV_OR_DB COMMENTS_JSON\n"
                 "  classify_absences.py apply     TRAINING_CSV_OR_DB CLASSIFICATIONS_JSON\n"
                 "  classify_absences.py no-reason TRAINING_CSV_OR_DB")
    cmd, training_path, json_path = sys.argv[1:4]
    (cmd_export if cmd == "export" else cmd_apply)(training_path, json_path)


if __name__ == "__main__":
    main()
