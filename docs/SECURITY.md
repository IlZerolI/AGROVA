# Security notes and threat model

## Assets
- User credentials, password hashes, TOTP secrets, password-reset/verification tokens, sessions, farm/field/financial/soil data, uploaded GeoTIFFs, generated previews, logs and backups.
- Availability of the API and external satellite/weather providers.

## Implemented controls
- PBKDF2 password hashing; no plaintext secrets in the database.
- HMAC-signed access/MFA tokens with expiry, token-version invalidation and a `revoked_tokens` table for logout/logout-all.
- TOTP 2FA with Fernet-encrypted secrets, replay protection and password re-authentication for enable/disable.
- Password change requires the current password and bumps the token version.
- One-time email verification/password-reset tokens with expiry; production requires SMTP and rejects dev token echoes/demo seeding.
- Database-backed rate limiting (shared across workers) with login lockout; body-size limit; production config guard; security headers.
- Account export/deletion with password confirmation; audit log retrieval/export; token/rate-limit maintenance.
- SQLite/PostgreSQL migration additive behavior, schema-version guard and migration plan.
- Backup manifest SHA-256, SQLite integrity check and count verification before restore; pre-restore safety copy; retention.

## Residual risks / limits
- Access tokens remain valid until expiry if a token is stolen and the user does not log out/change the password; there is no per-device refresh-token rotation.
- The browser stores the access token in `localStorage`; XSS remains a full account-compromise risk. CSP and CSRF-relevant headers are set, but a strong CSP/strict XSS review is still required.
- No encryption at rest for SQLite/uploads/backups in the default path; rely on full-disk/volume encryption and OS permissions.
- `secret.key` is a local file; use a secret manager/KMS and restrict permissions. Rotating it invalidates tokens and can invalidate TOTP secrets encrypted from the derived key.
- Audit logs are application records, not a WORM/immutable system; add external append-only shipping/retention for compliance.
- SMTP delivery, Sentry ingestion and live PostgreSQL paths require service-specific integration tests.
- The frontend has no automated accessibility/security audit; run OWASP ZAP / axe / dependency scanning before a public launch.

## Recommended pre-public-launch checklist
1. Run behind HTTPS with HSTS at the proxy; set `AGROVA_ENV=production`, `AGROVA_SEED_DEMO=0`, `AGROVA_DEV_SHOW_RESET_TOKENS=0`, SMTP, CORS and app URL.
2. Put backups on encrypted offsite storage and test a full restore/verify.
3. Enable disk/volume encryption and restrictive file permissions; move `secret.key` to a secret manager or mount it read-only.
4. Add central log/metrics/alerting and on-call runbooks.
5. Run dependency/vulnerability scanning, a load test and an external penetration test.
6. Add MFA recovery codes/backup codes and mandatory MFA for privileged roles if required.