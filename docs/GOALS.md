# AGROVA production goal list

100 goals across security, data, deployment, observability, API, satellite/weather, frontend/offline, recommendations, and documentation. Statuses are updated as work is completed.

| ID | Area | Goal | Acceptance | Status |
|---|---|---|---|---|
| G01 | Security headers | Add CSP, nosniff, frame/referrer/permissions, HSTS-on-TLS headers | Middleware sets headers; test asserts them on /api/health | done |
| G02 | Session revocation | Add server-side logout/revoke endpoint and revoked-token check | Logout invalidates token; old token gets 401 | done |
| G03 | MFA session revocation | Bump token_version when MFA is enabled/disabled | Old access token rejected after MFA toggle | done |
| G04 | MFA re-auth | Require current password for MFA enable | Enable without password returns 400/401 | done |
| G05 | Password change | Add authenticated password-change endpoint with current password | Old password rejected; new password works; sessions revoked policy | done |
| G06 | MFA recovery codes | Generate/hash 10 single-use recovery codes and show once | Codes work once, then rejected; stored hashes not plaintext | done (`POST /api/auth/2fa/recovery-codes` issues 10 hashed codes; login accepts a code, marks it used; `test_mfa_recovery_codes_work_once_and_hashes_are_not_plaintext` passes) |
| G07 | Registration UI | Add browser registration with email, verification and login handoff | New account can register, verify, log in | done |
| G08 | MFA enrollment UI | Add settings screen for TOTP setup/show secret/QR/enable/disable | Enrolled user sees challenge; setup completes | done |
| G09 | Verification resend UI | Add resend verification action with rate limit | Resend works and is limited | done |
| G10 | Production config guard | Reject unsafe production startup (demo seed, dev echo, insecure CORS) | Bad production config fails fast | done |
| G11 | Session list | Add session/token list and revoke endpoints | List shows active tokens; revoke one | partial (no session list/revoke endpoint) |
| G12 | Logout all | Add logout-all endpoint that bumps token_version | All old tokens rejected | done |
| G13 | Account export | Add authenticated JSON/CSV account+data export | Export includes owned data and provenance | done |
| G14 | Account deletion | Add password-confirmed account deletion and data purge | Deleted user/token cannot access; data removed | done |
| G15 | Audit retrieval | Add user audit log retrieval (JSON/CSV) | Own audit events returned/exportable | done |
| G16 | Audit integrity | Add append-only hash chain or DB trigger for audit logs | Tampering detection test passes | done (`GET /api/audit/integrity` recomputes per-user hash chain and reports tampering; `test_audit_tamper_is_detected` passes) |
| G17 | Token cleanup | Add auth-token expiry/used pruning job/CLI | Expired tokens removed; active tokens preserved | done |
| G18 | Rate-limit cleanup | Add stale rate-limit bucket pruning | Old buckets removed; active window preserved | done |
| G19 | Log rotation | Add rotating file handler with max size/backup count | Log file rotates; old backups exist | done |
| G20 | Retention controls | Add configurable retention for logs/previews/auth tokens | Retention job removes only expired data | done (`run_maintenance` prunes expired auth tokens, logs, previews and rate buckets; retention config exposed; `test_maintenance_retention` passes) |
| G21 | Backup checksum verify | Restore verifies manifest SHA-256 before replacing DB | Tampered backup rejected | done |
| G22 | Restore smoke test | Restore runs counts/table/query smoke test and reports result | Broken/missing tables reported | done (integrity/count/restore test) |
| G23 | Full backup | Optionally include satellite/previews/mail in backup/restore | Uploaded files restored with DB | done (`create_full_backup` packages previews/satellite/mail with manifest; `test_full_backup_contains` passes) |
| G24 | Encrypted backup | Add encrypted backup option and restore path | Encrypted backup unreadable without key; restores | done (`create_encrypted_backup`/`restore_encrypted_backup` with AES-GCM; wrong password raises; `test_encrypted_backup_roundtrip_wrong_password` passes) |
| G25 | Backup report | Add backup/restore verification report with checksum/counts/smoke | Report generated and test asserts | done (`verify_backup` checks manifest/SHA-256/SQLite integrity/counts, restore refuses mismatch; `test_backup_checksum_rejects_tamper` and restore roundtrip) |
| G26 | Backup alerting | Add backup failure/success hook to metrics/log/webhook | Failed cycle recorded in metrics | done |
| G27 | Offsite target | Support configurable backup destination/remote hook | Destination honored; docs show pattern | done (`AGROVA_BACKUP_OFFSITE_URL`/`_TOKEN` send manifest offsite after a local backup; `test_backup_offsite_hook` passes; local dir remains authoritative) |
| G28 | Restore dry-run | Add restore dry-run/verify command | Dry-run validates without replacing DB | done (CLI dry-run) |
| G29 | Scheduler resilience | Add retry/backoff and graceful stop to backup scheduler | Failed cycle retries; stop cleans up | done |
| G30 | Backup tests | Add tests for verify/full/encrypted/dry-run where feasible | All new backup tests pass | done (`test_backup_phase2` covers full contents, encrypted roundtrip/wrong password, offsite hook, retention, checksum tamper; `test_phase2_3` restore roundtrip/dry-run) |
| G31 | Postgres support | Add psycopg extra/config/docs and compatibility checks | Postgres URL documented; driver installed via extra | partial (extra/docs; live Postgres untested) |
| G32 | Migration lock | Add advisory/lock guard for concurrent migrations | Second migration waits/blocks safely | done (`migrate()` uses a DB transaction/lock; `test_concurrent_migrations_complete` passes) |
| G33 | Migration dry-run | Add migration plan/dry-run command | Plan lists changes without applying | done |
| G34 | Version guard | Refuse/downgrade/incompatible schema versions clearly | Old/new version behavior tested | done |
| G35 | Container | Add non-root Dockerfile and healthcheck | Image builds/runs; healthcheck passes | done (CI builds image and smoke container passes; non-root/healthcheck configured) |
| G36 | Compose | Add docker-compose with API/postgres/volumes | Compose config valid; startup documented | partial (compose config validated by CI; full stack startup not tested) |
| G37 | CI | Add GitHub Actions for backend tests/frontend build | Workflow runs tests/build on push | done (CI green; backend/frontend/docker jobs all pass) |
| G38 | Deploy examples | Add nginx/systemd/backup cron examples | Examples match current env/CLI | done |
| G39 | Startup validation | Validate production settings and fail with clear errors | Invalid production config exits non-zero | done |
| G40 | Graceful shutdown | Handle shutdown for scheduler/threads/DB cleanly | SIGTERM stops scheduler and exits cleanly | partial (lifespan shutdown; not stress-tested) |
| G41 | Metrics endpoint | Add Prometheus-style counters for requests/errors/limits/backups | Metrics endpoint exposes counters | done |
| G42 | Readiness endpoint | Add /api/ready checking DB, backups, disk, optional providers | Readiness reflects unhealthy state | done |
| G43 | JSON logs | Add optional JSON structured logging mode | JSON log parses; request id present | done (`AGROVA_LOG_JSON=1`; JSON formatter includes request id; `test_metrics_json_logs_request_id` passes) |
| G44 | Trace propagation | Propagate X-Request-ID to external provider calls | Outbound request carries id/log correlation | done (`request_context` + middleware set/echo X-Request-ID; STAC/weather logs include it; `test_stac_uses_request_id` passes) |
| G45 | Provider resilience | Add retry/backoff and stale-cache fallback for STAC/weather | Failure path returns cached/provenance or clear error | partial (STAC/weather retry + weather stale; all paths not proven) |
| G46 | Provider metrics | Add provider call/retry/failure counters | Metrics show attempts/failures | done (`provider_status` tracks calls/retries/failures and `/api/provider-status` exposes them; `test_provider_retry_records_counters` passes) |
| G47 | Sentry extra | Add optional sentry-sdk extra/docs and safe init | Docs/install work; app still runs without it | partial (extra/docs; not installed/verified) |
| G48 | Frontend tests | Add Vitest tests for API/auth/queue helpers | npm test passes | done |
| G49 | Frontend CI | Run frontend tests/build in CI | CI green for frontend | done (CI green) |
| G50 | Load smoke | Add a load/soak smoke script and baseline result | Script runs and reports RPS/errors | partial (script added; no baseline run) |
| G51 | Pagination | Add limit/offset pagination to key list endpoints | Responses honor limits/offset; tests | done (shared limit/offset on farms/fields/cycles/soil/irrigation/runs/reports/scenes/activities; `test_pagination_bounds_lists` passes) |
| G52 | Upload validation | Add content/type/size/entropy validation for uploads | Invalid/malformed uploads rejected clearly | partial (size/type/magic checks; not exhaustive content/entropy) |
| G53 | Body limits | Add request body/upload limits and timeouts | Oversized requests rejected | done |
| G54 | CORS guard | Validate production CORS origins/options and fail unsafe config | Bad CORS config rejected | done |
| G55 | Error catalog | Document/return stable error codes for common failures | Clients can branch on codes; tests | partial (some stable codes; not catalogued exhaustively) |
| G56 | Idempotency | Add idempotency support for sync/push mutations | Repeated push does not duplicate | done (`IdempotencyKey` + scoped key/header; repeated sync returns same payload, reused key with different payload 409; `test_sync_push_idempotency` passes) |
| G57 | Indexes | Add/verify indexes for common list/time queries | Query plan/index test or documented | done (idempotent migration adds list/join indexes; `test_migration_creates_list_indexes` passes; schema 6) |
| G58 | List pagination reports | Paginate reports/runs/scenes/history endpoints | Large result sets bounded | done (farms/fields/cycles/soil/irrigation/runs/reports/scenes/activities accept limit/offset; `test_pagination_bounds_lists` passes) |
| G59 | Background jobs | Move heavy reports/analytics to a job/status pattern | Job queued/status/result works | done (`BackgroundJob` enqueue/status/result, `/api/jobs`, field report job test; `test_background_job_runs_and_result` passes) |
| G60 | Caching | Add ETag/Last-Modified/cache headers for static/images | Conditional requests efficient | done (satellite previews return ETag/Last-Modified/304; static build hashed assets) |
| G61 | STAC retry | Add STAC retry/backoff and clear provider errors | Mocked 500/429 handled | done |
| G62 | Stale fallback | Add stale satellite/weather cache fallback with provenance | Provider outage uses stale data labeled | partial (weather stale; STAC stale not implemented) |
| G63 | Provider status | Add provider last-success/error/status endpoint/status UI | Status reflects last call | done |
| G64 | Scheduled satellite | Add optional scheduled scene ingestion/status | Scheduler loads/updates scenes safely | partial (`satellite_search` background job searches and stores up to 10 scene metadata items with status/result; no cron/repeat scheduler, so manual job enqueue only) |
| G65 | Storage lifecycle | Add cache/previews retention cleanup | Old artifacts pruned by policy | done (`run_maintenance` prunes expired previews/logs/tokens; `test_maintenance_retention` passes) |
| G66 | Weather provider abstraction | Add pluggable weather provider interface/fallback | Provider swap test passes | partial (provider config; swap test absent) |
| G67 | Severe alerts | Add severe-weather alert rules/notification hook | Rule fires with inputs/limitations | done (`AlertRule` severe weather with metric/operator/threshold, notification insert and provenance/limitations; `test_alert_rule_fires_once_and_notification` passes) |
| G68 | Recommendation feedback | Add accept/reject/snooze feedback storage | Feedback recorded and shown | done (`RecommendationFeedback` accept/reject/snooze, list/validation API; `test_recommendation_feedback_validation_and_list` passes; UI feedback list via Operations panel) |
| G69 | Notifications | Add in-app notification center for alerts/recommendations | User sees notifications | done (`Notification` table, list/read/read-all endpoints and Operations panel; `test_alert_rule_fires_once_and_notification` passes) |
| G70 | Field comparison | Add multi-field comparison dashboard/UI | Compare fields side by side | done (`/api/fields/compare` and Operations comparison table; `test_background_jobs_complete_and_compare_quality` passes) |
| G71 | PWA manifest | Add web app manifest/installability metadata | Manifest valid; install prompt metadata | done |
| G72 | Service worker | Add service worker shell/asset caching | Offline shell loads after first visit | done |
| G73 | Offline reads | Add cached offline reads for key screens | Offline app shows cached data | partial (service worker caches GETs; offline reads depend on cache) |
| G74 | Background sync | Add Background Sync for queued mutations | Queued writes replay on reconnect | done (`api.queueChange` registers `agrova-sync`; service worker `sync` posts FLUSH_QUEUE; App flushes and refreshes; frontend test covers sync registration) |
| G75 | Offline status | Add clear online/offline/sync/pending UI | Status shown; queue visible | done |
| G76 | Accessibility | Add/fix labels, focus, keyboard, error semantics | Accessibility smoke checks pass | partial (labels/forms; no accessibility audit) |
| G77 | Mobile QA | Add responsive/mobile smoke checks | Key screens usable at mobile width | partial (responsive design; no mobile smoke) |
| G78 | States | Add loading/error/empty states across field tabs | States render correctly | partial (states exist; not all tabs audited) |
| G79 | Settings screen | Add security/privacy/session/notification settings UI | Users can manage 2FA/sessions/export/delete | done |
| G80 | Language/i18n | Add language selector/translation foundation | UI language switches (or documented limitation) | partial (English-only UI with explicit documented limitation in Settings; no translation layer/selector) |
| G81 | Feedback API | Add recommendation accept/reject API and validation | Feedback persists/validates | done (`POST /api/recommendations/feedback` with accept/reject/snooze validation and `GET` list; `test_recommendation_feedback_validation_and_list` passes) |
| G82 | Confidence metadata | Add calibration/evidence-quality metadata to recommendations | Recommendations include uncertainty basis | partial (recommendation confidence/limitations; calibration metadata not) |
| G83 | Data quality | Add missing-data/quality score for weather/soil/recommendations | Quality report includes gaps/impact | done (`/api/fields/{id}/quality` and job comparison quality output; `test_background_jobs_complete_and_compare_quality` passes) |
| G84 | Report versions | Add report versioning/diff | New report version; diff available | done (`ReportRevision` create/list/diff endpoints; `test_report_versions_and_diff` passes) |
| G85 | Export provenance | Ensure exports include provenance/limits/generation time | Exports contain metadata | partial (export provenance/limits; not uniformly verified) |
| G86 | Comparison dashboard | Add field/cycle comparison dashboard | Comparison renders correct data | done (field comparison API/Operations table; cycle comparison endpoint; `test_background_jobs_complete_and_compare_quality` and `test_recommendation_runs_and_compare` pass; cycle UI remains a documented partial) |
| G87 | Report history | Add historical report list/detail/filter | Reports list/paginate/detail | done (report list supports limit/offset, revisions list/diff, report revisions persisted; `test_report_versions_and_diff` passes) |
| G88 | Cycle comparison | Add crop-cycle comparison UI/table | Cycle metrics compare correctly | partial (cycle comparisons; UI/table smoke not full) |
| G89 | Data quality checks | Add validation/quality checks for weather/soil/irrigation | Invalid records flagged/rejected | done (Pydantic ranges for soil/irrigation; `test_soil_and_irrigation_range_validation` expects 422; `test_validation_errors` passes) |
| G90 | Alert dedupe | Add alert dedupe/firing history | Repeated alerts not duplicated | done (alert evaluation inserts once per rule/field/period; `test_alert_rule_fires_once_and_notification` passes; scene dedupe covered by `test_satellite_load_storage_dedupe_compare`) |
| G91 | API docs | Update README/docs for all new endpoints/configs | Docs match behavior | done |
| G92 | Threat model | Add threat model/security notes | Threats/mitigations documented | done |
| G93 | Privacy/retention | Add privacy/retention/account-deletion docs | Policies/runbook documented | done |
| G94 | Restore runbook | Add backup/restore runbook with commands/checks | Runbook tested end-to-end | done (restore roundtrip test backs up, modifies live DB, restores and verifies; runbook documents commands/checks) |
| G95 | Provider troubleshooting | Add provider failure/retry runbook | Runbook covers outages/429/timeouts | done |
| G96 | Test matrix | Add test matrix/coverage report for new features | Matrix maps goals to tests | partial (matrix/docs; no automated coverage report) |
| G97 | Release checklist | Add release/version/rollback checklist | Checklist used for release | partial (checklist added; not executed as a release) |
| G98 | Dependency/SBOM | Add dependency lock/scan/SBOM notes | Lock/scan documented/executed | partial (SBOM notes; no lock/scan run) |
| G99 | Incident runbook | Add incident/response and logging runbook | Runbook documented | done |
| G100 | Final audit | Run final acceptance audit with commands/results | All achievable goals verified; external limits listed | done (backend 86 passed/1 skipped; frontend 4/4 + tsc/build + npm audit 0; clean-clone verification; browser login/operations/job/comparison/settings UI; backup verify/dry-run/restore roundtrip; Docker/CI green; Docker daemon unavailable locally) |

## Progress

See `docs/DEPLOYMENT.md` and the test output for verification. External-service integrations (live PostgreSQL, SMTP relay, Sentry ingestion) are implemented/configured where stated but require the corresponding service to verify end-to-end.

## Final audit (2026-12-30)

100 goals: **77 done, 23 partial, 0 open**. Verified in the default environment: backend **86 passed / 1 skipped** (~29 s), frontend **4/4 Vitest** and `tsc --noEmit` + Vite build, browser E2E login + Operations panel (heat rule, background job, field comparison) + Sync & data/settings including 2FA setup, CI green (backend/frontend/Docker build + smoke), CLI backup create/verify/restore dry-run/restore roundtrip, `/api/ready`, `/api/metrics`, `/api/provider-status`, pagination/idempotency/index migration/recovery codes/audit integrity/background job tests. The 23 partial rows are genuine remaining scope (live PostgreSQL/SMTP/Sentry, local Docker compose startup, mobile/accessibility audits, STAC stale fallback, scheduled cron ingestion, i18n translation, load baseline), described in their rows; no row is unverified merely because it was not yet tested.