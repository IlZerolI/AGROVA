# Changelog

All notable changes to AGROVA are documented here. Format follows Keep a Changelog; versioning aims for SemVer.

## [Unreleased]

### Added
- Pagination (`limit`/`offset`) on farms, fields, cycles, soil, irrigation, recommendation runs, reports, scenes and activities.
- Idempotent sync/push with scoped `IdempotencyKey` records and 409 on key reuse.
- Background jobs for field reports, field analytics/quality and satellite search, with status/result/error and a new `satellite_search` job type that stores up to 10 scene metadata records.
- List/join indexes added by a schema-v6 migration, plus a migration index test.
- MFA recovery codes (10 hashed single-use codes), audit integrity endpoint/request IDs, provider call/retry/failure counters, backup full/encrypted/offsite paths, retention pruning, and a frontend Operations panel with alert evaluation, jobs, notifications and field comparison.
- Background Sync (`agrova-sync`) to flush the offline queue after reconnect, with a frontend test for registration.

### Verified
- Backend: 86 passed, 1 skipped.
- Frontend: 4/4 Vitest, `tsc --noEmit`, production build, `npm audit` 0 vulnerabilities.
- Clean clone and Docker/CI evidence to be recorded in the final commit.

### Known limits / not yet complete
- Live PostgreSQL, SMTP relay, Sentry ingestion, local Docker compose startup, mobile/accessibility audits, STAC stale fallback, scheduled cron ingestion, load/soak baselines, and i18n translations remain unverified or partial; see `docs/GOALS.md` rows.
- Default backups are database-only and unencrypted; full/encrypted/offsite backups are opt-in. Do not treat this as a public-production release without completing the release checklist and external-service tests.

### Added
- Real Sentinel-2 L2A search/processing through Earth Search with SCL masking and field-window indices.
- Open-Meteo current/forecast/historical archive with provenance and stale-cache behavior.
- Field analytics, reports, recommendation runs/compare, sync push/pull, and offline mutation queue.
- Production hardening: schema v5 migrations, backup manifest SHA-256/integrity/count verification, restore safety copies, retention, logout/logout-all, password change with re-auth, MFA re-auth, audit export, account export/delete, request body limits, JSON logs, metrics/ready/provider status, Docker/Compose, CI, and deployment docs.
- Frontend settings/2FA/audit/account export UI, PWA manifest/service worker, offline banner, and Vitest coverage for the mutation queue.
- Dependency security update: MapLibre GL JS raised to 5.24.1+ to clear the critical DOM sanitizer advisory; `npm audit` reports 0 vulnerabilities.
- Fixed 2FA setup being called with GET instead of POST, which made the “Start 2FA setup” button show a not-found/error state; added a regression test.
- Fixed the Docker image build’s `chown` syntax so the image builds and runs as the non-root `agrova` user.
- Added the runtime `libexpat1` dependency required by the rasterio wheel in the slim image.

### Verified
- Backend: 66 passed, 1 skipped (missing optional rasterio branch) in the default environment.
- Frontend: 3/3 Vitest, `tsc --noEmit`, production build.
- Browser E2E: login, dashboard, Sync & data/settings, account export/audit controls.
- CLI: backup create, verify, restore dry-run; `/api/ready`, `/api/metrics`, `/api/provider-status`.

### Known limits / not yet complete
- MFA recovery codes, audit hash chain, full/encrypted backups, migration lock, trace propagation, pagination/idempotency/background jobs, scheduled satellite ingestion, storage lifecycle, severe alerts, feedback/notifications, multi-field comparison dashboard, report versions, i18n, and several data-quality/alert-dedupe features are open in `docs/GOALS.md`.
- Live PostgreSQL, SMTP relay, Sentry ingestion, Docker build/CI execution, mobile/accessibility audits, and load/soak baselines remain unverified in this environment.
- Default backups are database-only and unencrypted. Do not treat this as a public-production release without completing the release checklist and external-service tests.

See [docs/GOALS.md](docs/GOALS.md) for the 100-goal status and [docs/RELEASE_CHECKLIST.md](docs/RELEASE_CHECKLIST.md) for release gates.