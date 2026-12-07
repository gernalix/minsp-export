# Real authenticated validation contract

Generic capture is intentionally deployment-agnostic. The remaining proof of completeness must be performed against the real authenticated Min Sundhedsplatform account on the user's Fedora machine.

The live validator must:

1. register or resolve this repository in the local MegaVault and use its canonical project_id;
2. install or use dependencies without creating any virtual environment;
3. run the focused unit tests first;
4. use a dedicated Chrome profile with a valid session, or use `export --chrome-session` for the targeted JSON reads in an authorized local Chrome session;
5. inventory every authenticated top-level section, route and read-only lazy-load or pagination control;
6. compare that inventory with the pages and targeted JSON captured by the exporter, including the limits and failures in the SQLite coverage report;
7. add only the minimum site-specific adapters or selectors needed for sections the generic crawler misses;
8. never automate MitID, read credentials, submit forms, send messages, book or cancel appointments, request refills, make payments, change preferences, or perform any other account mutation;
9. run a complete export to exhaustion with checkpoint and resume tested by one deliberate interruption;
10. verify raw HTML, JSON, PDF and attachment BLOBs, normalized clinical tables and full-text search in the same SQLite database;
11. report any portal data category that is unavailable to the user as an explicit coverage limitation rather than fabricating completeness.

PASS requires evidence that every section exposed by the authenticated portal was either captured or explicitly documented as inaccessible or non-exportable.

The existing-Chrome mode records its targeted scope separately. Its successful result covers approved JSON requests and does not attest a full traversal of the web portal.

## Inspect an existing run without writing to the archive

- Prefer the existing receipt. `minsp-export status` does not visit the
  portal, but it opens the writable `StateStore` and may create files,
  change permissions, initialize the schema or migrate legacy artifacts.
  Do not use it as a no-change inspection of an active archive.
- If an authorized metadata check is needed, use an explicitly read-only
  SQLite connection on a consistent view. A snapshot must include committed
  WAL changes; do not copy just the main file during a run or use immutable
  mode on a live database. No record payloads, URLs, labels or IDs in handoffs.
- In the final report, page states and observation counts are scoped to
  `run_id`; raw and normalized totals cover the accumulated archive.
  Archive size or integrity does not prove what the selected run fetched.
- For `--chrome-session`, use the actual exit status, recorded scope,
  and `targeted_errors`. `runs.errors` counts crawl-page errors; zero
  there is not evidence that targeted requests or full traversal passed.

Source: [CLI](../src/minsp_export/cli.py), [storage](../src/minsp_export/storage.py),
[report](../src/minsp_export/report.py).
