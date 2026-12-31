# AGROVA deployment and production-readiness notes

Verified deployment in this workspace: local Windows/Linux, SQLite, Python 3.13,
FastAPI/UVicorn, React/Vite build served by FastAPI. The code is Windows- and
Linux-compatible; paths in examples use POSIX-like forms and work with MSYS/WSL on
Windows. Replace placeholders and keep secrets outside source control.

## 1. Run locally

```bash
cd backend
python3 -m pip install -r requirements.txt
python3 -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

```bash
cd frontend
npm install
npm run build          # builds ../frontend/dist; FastAPI serves that build
# or: npm run dev      # Vite dev server on :5173 with proxy to :8000
```

Open `http://127.0.0.1:8000`. Demo login `demo` / `agrova-demo-2026` (synthetic data).
The SPA fallback serves `/reset-password?token=...` and `/verify-email?token=...`; MFA is
prompted after login when 2FA is enabled.

Useful environment variables: `AGROVA_DATA_DIR`, `AGROVA_DATABASE_URL`, `AGROVA_ENV`,
`AGROVA_TOKEN_MINUTES`, `AGROVA_CORS_ORIGINS`, `AGROVA_WEATHER_TIMEOUT`,
`AGROVA_RATE_LIMIT_PER_MINUTE`, `AGROVA_LOGIN_RATE_PER_MINUTE`, `AGROVA_MAX_UPLOAD_MB`,
`AGROVA_SEED_DEMO`, `AGROVA_BACKUP_ENABLED`, `AGROVA_BACKUP_INTERVAL_HOURS`,
`AGROVA_BACKUP_RETAIN_BACKUPS`, `AGROVA_BACKUP_RETAIN_DAYS`, `AGROVA_BACKUP_DIR`,
`AGROVA_SMTP_HOST/PORT/USER/PASSWORD/FROM`, `AGROVA_APP_URL`,
`AGROVA_REQUIRE_EMAIL_VERIFICATION`, `AGROVA_DEV_SHOW_RESET_TOKENS`,
`AGROVA_MFA_ISSUER`, `AGROVA_LOG_JSON`, `SENTRY_DSN`, `SENTRY_ENVIRONMENT`.
`AGROVA_DATA_DIR` must contain a writable directory; it holds `agrova.db`, `secret.key`,
`satellite/`, `previews/`, `logs/`, `backups/` and (in dev) `mail/`.

## 2. Production checklist (status)

| Item | Status |
|---|---|
| Additive migrations + `schema_version` | Done (v5; SQLite verified, plan/version guard tested) |
| Backup/restore with safety copy + SHA-256/integrity/count verification | Done (CLI `verify`/`restore --dry-run`, scheduler + retention; tests) |
| Structured request logging + request IDs + rotation | Done (rotating 5 MB × 5; optional JSON logs) |
| Rate limiting (API + login) | Done, database-backed/shared with memory fallback; 429/lockout covered |
| 2FA/TOTP + replay protection + re-auth on enable/disable | Done (encrypted secrets, token-version bumps, tests) |
| Email verification / resend | Done (SMTP or dev `.eml`; dev link in responses; browser resend form) |
| Password reset / password change / session revocation | Done (one-time tokens, current-password change, logout/logout-all, token revocation, tests) |
| Account export/delete + audit retrieval/export | Done (password-confirmed, tests) |
| Maintenance/pruning | Done (`python -m app.maintenance`; expired auth/revoked tokens and rate buckets) |
| Metrics/readiness | Done (`/api/metrics`, `/api/ready` with DB/disk/backup age) |
| Security headers | Done (CSP, nosniff, frame/referrer/permissions, HSTS on HTTPS) |
| Production config guard | Done (rejects demo seed/dev echo/localhost CORS/no SMTP in production) |
| Optional Sentry error monitoring | Implemented behind `SENTRY_DSN` (not installed/verified here) |
| Pydantic validation/bounds + body size limit | Done |
| PBKDF2 password hashing + expiring HMAC tokens | Done |
| CORS allow-list, secure config via env | Done (production rejects `*`/localhost with credentials) |
| `/api/health` with schema/provider status | Done |
| Multi-worker shared rate limit | Done via DB table; memory fallback under DB outage |
| Scheduled automatic backups | Done via background scheduler (`run`/`prune`/`verify` for cron) |
| Docker image / compose / CI | CI green: image builds and container smoke passes; compose validates locally (not started) |
| Tested PostgreSQL path | Not implemented (SQLite verified; extra driver/docs added) |

## 3. Reverse proxy / TLS

Put nginx or another TLS terminator in front. Forward `X-Request-ID` if you have one,
and set `AGROVA_CORS_ORIGINS` to the exact public origin(s). Do not expose the
development server directly. Example nginx location:

```nginx
location / {
  proxy_pass http://127.0.0.1:8000;
  proxy_set_header Host $host;
  proxy_set_header X-Real-IP $remote_addr;
  proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
  proxy_set_header X-Forwarded-Proto $scheme;
  client_max_body_size 30m;
}
```

The rate limiter keys on the immediate peer address. Behind a reverse proxy, either
configure the proxy to present a per-client identity or extend the app to trust a
configured `X-Forwarded-For` prefix; the shared table still applies across workers.

## 4. Database, migrations and backups

SQLite is the verified path. Run migrations on startup (`lifespan` calls
`migrations.migrate()`), which is additive/idempotent and records schema v5.
`migrations.plan_migrations()` reports missing tables/columns without applying;
`migrate()` refuses a database newer than the application unless explicitly
allowed.

Backup (stop writes only if you need a guaranteed point-in-time; SQLite's online
backup API is consistent while running):

```bash
cd backend
python3 -m app.backup backup --dir ../data/backups
python3 -m app.backup run       # backup + retention (count/age settings)
python3 -m app.backup prune     # retention only
python3 -m app.backup verify --file ../data/backups/agrova-<stamp>.db
python3 -m app.backup restore --file ... --dry-run
```

The background scheduler starts on application startup when
`AGROVA_BACKUP_ENABLED=1` (default) and runs every
`AGROVA_BACKUP_INTERVAL_HOURS` (default 24). Retention is count
(`AGROVA_BACKUP_RETAIN_BACKUPS`) and age (`AGROVA_BACKUP_RETAIN_DAYS`). For cron/Task
Scheduler, `run` is the one-shot equivalent; `verify` checks manifest SHA-256,
SQLite integrity and counts before `restore`. Restore still needs the app stopped
(or accept the in-process caveat).

```bash
python3 -m app.backup restore --file ../data/backups/agrova-<stamp>.db
# Add --dry-run to verify only; --no-dispose controls engine disposal.
```

Then restart the app. Verify `/api/health`, `/api/ready`, a field load and a
report/export. Keep the manifest and backup off the same disk where possible.
Expired auth/revoked tokens and rate-limit buckets can be pruned with:

```bash
cd backend
python3 -m app.maintenance
```

For PostgreSQL: install `requirements-postgres.txt`, set `AGROVA_DATABASE_URL`,
and use `pg_dump`/`pg_restore` or the platform native backup. The automated
backup/restore module remains SQLite-specific; PostgreSQL migration/restore paths
are not verified in this workspace. The schema is SQLAlchemy/portable, but the
migration runner has SQLite DDL paths.

## 5. Logging / monitoring

Requests are logged with timestamp, level, method, path, status, duration, client IP
and `X-Request-ID`; unhandled exceptions are logged with a traceback and optionally
forwarded to Sentry when `SENTRY_DSN` is set. Logs rotate at 5 MB with 5 backups;
set `AGROVA_LOG_JSON=1` for JSON lines. Rate-limited requests return 429 with
`Retry-After`. Credentials and request bodies are not logged. `/api/metrics`
exposes counters; `/api/ready` checks DB/disk/backup age. For production, ship logs/metrics
to your monitoring system and alert on 5xx/429, backup failures, provider consecutive
failures, disk usage and readiness failures. The health endpoint reports DB/schema/provider
configuration but `/api/ready` is the deeper probe.

## 6. Security notes

- `data/secret.key` holds the token signing key; generated once, outside source control,
  and should be backed up/rotated carefully. Rotating it invalidates tokens.
- Passwords use PBKDF2-HMAC-SHA256 with a per-user salt; tokens are HMAC-signed and
  expire. 2FA/TOTP secrets are Fernet-encrypted, MFA codes are replay-resistant, and
  password reset uses one-time tokens that bump the user's token version, invalidating
  old access tokens. Email verification and reset use SMTP when configured; otherwise
  development writes `.eml` files and may return the link. Set `AGROVA_REQUIRE_EMAIL_VERIFICATION=1`
  for public deployments and disable dev link echo. `SENTRY_DSN` requires the optional
  `sentry-sdk` package; without it the app logs and continues.
- Login locks after five failures for 15 minutes; API/login rate limits are shared in
  `rate_limit_buckets`. A database outage falls back to per-process memory and logs a
  warning, so strict multi-instance limits are not guaranteed during that outage.
- The app adds CSP/nosniff/frame/referrer/permissions headers and HSTS on HTTPS
  requests/proxies. Tokens remain in `localStorage`; XSS is still a full compromise
  vector, so CSP/strict XSS review and dependency scanning are required before public launch.
- Uploads are size-limited and processed with rasterio when available; do not expose
  the upload endpoint to untrusted users without authentication/authorization (the app
  already scopes data to the authenticated owner). A global request-body limit also
  returns 413 before parsing oversized multipart/JSON bodies.
- CORS is allow-listed; production rejects `*` and localhost/127.0.0.1 origins.
- Keep dependencies patched. `rasterio` is optional for index maths but required for
  GeoTIFF ingestion; the API returns a clear 503 when it is missing.
- Default backups are database-only. Satellite uploads/previews/mail are not included;
  encrypt/offsite backups and test restore drills. Maintenance prunes expired auth/revoked
  tokens and rate buckets, but not uploaded imagery/previews.

## 7. Windows/Linux notes

- Use the project root's Python/Node; no POSIX-only tools are required for the app.
- `python3` may be `python` on Windows; use `py -3` or the installed launcher.
- File paths with spaces are fine when quoted in scripts/Task Scheduler.
- SQLite locks: run one API worker for the simplest setup, or use PostgreSQL for
  concurrent writers. The rate limiter is shared in the DB but resets on startup and is
  fixed-window; PostgreSQL-specific paths are still unverified.

## 8. Known limitations (do not overstate)

- Weather archive/forecast values are Open-Meteo model output, not station observations;
  ET0 is FAO-56 computed locally. History is capped at 92 days.
- Satellite indices are scene-window statistics from real L2A imagery with SCL masking;
  they are not per-pixel management zones. Provider archives/processing can change.
- Field perimeter uses a spherical approximation (~0.2% ceiling); area is equal-area.
- Trends need multiple scenes; with fewer than three the result is explicitly
  insufficient/low confidence. No trend is extrapolated into a yield forecast.
- Reports/analytics can take several seconds because they read stored scenes, 90-day
  weather history and recompute recommendations. No background job queue is included.
- No disease diagnosis, chemical dosing, irrigation prescription or guaranteed yield.
- The optional GeoTIFF ingest path is exercised with a generated raster in the suite
  (valid 2-band NDVI + invalid raster); production compatibility with every vendor
  GeoTIFF variant still needs a device/provider pilot.
- TOTP/email/Sentry were exercised in tests/config, but a real SMTP relay and Sentry
  ingestion were not. PostgreSQL-specific migration/restore paths remain untested.
- Docker/compose/CI files are built and smoke-tested by GitHub Actions; the full compose stack was not started locally.
- Default backups remain database-only and unencrypted; full-data/encrypted backup,
  restore dry-run verification of every uploaded file, and automatic preview/cache
  retention are not implemented. MFA recovery codes, per-session listing and
  background sync are not implemented; PWA service workers cache GETs but offline
  reads depend on previously cached responses.
- `AGROVA_BACKUP_*` scheduler failures are logged/meter-counted but not externally
  alerted without your monitoring integration.