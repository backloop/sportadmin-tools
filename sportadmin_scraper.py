#!/usr/bin/python3
"""Scrape SportAdmin (Sportadmin 3) through its read-only web API into the
SQLite database. (Until December 2026 this script walked the old site's
Blazor/classic-ASP pages; those no longer exist - see git history.)

Scrapes **everything** for the member groups of every period tabs.json
touches - every game (series, cups, friendlies), every non-game activity
(training, Coerver, kiosk duty, meetings, ...) and the full Närvaro grid -
and stores, next to each row, the facts needed to decide later whether it
counts: series id/name, description, teams, activity type and category,
start time, leader/temporary flags. Which rows a report counts is the
analyzer's job (tabs.json rules), so changing a rule never needs a
rescrape.

Default mode is a dry run: build every row, diff it against the database,
print the diff, write nothing. Pass --write to upsert.

Incremental and past-only like before: nothing that hasn't started yet is
read, and per group the scan starts RESCRAPE_BUFFER_DAYS before the date it
was last scanned through (sa3:<group_id> in scrape_state). A group never
scanned through by this tool is scanned over its whole history, which is
what backfills sessions the old scraper missed. Närvaro is one call per
group and is always refreshed in full.
"""

import argparse
import collections
import logging
import os
import re
import sys
import time
from datetime import datetime, timedelta

from playwright.sync_api import sync_playwright

import sa3_api as A
import sa3_schema
import sportadmin_db
from credentials import load_credentials
from settings import load_settings
from tabs import load_tabs

log = logging.getLogger("sportadmin_scraper")

RESCRAPE_BUFFER_DAYS = 14
CALL_PAUSE_S = 0.15        # be gentle with the site between detail calls
CALLINGS_PAGE_SIZE = 100   # the API rejects larger pages


def tab_years(tabs):
    """Every calendar year a tab's weeks touch, plus the tab's own year -
    vinter 2026 (weeks 2646-2711) needs both the 2026 and 2027 periods."""
    years = set()
    for tab in tabs:
        years.add(tab["year"])
        for start, end in tab["weeks"] or ():
            years.update(range(start[0], end[0] + 1))
    return years


def period_year(period_name):
    m = re.search(r"(\d{4})", period_name or "")
    return int(m.group(1)) if m else None


def full_name(u):
    return clean(f"{u.get('firstName', '')} {u.get('lastName', '')}")


def clean(text):
    """Collapse runs of whitespace, as the old DOM scraper's text reads did -
    the API returns the raw text, double spaces and all."""
    return " ".join((text or "").split())


def match_report_state(u, in_group, pre_reporting):
    """CallingEditUser -> the old UI's report state, or None to skip.

    Invited players (status 1/2/10) are Kommer / Kommer ej / Ej svarat.
    Not invited (status 0) is where pre-reporting shows: answered yes /
    no / never asked map to Tillgänglig / Ej tillgänglig /
    Ej förhandsrapporterad. A group member with no pre-report record is
    "Ej förhandsrapporterad" when the game uses pre-reporting and plain
    "Ej kallad" when it doesn't (a friendly). Someone outside the group
    with no record is listed by the page anyway and was never in the old
    data: skipped."""
    status = u.get("status", 0)
    if status in (1, 2, 10):
        return A.CALLING_STATUS[status]
    has_pre = A.wrapped_bool(u.get("hasPreReport"))
    if has_pre is None and not in_group:
        return None
    if not has_pre:
        return "Ej förhandsrapporterad" if pre_reporting else "Ej kallad"
    return "Tillgänglig" if A.wrapped_bool(u.get("preReportAnswer")) else "Ej tillgänglig"


class Collector:
    def __init__(self, client, now):
        self.c = client
        self.now = now
        self.matches, self.training = [], []
        self.narvaro = {}          # legacy activity id -> rows
        self.skipped = collections.Counter()

    def detail(self, legacy_id, activity_id=None):
        time.sleep(CALL_PAUSE_S)
        return self.c.call("GetCallingEditPage", legacyActivityId=legacy_id,
                           activityId=activity_id)

    def collect_group(self, group, start):
        gid, pyear = group["group_id"], period_year(group["period_name"])
        log.info("=== group %s %r (%s), from %s ===", gid, group["name"],
                 group["period_name"], start.date() if start else "the start")

        att = self.c.call("GetAttendancePageData", periodId=group["period_id"], groupId=gid)
        roster = {}
        for key, leader, temp in (("members", 0, 0), ("temporaryMembers", 0, 1),
                                  ("leaders", 1, 0), ("temporaryLeaders", 1, 1)):
            for m in att[key]:
                roster.setdefault(m["userId"], (full_name(m), leader, temp))
        members = {uid for uid, (_, leader, _) in roster.items() if not leader}
        acts = {a["legacyActivityId"]: a for a in att["activities"]}

        def in_window(dt):
            return dt <= self.now and (start is None or dt.date() >= start.date())

        # Närvaro - one call, all confirmed past activities, refreshed in full.
        present = collections.defaultdict(set)
        for mark in att["marks"]:
            if mark.get("isAttending"):
                present[mark["legacyActivityId"]].add(mark["userId"])
        for lid, a in acts.items():
            when = A.to_local(a["from"])
            if when > self.now or not a.get("isConfirmed"):
                continue
            rows = []
            for uid, (name, leader, temp) in roster.items():
                rows.append({"date": when.date().isoformat(), "player_name": name,
                             "state": "present" if uid in present[lid] else "absent",
                             "activity_category": A.CATEGORY.get(a.get("category", 0)),
                             "activity_name": a.get("name") or a.get("activityTypeLabel", ""),
                             "is_leader": leader, "is_temporary": temp})
            self.narvaro[lid] = rows

        # Games: every one in the group, series or not.
        games, skip = [], 0
        while True:
            page = self.c.call("GetGroupGamesPageData", group_id=gid, skip=skip,
                               take=200, sort_param="ActivityFrom")
            games += page["rows"]
            skip += len(page["rows"])
            if not page["rows"] or skip >= page.get("total_count", 0):
                break
        series = {col["collection_id"]: col["name"] for col in page["collections"]}
        for g in games:
            when = datetime.fromisoformat(g["activity_from"]).replace(tzinfo=A.LOCAL_TZ)
            if not in_window(when):
                continue
            d = self.detail(g["activity_id"])
            number = A.unwrap(g.get("match_number")) or f"sa-{g['activity_id']}"
            for u in d["users"]:
                state = match_report_state(u, u.get("userId") in members,
                                           d.get("preReportingEnabled", False))
                if state is None:
                    self.skipped["match user outside group, no pre-report"] += 1
                    continue
                self.matches.append({
                    "date": when.date().isoformat(), "match_number": number,
                    "series_name": series.get(g.get("collection_id"), ""),
                    "player_name": full_name(u), "report_state": state,
                    "location": clean(g.get("location_name")),
                    "activity_id": str(g["activity_id"]), "group_id": gid,
                    "period_year": pyear, "collection_id": g.get("collection_id"),
                    "start_time": when.strftime("%H:%M"),
                    "home_team": g.get("home_team", ""), "away_team": g.get("away_team", ""),
                    "description": d.get("description", ""),
                    "activity_type": g.get("activity_type_name", ""),
                    "is_cancelled": int(bool(g.get("is_cancelled") or d.get("isGameCancelled"))),
                    "opponent_org_id": d.get("opponentOrganizationId"),
                    "place_updated_at": A.unwrap(g.get("place_updated_at")),
                    "comment": clean(u.get("comment") or u.get("preReportComment")),
                    "is_leader": int(bool(u.get("isLeader") and not u.get("isBothLeaderAndMember"))),
                    "is_temporary": int(bool(u.get("isTemporary"))),
                })

        # Everything else with a calling: training, Coerver, kiosk duty, ...
        page_no, callings = 1, []
        while True:
            resp = self.c.call("GetGroupCallings", groupId=gid, onlyUpcoming=False,
                               page=page_no, pageSize=CALLINGS_PAGE_SIZE)
            callings += resp["rows"]
            if len(callings) >= resp.get("totalCount", 0) or not resp["rows"]:
                break
            page_no += 1
        for r in callings:
            category = r.get("activityTypeCategory", 0)
            if category == 2:      # games are handled above, with their series
                continue
            when = A.to_local(r["from"])
            if not in_window(when):
                continue
            a = acts.get(r["legacyActivityId"], {})
            type_label = a.get("activityTypeLabel", "")
            name = r.get("name") or a.get("name") or type_label
            d = self.detail(r["legacyActivityId"], r["activityId"])
            for u in d["users"]:
                self.training.append({
                    "date": when.date().isoformat(), "activity_id": str(r["activityId"]),
                    "activity_name": clean(name), "player_name": full_name(u),
                    "state": A.CALLING_STATUS.get(u.get("status", 0), str(u.get("status"))),
                    "location": clean(r.get("place")),
                    "comment": clean(u.get("comment")),
                    "legacy_activity_id": str(r["legacyActivityId"]), "group_id": gid,
                    "period_year": pyear, "activity_category": A.CATEGORY.get(category),
                    "activity_type": type_label, "start_time": when.strftime("%H:%M"),
                    "description": d.get("description", ""),
                    "is_leader": int(bool(u.get("isLeader") and not u.get("isBothLeaderAndMember"))),
                    "is_temporary": int(bool(u.get("isTemporary"))),
                })


# --- dry-run diff -----------------------------------------------------------

def _norm_old_narvaro_name(name, roster_names):
    name = re.sub(r"^(- |S )", "", name)
    if name.endswith(".."):
        hits = [n for n in roster_names if n.startswith(name[:-2].rstrip())]
        if len(hits) == 1:
            return hits[0]
    return name


def diff_report(conn, col):
    out = []

    def table_diff(table, key, fields, rows):
        have = {}
        cols = ", ".join(key + fields)
        for r in conn.execute(f"SELECT {cols} FROM {table}"):
            have[tuple(r[:len(key)])] = dict(zip(fields, r[len(key):]))
        new, changed, same, changed_rows = collections.Counter(), collections.Counter(), 0, 0
        examples = collections.defaultdict(list)
        for row in rows:
            k = tuple(row[c] for c in key)
            old = have.get(k)
            label = (row.get("activity_category") or row.get("activity_type") or "",
                     row.get("activity_name") or row.get("series_name") or "(no series)")
            if old is None:
                new[label] += 1
                continue
            diffs = [f for f in fields if (old[f] or "") != (row[f] or "")]
            if diffs:
                changed_rows += 1
                for f in diffs:
                    changed[f] += 1
                    if len(examples[f]) < 3:
                        examples[f].append((k[0], old[f], row[f]))
            else:
                same += 1
        out.append(f"\n## {table}: {len(rows)} rows built | identical in DB: {same} | "
                   f"new: {sum(new.values())} | changed: {changed_rows}")
        out.append("  new rows by (category/type, name/series):")
        for label, n in sorted(new.items(), key=lambda x: -x[1]):
            out.append(f"    {n:5d}  {label}")
        out.append(f"  changed fields: {dict(changed) or 'none'}")
        for f, ex in examples.items():
            for e in ex:
                out.append(f"    {f}: {e[0]}: {e[1]!r} -> {e[2]!r}")
        built = {tuple(r[c] for c in key) for r in rows}
        missing = [k for k in have if k not in built]
        out.append(f"  DB rows not re-observed (kept as they are): {len(missing)}")
        return have, built

    _, _ = table_diff("matches", ["match_number", "player_name"],
                      ["date", "series_name", "report_state", "location"], col.matches)
    _, _ = table_diff("training", ["activity_id", "player_name"],
                      ["date", "activity_name", "state", "location", "comment"], col.training)

    # Närvaro: compare who was present per activity, old names normalised.
    old = collections.defaultdict(dict)
    for aid, name, state in conn.execute("SELECT activity_id, player_name, state FROM narvaro"):
        old[aid][name] = state
    equal = differ = fresh = 0
    for lid, rows in col.narvaro.items():
        names = {r["player_name"] for r in rows}
        new_present = {r["player_name"] for r in rows if r["state"] == "present"}
        if str(lid) not in old:
            fresh += 1
            continue
        old_present = {_norm_old_narvaro_name(n, names) for n, s in old[str(lid)].items()
                       if s == "present"}
        if old_present == new_present:
            equal += 1
        else:
            differ += 1
            out.append(f"  narvaro {lid}: +{sorted(new_present - old_present)} "
                       f"-{sorted(old_present - new_present)}")
    kept = len(set(old) - {str(l) for l in col.narvaro})
    out.append(f"\n## narvaro: {len(col.narvaro)} activities built | same present-set "
               f"as DB: {equal} | different: {differ} | new activities: {fresh} | "
               f"DB activities not re-observed (kept): {kept}")
    out.append(f"\nskipped: {dict(col.skipped) or 'nothing'}")
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--write", action="store_true",
                    help="upsert into the database (default: dry run, print a diff)")
    ap.add_argument("--force", action="store_true",
                    help="ignore the scanned-through watermark and re-scan every "
                         "group's whole history (still never anything in the future)")
    ap.add_argument("--db-path", default=None)
    ap.add_argument("--credentials", default=None)
    ap.add_argument("--headful", action="store_true")
    ap.add_argument("--dump", metavar="JSON", default=None,
                    help="also write every built row to this JSON file (for inspection)")
    ap.add_argument("--no-schema-check", action="store_true",
                    help="skip downloading the site's API schema to check the "
                         "hand-written one against it")
    ap.add_argument("--debug", action="store_true")
    args = ap.parse_args()

    logging.basicConfig(level=logging.DEBUG if args.debug else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s",
                        datefmt="%H:%M:%S", stream=sys.stderr)

    tabs = load_tabs()
    if not tabs:
        ap.error("no tabs.json found (or it is empty)")
    years = tab_years(tabs)
    db_path = args.db_path or load_settings().get("SCRAPER_DB", "").strip() \
        or os.path.join("output_scraper", "sportadmin.db")
    conn = sportadmin_db.connect(db_path)
    email, password = load_credentials(args.credentials)
    now = datetime.now(A.LOCAL_TZ)

    with sync_playwright() as pw:
        client = A.Sa3Client(pw, headless=not args.headful)
        try:
            client.login(email, password)
            if not args.no_schema_check:
                try:
                    sa3_schema.verify(client, os.path.join(os.path.dirname(db_path) or ".",
                                                           "sa3_schema"))
                except sa3_schema.SchemaMismatch as e:
                    log.error("%s\nScrape stopped before reading anything. Update "
                              "sa3_handwritten.py from the archived schema.", e)
                    sys.exit(1)
            ctx = client.call("GetGroupGamesContext")
            groups = [g for g in ctx["groups"] if period_year(g["period_name"]) in years]
            log.info("periods %s -> groups %s", sorted(years),
                     [(g["group_id"], g["period_name"]) for g in groups])
            col = Collector(client, now)
            scopes = {}
            for g in groups:
                scope = f"sa3:{g['group_id']}"
                through = None if args.force else sportadmin_db.get_scanned_through(conn, scope)
                start = (datetime.fromisoformat(through) - timedelta(days=RESCRAPE_BUFFER_DAYS)
                         if through else None)
                col.collect_group(g, start)
                scopes[scope] = now.date().isoformat()
        finally:
            log.info("%d API calls", client.calls)
            client.close()

    if args.dump:
        import json
        with open(args.dump, "w", encoding="utf-8") as f:
            json.dump({"matches": col.matches, "training": col.training,
                       "narvaro": {str(k): v for k, v in col.narvaro.items()}},
                      f, ensure_ascii=False)
    if not args.write:
        print(diff_report(conn, col))
        print("\nDry run - nothing written. Re-run with --write to store this.")
        return

    with conn:
        sportadmin_db.upsert_matches_v3(conn, col.matches)
        sportadmin_db.upsert_training_v3(conn, col.training)
        for lid, rows in col.narvaro.items():
            sportadmin_db.replace_narvaro_activity(conn, lid, rows)
        for scope, through in scopes.items():
            sportadmin_db.set_scanned_through(conn, scope, through)
    log.info("wrote %d match rows, %d training rows, %d narvaro activities -> %s",
             len(col.matches), len(col.training), len(col.narvaro), db_path)

    no_reason, judgment = sportadmin_db.pending_classification_counts(conn)
    if no_reason or judgment:
        log.warning("%d unclassified 'Kommer ej' training row(s): %d with no reason "
                    "(classify_absences.py no-reason), %d with a comment "
                    "(classify_absences.py export/apply)", no_reason + judgment,
                    no_reason, judgment)
    else:
        log.info("no unclassified 'Kommer ej' rows left")


if __name__ == "__main__":
    main()
