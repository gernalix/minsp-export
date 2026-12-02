# Security and privacy

This project handles highly sensitive local health data.

- Never commit exports, state databases, normalized databases, browser profiles, cookies, credentials, screenshots containing health data, or authentication material.
- Exports require an existing Chrome session. The exporter never starts a MitID flow. Chrome owns session cookies. The request-verification token is read from the exact portal origin for approved read-only requests and held in memory.
- Captured HTTP request headers are intentionally not stored.
- Generic response capture is restricted to the Min Sundhedsplatform origin. A file served by a separate CDN is accepted only when an explicit download is initiated from an authenticated portal page.
- No synthetic keepalive traffic is generated; server-side session expiry is respected and requires a normal manual MitID login in the still-open export browser.
- URLs written to coverage reports and normalized records redact query parameters whose names look like tokens, auth/session identifiers, codes, tickets, keys or secrets.
- Runtime data stays in one private SQLite database. The database includes medical records and protected crawl state. Keep it on an encrypted volume and restrict access to its directory.
- Raw artifacts are authoritative and immutable inputs. Normalization and packaging read them without deleting or replacing them.
- The crawler is intended for read-only navigation. Account mutations are outside scope.
- Export and browser-profile directories are created with user-only permissions when the filesystem supports POSIX modes.
- Keep the machine and export volume encrypted. Treat backups of the export with the same sensitivity as the source medical record.

If a future site adapter requires a new kind of authenticated request, preserve the read-only boundary and add a focused regression test before enabling it.

The project uses no application credentials. Bitwarden Secrets Manager is the provider for any future persistent application secrets. Existing browser sessions remain in Chrome. Keep the profile and report contents on private storage.
