# minsp-export

## Purpose
This repository builds a resumable local archive from read-only pages available to the authenticated Min Sundhedsplatform user. MegaVault owns project identity and repository location; C2/C3 are frozen references; use the existing Git owner for source work. The live portal, MitID and Chrome are external user-controlled systems.

## Architecture and data
`src/minsp_export/cli.py` exposes the CLI. `browser.py` manages the persistent Chrome profile, `crawler.py` captures same-origin pages and `portal_reads.py` requests approved read-only JSON, `storage.py` checkpoints raw artifacts, and `normalize.py` and `report.py` build searchable projections and coverage in the same SQLite database. Raw captures remain authoritative. See `README.md`, `SECURITY.md` and `docs/REAL_VALIDATION.md`.

## Privacy and safe validation
Captured material is sensitive health data. Never commit exports, SQLite files, browser profiles, credentials, cookies, request headers or authentication material. Unit tests use temporary directories and mocked browser/network objects; run them with `PYTHONPATH=src PYTHONWARNINGS=error python3 -B -m unittest discover -s tests -q`. Do not open the real portal, launch the user's browser profile, run an export/crawl or inspect live health data during source validation. The exporter requires an existing browser session and never starts MitID. Do not submit forms or perform account mutations. Keep export storage local and encrypted.
