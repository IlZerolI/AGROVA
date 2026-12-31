# Test matrix and release checklist

## Automated checks
- Backend: `cd backend && python -m pytest tests -q` (expected 66+ passed, 1 conditional skip for missing rasterio in this environment).
- Frontend: `cd frontend && npm test` (Vitest offline queue), `npm run build` (tsc + Vite).
- Migration/backup: tests cover schema v5, backup SHA-256/counts/integrity, retention, restore round-trip, maintenance pruning, logout/revocation, password change, MFA replay, lockout, body limits, metrics/ready, STAC retry.
- Browser E2E (manual/scripted): login/dashboard, registration, MFA challenge/enable, reset/verify, settings/password/2FA/account actions.

## Manual release checks
- [ ] `AGROVA_ENV=production`, demo seed off, dev token echo off, SMTP configured, CORS exact origin.
- [ ] HTTPS/HSTS at proxy; `/api/health` and `/api/ready` green; `/api/metrics` scrapeable.
- [ ] Backup + verify + restore drill on a copy; uploads/previews/mail backup decision documented.
- [ ] Log rotation/retention and central logging/alerting configured; backup failure and 5xx alerts tested.
- [ ] Load smoke (`scripts/load_smoke.py`) and a soak test at expected peak; check memory/DB locks.
- [ ] Dependency/vulnerability scan/SBOM; frontend accessibility/security smoke; CSP/headers verified.
- [ ] MFA recovery/account deletion/privacy process reviewed; incident/provider runbooks available.
- [ ] Rollback plan: previous image/migration backup, DNS/traffic, on-call contact.

## Known external dependencies
Live PostgreSQL, SMTP relay, Sentry ingestion and external provider outages are not fully verified in the default environment; use the extras/docs and service-specific tests before claiming end-to-end production readiness.