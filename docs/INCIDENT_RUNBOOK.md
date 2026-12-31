# Incident runbook

## 500 / unhandled error
1. Check `/api/health`, `/api/ready`, logs (`data/logs/agrova.log`) and the request ID in the response.
2. Identify the endpoint/path and whether a deployment/migration/provider change preceded it.
3. If a bad deploy: stop, restore the previous image/container or code, verify `/api/health`; if data may be affected, restore from a verified backup (stop the app first).
4. If a provider is the cause, see `PROVIDER_TROUBLESHOOTING.md`; show unavailable states and do not fabricate data.
5. Record timeline, impact, mitigation, and follow-up; add a regression test if reproducible.

## Authentication lockout / MFA
- A user with 5 failed logins is locked for 15 minutes. Do not disable lockout globally; verify the username/password and wait, or use an administrator/DB recovery procedure if policy allows.
- If 2FA is lost, there is no recovery-code flow in this build. Use a controlled admin/database recovery procedure with audit and notify the user; consider adding recovery codes.
- After a suspected token/session compromise: force logout-all/password change, check audit logs, rotate secrets if the signing key may be exposed (this invalidates sessions and can break TOTP secrets), then review.

## Rate limiting / 429
- 429 is per client/login window; check `Retry-After`, proxy IP handling and whether legitimate traffic is being grouped. `AGROVA_RATE_LIMIT_PER_MINUTE`, `AGROVA_LOGIN_RATE_PER_MINUTE` can be adjusted; the DB limiter shares counters across workers.
- If the DB limiter is unavailable, the memory fallback may allow per-process limits; treat as degraded and restore DB connectivity.

## Database / disk
- Check `/api/ready` (DB/disk/backup age) and logs. Free disk, restore from a verified backup if corrupted, or fail over to a standby. Do not run two writers against a SQLite file.
- Verify backup manifest/checksum before restore; keep the pre-restore safety copy.

## Backup failure
- The scheduler retries 3 times with backoff and increments `agrova_backup_failures_total`. Check disk, permissions, database locks and `data/backups`; run `python -m app.backup verify` on the latest file and a manual `run`; test restore on a copy.

## Secret/key exposure
- Treat `data/secret.key`/DB/backups as sensitive. If compromised: rotate the key, revoke all sessions (`logout-all`/token version), reset MFA secrets if TOTP encryption was affected, audit access, and rebuild/rotate credentials. Document the operational impact; key rotation is not seamless for existing TOTP secrets.