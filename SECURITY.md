# Security and privacy

This project handles highly sensitive local health data.

- Never commit exports, state databases, normalized databases, browser profiles, cookies, credentials, screenshots containing health data, or authentication material.
- Exports require an existing Chrome session. The exporter never starts a MitID flow. The optional Chrome mode uses a local Browse relay with a private temporary directory and a MinSP-only background tab. Chrome owns session cookies. The request-verification token is read from the exact portal origin for approved read-only requests and held in memory.
- Captured HTTP request headers are intentionally not stored.
- Generic response capture is restricted to the Min Sundhedsplatform origin. A file served by a separate CDN is accepted only when an explicit download is initiated from an authenticated portal page.
- Server-side session expiry ends the current command with exit code 10. Run acquisition with a valid native Chrome session.
- URLs written to coverage reports and normalized records redact query parameters whose names look like tokens, auth/session identifiers, codes, tickets, keys or secrets.
- Runtime data stays in one private SQLite database. The database includes medical records and protected crawl state. Keep it on an encrypted volume and restrict access to its directory.
- Raw artifacts are authoritative and immutable inputs. Normalization reads them in SQLite and rebuilds the derived tables.
- The crawler is intended for read-only navigation. Account mutations are outside scope.
- Export and browser-profile directories are created with user-only permissions when the filesystem supports POSIX modes.
- Keep the machine and export volume encrypted. Treat backups of the export with the same sensitivity as the source medical record.

If a future site adapter requires a new kind of authenticated request, preserve the read-only boundary and add a focused regression test before enabling it.

The project uses no application credentials. Bitwarden Secrets Manager is the provider for any future persistent application secrets. Existing browser sessions remain in Chrome. Keep the profile and report contents on private storage.
