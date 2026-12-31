# Privacy, retention and account lifecycle

## Data collected
- Account data: username, display name, email (if provided), password hash, MFA status/secret (encrypted), audit events.
- Farm/field/soil/activity/financial/weather/satellite/recommendation/report data entered or derived by the user.
- Operational logs: request path/status/duration/client IP, application errors, provider/backup events. Request bodies and passwords are not logged.
- Backups contain the database and any included files; default backups are database-only.

## Retention and deletion
- Auth/verification/reset tokens are pruned after expiry plus a 7-day grace period by `python -m app.maintenance` (or scheduled).
- Rate-limit buckets older than 120 minutes are pruned.
- Log files rotate at 5 MB with 5 backups; retention beyond that depends on deployment/central logging.
- Satellite previews/cache and uploaded GeoTIFFs are not automatically deleted by the default maintenance job; add a storage-lifecycle policy if required.
- Account deletion (`POST /api/account/delete`, password + username confirmation) removes the user and owned records through the API and audit-log entries. Exports are available first (`POST /api/account/export`).
- Backup files may persist until the configured retention expires; delete backup copies separately when a legal/privacy erasure requires it.

## Legal/operational notes
- This is an application, not legal advice. Add a privacy policy, cookie/token notice, data-processing agreement and retention schedule for your jurisdiction.
- SMTP/email providers and satellite/weather providers may process data/network metadata under their own policies; document subprocessors.
- Do not put secrets in the database exports or audit logs; exports exclude password hashes/TOTP secrets.
- For production, restrict account deletion/export to authenticated users with re-authentication, and log the deletion action where policy requires retention.