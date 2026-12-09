#!/bin/bash
set -euo pipefail

# Scrape SportAdmin into the database (SCRAPER_DB in .settings, default
# output_scraper/sportadmin.db): every period tabs.json touches,
# incrementally and past-only. Credentials come from the untracked
# ./.credentials file (chmod 600); see credentials.py.
#
# Without --write the scraper only prints a diff against the database:
#   pipenv run python3 sportadmin_scraper.py
# Then classify new absences - see CLAUDE.md.

exec pipenv run python3 sportadmin_scraper.py --write "$@"
