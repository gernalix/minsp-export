# minsp-export

Local, resumable exporter for **Min Sundhedsplatform / Epic MyChart**.

The exporter archives health information using an existing Min Sundhedsplatform session in a dedicated Chrome profile. It combines read-only page capture and targeted MyChart JSON reads in a single searchable SQLite database. Exports are non-interactive and require a valid session.

## Storage

The data lives in one SQLite database, `~/Documents/MinSP/export/state.sqlite`
by default. It contains original HTML, JSON, PDF and attachments as BLOBs,
source URLs and SHA-256 digests, crawl checkpoints, coverage reports,
normalized clinical tables and the full-text search index. Raw BLOBs remain
the source of truth. SQLite may create temporary journal files during use.

The crawler captures portal pages in the main document and blocks routed POST
requests. The targeted reader uses a fixed allowlist of read-only POSTs to the
exact MinSP origin. Account mutations and automated sign-in are outside scope.
Keep the database on private encrypted storage. The database and the Chrome
profile contain sensitive data and must stay outside the Git repository.

### Earlier exports

Run `minsp-export normalize` to copy registered files from an earlier
`raw/` tree into its existing `state.sqlite`. Migration verifies the byte
length and SHA-256 of every source and rolls back if any source fails
verification. The old files remain available. Normalized tables are rebuilt
from the migrated BLOBs.

Acquisition binds the database to the authenticated self patient. For an older
archive, use a new `--output` directory or add `--adopt-legacy-archive` only
after verifying the existing data is yours. A database bound to a different
patient is rejected.

## Requirements

- Python 3.11+
- Google Chrome stable
- Python package `playwright`
- optional: `pdftotext` (Poppler) for searchable PDF text

On Fedora, install Playwright and its dependencies in the project package
directory using the system Python. The installer creates the user launcher
without accessing MyChart, Chrome profiles or existing exports.

## Usage

Use a dedicated Chrome profile containing a valid Min Sundhedsplatform web session.
Close other Chrome processes using that profile before starting the export.
The exporter checks the active patient and exits with code 10 if that session
is unavailable. A web session can expire or end when Chrome closes.

```bash
minsp-export export
minsp-export export --chrome-session
minsp-export crawl
minsp-export export --pages-only

# Rebuild or query the local archive offline
minsp-export normalize
minsp-export status
minsp-export search "example analyte"
```

With a session already open in ordinary Chrome, `--chrome-session` uses the
locally paired OpenCode Browse client. It opens a background MinSP tab for
only the targeted read-only JSON requests, validates the selected patient,
and closes the tab when done. Chrome keeps its own session. Temporary
transfer files are confined to the local relay's private directory, and the
results are persisted in the same SQLite archive.

The targeted reader captures labs including inpatient results, radiology reports,
home measurements, diagnoses, visit summaries and notes, and referrals.
`--pages-only` skips the extra reads. Partial reads and their limits are recorded
in the SQLite `reports` and `observations` tables. A partial run returns 2
and can be retried.

The targeted reader is based on the request contracts documented by
[c3po-initiative/mychart-danish-proxy](https://github.com/c3po-initiative/mychart-danish-proxy/tree/03aba25de594ad983f7637e5120f837cb3134663).
The proxy also requires an authenticated web session. This implementation keeps
the session in Chrome and uses a single SQLite database.

## Completeness

The targeted lists request up to 100 result groups or readings. Detail reads
are capped and the visits endpoint provides a summary. The coverage report records these limits. A server may return fewer results or reject a request due
to portal version or account differences. Read-only captures are tested with
synthetic responses. See [the real validation contract](docs/REAL_VALIDATION.md)
for authenticated coverage. To verify an existing run without changing the local archive, see
[read-only inspection and report scope](docs/REAL_VALIDATION.md#inspect-an-existing-run-without-writing-to-the-archive).

## Procedura per agenti

1. **Prepara.** Apri `AGENTS.md` e `project-capsule.yaml` nella radice; verifica con `git status --short --branch` e `git rev-parse HEAD` quale sorgente stai leggendo.
2. **Esegui.** Per un export incompleto, delimita categoria e intervallo, poi confronta i record selezionati con gli ID e gli artefatti della copia SQLite. Verifica ripresa e deduplica con dati sintetici. Per un riscontro reale usa la sessione autorizzata in sola lettura, quindi conserva nei risultati condivisi solo conteggi aggregati e classi di errore.
3. **Valida.** Per una modifica esegui `mv-workflow plan --base origin/<ramo-canonico>` e `mv-workflow check --mapped --base origin/<ramo-canonico>` da quel worktree. Sostituisci `<ramo-canonico>` con il ramo indicato dal progetto. Se il piano segnala un percorso senza verifica, esegui il controllo pertinente definito nella capsula e registra il motivo della scelta. Per una regressione generale usa `mv-workflow check --select test_full`.
4. **Registra.** Registra SHA, comando, exit code e prova osservata. Usa `PASS_LOCAL` per i controlli riusciti su Fedora. Riporta a parte il riscontro operativo eventualmente richiesto e il punto esatto da cui riprendere in caso di blocco.

Riferimenti locali: [`docs/REAL_VALIDATION.md`](docs/REAL_VALIDATION.md).
