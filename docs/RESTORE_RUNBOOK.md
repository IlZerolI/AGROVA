# Backup and restore runbook

## Backup
Default automatic backups are SQLite online backups written to `data/backups` (configurable with `AGROVA_BACKUP_DIR`). A JSON manifest contains the backup filename, SHA-256, size, schema version and table counts. Retention is by count/age (`AGROVA_BACKUP_RETAIN_BACKUPS`, `AGROVA_BACKUP_RETAIN_DAYS`).

Manual:
```bash
cd backend
python -m app.backup backup --dir /secure/backups
python -m app.backup run
python -m app.backup prune
```

Verify a backup:
```bash
python -m app.backup verify --file /secure/backups/agrova-<stamp>.db
```

## Restore (stop the app first)
```bash
# 1. Stop the API/scheduler.
# 2. Verify the candidate.
python -m app.backup verify --file /secure/backups/agrova-<stamp>.db

# 3. Restore. A pre-restore safety copy is written beside the live database.
python -m app.backup restore --file /secure/backups/agrova-<stamp>.db
# Add --dry-run to only verify; add --no-dispose if the process will reconnect itself.
```

The restore command verifies the manifest SHA-256, SQLite `PRAGMA integrity_check`, and table counts before replacing the live database. It then runs migrations. Restart the app so every connection uses the restored database.

## Scope and limits
- Default backups are **database-only**. Uploaded GeoTIFFs under `data/satellite`, generated previews under `data/previews`, and mail under `data/mail` are not included unless your deployment stores them elsewhere or you add a file-level backup/restore step. Back up those directories separately if they matter.
- Backups are not encrypted by default. Use encrypted/offsite storage or an application-level encryption wrapper.
- SQLite backups support point-in-time consistency only through scheduled full backups; there is no WAL/PITR.
- Restore drills should be run on a non-production copy and verified with `/api/health`, counts, and a login.
- If the app is multi-worker/PostgreSQL, use `pg_dump`/`pg_restore` or the database platform's native backup; this module currently supports SQLite URLs.

## Scheduler
The backup scheduler runs on a daemon thread when `AGROVA_BACKUP_ENABLED=1`, with retries/backoff. Failures are logged and increment `agrova_backup_failures_total` in `/api/metrics`; configure external alerting on that counter or on log/monitoring checks.