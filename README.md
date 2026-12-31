# AGROVA 2.0 — Real-World Agricultural Intelligence

AGROVA is a local-first precision agriculture platform for small/mid-sized farms.
This workspace contains the verified **AGROVA 2.0** implementation: real Sentinel-2
imagery through Earth Search (AWS Open Data), real Open-Meteo weather/forecast/archive
data, field analytics, transparent rule-based recommendations, report exports and
offline synchronization.

> Demo data is synthetic and labelled as such. Weather archive/forecast values are
> model output (not station observations); ET0 is FAO-56 computed locally. Satellite
> indices are computed from real provider imagery with SCL cloud/shadow/snow masking.
> Nothing in this project fabricates observations, diagnoses disease, recommends
> chemical dosing, or guarantees yield.

## Quick start

Requirements: Python 3.11+ (tested with 3.13), Node 20+, npm, and optional `rasterio`
for GeoTIFF ingestion. `rasterio` is installed in the current environment.

Backend (from `backend/`):

```bash
python3 -m pip install -r requirements.txt   # if present; otherwise install fastapi, uvicorn,
                                            # sqlalchemy, pydantic, shapely, pyproj, rasterio, numpy
python3 -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

Frontend (from `frontend/`, dev server on :5173 with the Vite proxy to :8000):

```bash
npm install
npm run dev
```

Production frontend (served by the backend at `/` and `/assets`):

```bash
cd frontend
npm run build
cd ../backend
python3 -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Open <http://127.0.0.1:8000>. Demo login: `demo` / `agrova-demo-2026`
(the demo farm/data is synthetic; disable with `AGROVA_SEED_DEMO=0`).

## Container / CI
`Dockerfile` builds the frontend, installs backend requirements and runs the
API with `/data` on a volume; `docker-compose.yml` shows a production-shaped
example (set SMTP/CORS/app URL/env). `docs/DEPLOYMENT.md` has the production
checklist and `.github/workflows/ci.yml` runs backend tests + frontend tests/build,
plus a Docker build and container smoke job; CI is green. The container has been
built and smoke-tested by GitHub Actions, though the local Docker daemon is
unavailable here, so there is no additional local build. The `.dockerignore`
deliberately excludes generated data/secrets while keeping `backend/app` and
`backend/requirements.txt` in the build context.

## Repository / GitHub
- `.gitignore` excludes `data/`, `secret.key`, databases, logs, `.env`,
  `node_modules/`, and build output; `.dockerignore` mirrors those rules for
  image builds. Commit source/tests/docs/config, not generated runtime data.
- `LICENSE` is MIT; `SECURITY.md` is the vulnerability-reporting policy;
  `CONTRIBUTING.md` has setup/test/PR expectations; `CHANGELOG.md` tracks 2.0.0.
- CI runs backend tests, frontend tests/build, Compose validation, Docker build,
  and a container smoke test. Add a GitHub remote and push; do not upload a zip
  containing `data/`, `node_modules/`, or `dist/` if you want a clean repo.
- `.github/dependabot.yml` keeps pip/npm/Actions dependencies current. After the
  MapLibre GL security update, `npm audit` reports 0 vulnerabilities.
- See `docs/GOALS.md` for the 100-goal status and known gaps.

Environment variables (see `backend/app/config.py`):

| Variable | Default | Purpose |
|---|---|---|
| `AGROVA_DATA_DIR` | `<project>/data` | SQLite DB, secret key, satellite cache, previews, logs |
| `AGROVA_DATABASE_URL` | `sqlite:///$DATA_DIR/agrova.db` | Database URL (SQLite in this deployment) |
| `AGROVA_ENV` | `development` | Environment label |
| `AGROVA_TOKEN_MINUTES` | `720` | Bearer token lifetime |
| `AGROVA_CORS_ORIGINS` | localhost:5173, 127.0.0.1:5173 | CORS allow-list |
| `AGROVA_WEATHER_TIMEOUT` | `10` | Open-Meteo timeout (seconds) |
| `AGROVA_WEATHER_CACHE_MINUTES` | `15` | Weather snapshot cache |
| `AGROVA_RATE_LIMIT_PER_MINUTE` | `600` | In-memory API limit per IP |
| `AGROVA_LOGIN_RATE_PER_MINUTE` | `60` | Login limit per IP |
| `AGROVA_MAX_UPLOAD_MB` | `25` | GeoTIFF upload limit |
| `AGROVA_SEED_DEMO` | `1` | Seed the synthetic demo farm |

`data/secret.key` is generated outside source control and must not be committed.

## What was implemented (phases 1–8)

### Phase 1 — Real satellite imagery
- Earth Search STAC search (`sentinel-2-c1-l2a`) by field bounding box, date range and
  scene-level cloud-cover filter.
- Field-window processing with `rasterio`: windowed COG reads, reprojection to the
  requested CRS, SCL cloud/shadow/snow masking, valid-pixel statistics.
- Indices: NDVI, EVI, NDWI, NDMI, MNDWI (and GNDVI where the provider bands allow).
- Scene caching, stored scene metadata (provider, acquisition time, cloud, CRS, bands,
  processing, bounds, valid-pixel fraction, limitations), image serving, date comparison.
- Upload remains available for cloud-masked GeoTIFFs (rasterio optional for index maths).
- No automatic downloads, no fabricated imagery. Provider failures return explicit
  `satellite_provider_unavailable` / `rasterio_unavailable` / `no_valid_pixels` states.

### Phase 2 — Weather intelligence
- Open-Meteo current + forecast (`forecast_days`) and `past_days` archive
  (`/api/fields/{id}/weather/history`, up to 92 days).
- Daily temperature, humidity, precipitation/rain/snow, wind mean/max/gust, shortwave,
  provider ET0 and locally computed FAO-56 ET0.
- Explicit provenance per day: `open-meteo-forecast` vs `open-meteo-historical-model`,
  `is_observed` false, `is_estimated` true for model output; ET0 provenance `fao56-computed`.
- Weather history table with upsert by `(field_id, date, provider)`, cached/stale fallback
  when the provider is unavailable, and a UI chart + recent-day table.

### Phase 3 — Advanced field analytics
- Vegetation trends (NDVI/NDWI) with OLS slope per day, change, R², direction and
  confidence/low-sample labels.
- Moisture summary from precipitation/ET0/effective precipitation, optional NDWI mean
  and soil-moisture samples.
- Seasonal comparison by scene month and crop-cycle comparisons (yield and NDVI deltas).
- `/api/fields/{id}/analytics`, report generation, stored `FieldReport` snapshots,
  JSON/CSV export, and a UI Analytics tab with weather history.

### Phase 4 — Agricultural intelligence
- Recommendation runs persist rules + inputs + data status (`RecommendationRun`).
- Compare two runs: added/removed/changed rules by `rule_id` (severity/confidence/title).
- Existing rules expose inputs, confidence basis, limitations, suggested verification and
  data status; no dosing, diagnosis or guaranteed yield.

### Phase 5 — Data management
- Satellite/weather caching, historical weather storage, provenance columns, migration
  runner, backup/restore CLI, sync push/pull with conflicts, offline mutation queue.
- Reports and recommendation runs are snapshots; exports include provenance/limits.

### Phase 6 — Interface
- React + MapLibre field map with NDVI/EVI/etc. image overlays from real scenes, layer
  controls (overlay clear), date/cloud search, load/process, compare, analytics,
  weather-history chart, report generation/export, recommendation history/compare.
- Professional responsive UI; production build served by FastAPI. Login supports MFA
  challenges, forgot-password/reset links, and email-verification links via the SPA
  fallback (`/reset-password`, `/verify-email`).

### Phase 7 — Production readiness
- Additive idempotent migrations with `schema_version` (v5), including auth tables,
  per-user MFA/reset fields and a revoked-token table for logout/logout-all.
- Backup/restore with safety copies, SHA-256 manifests, integrity/count verification,
  retention by count and age, CLI `backup`/`restore`/`run`/`prune`/`verify`/`--dry-run`,
  and a background scheduler loop with retries/backoff.
- Structured request logging with `X-Request-ID`, optional JSON logs, rotating files,
  security headers, rate limiting backed by a shared database table (in-memory fallback)
  for API and login routes, 429 + `Retry-After`, and login lockout after five failures.
- 2FA/TOTP with encrypted secrets, replay-resistant verification, email verification,
  enumeration-safe password reset with session/token revocation, password change with
  current-password re-auth, logout/logout-all, PBKDF2 hashing and expiring HMAC tokens.
- Optional Sentry error monitoring when `SENTRY_DSN` is set (catch-all logs request id).
- Input validation via Pydantic, bounded uploads/request bodies, hardened `/health` and
  `/ready`, DB connection timeout, and a backend-only static build.

### Phase 8 — Testing
- 66 passed, 1 skipped in the default environment (the skip is a missing optional
  rasterio branch; `rasterio` is installed here, and the missing-dependency 503 branch
  is covered directly). The full suite takes about 16–17 s.
- New coverage: weather history upsert/cached/stale, satellite STAC storage/dedupe/compare,
  recommendation runs/compare, reports/CSV export, analytics functions, backup/restore,
  retention by count/age, scheduler config, migration v4→v5/column preservation, the
  rasterio-missing 503, structured request logging, JSON-log config, the 429 rate-limit
  path, shared counters across clients, TOTP setup/enable/login/replay/disable, email
  verification/resend, password reset/session revocation, password change with session
  revocation, logout/logout-all, audit export, backup tamper rejection, body-size limit,
  metrics/ready/provider-status, and login lockout.
- Frontend: `tsc --noEmit` + `vite build` pass; Vitest covers the offline mutation queue
  (`npm test`, 2 tests); browser E2E verified login, dashboard, field overview,
  satellite search/load/compare/overlay, analytics/report/weather history, and
  recommendation history/compare. A registration flow, MFA enrollment, settings/password/
  audit actions and offline banner are in the SPA; browser E2E for those is not automated.
- PWA: `manifest.webmanifest` + `public/sw.js` cache the app shell and GET `/api/` reads
  (network-first, cached fallback for offline reads); mutations still need connectivity.
- Container/deployment: `Dockerfile`, `docker-compose.yml`, `.github/workflows/ci.yml`,
  `deploy/nginx.conf`, `deploy/agrova.service`, `scripts/load_smoke.py`, optional
  PostgreSQL/Sentry requirement extras, and security/restore/privacy/provider/incident/
  test/release/SBOM docs. These are CI-backed (CI builds/smokes the Docker image and
  runs the tests); local Docker daemon unavailable, and the full compose stack was
  not started locally.

## Architecture

```
backend/app/
  main.py           FastAPI routes, auth, orchestration, analytics/report/report export
  models.py         SQLAlchemy models (fields/cycles/soil/weather/scenes/indices/recs/reports, revoked tokens)
  db.py             SQLite engine/session, WAL/FK pragmas
  migrations.py     additive schema v5 runner + schema_version
  backup.py         online backup, manifest/checksum/integrity/count verification, retention, restore/safety copy
  provider_status.py thread-safe provider health metrics
  ratelimit.py      shared database-backed rate limiter + memory fallback
  mfa.py            TOTP/encrypt helpers
  emailer.py        SMTP or development .eml delivery for verification/reset
  security.py       PBKDF2, HMAC tokens, expiry
  agri.py           GDD, water balance, FAO-56 ET0, yield summaries, trends
  weather.py        Open-Meteo client, normalization/provenance, history upsert
  satellite.py      index maths, masks, PNG writer, optional rasterio ingest
  stac.py            Earth Search provider adapter, windowed COG reads, caching
  recommendations.py rule engine (inputs/confidence/limitations)
  analytics.py      trends, seasonal/cycle comparisons, report assembly
  schemas.py        Pydantic v2 validation/bounds
  exports.py        CSV/JSON export with formula-injection protection
  geo.py            validation, equal-area area, centroid, bounds, point-in-polygon
  seed.py           synthetic demo account/data
frontend/src/
  App.tsx            screens, field tabs, settings/2FA/account/audit, upload/export, recommendations
  Intelligence.tsx   satellite search/load/compare, analytics, weather history, report/recommendation panels
  FieldMap.tsx       MapLibre + Mapbox Draw, optional satellite image overlay
  api.ts             typed API client + offline queue + local mutation queue
  main.tsx           app entry, service worker registration
  styles.css         responsive visual design
frontend/public/
  manifest.webmanifest, icon.svg, sw.js  (PWA shell + GET API cache)
```

Data flows: Earth Search STAC → windowed COG/SCL → NumPy indices → PNG + metadata →
SQLite (`satellite_scenes`/`satellite_indices`) → MapLibre image layer/analytics/reports.
Open-Meteo → normalized daily rows with provenance → `weather_history` → analytics/
water balance/recommendations/reports. Users can add soil/activity/cycle/finance data;
all external values carry source/processing/limitations.

## Key API endpoints

- `GET /api/health`, `GET /api/info`, `GET /api/ready`, `GET /api/metrics`, `GET /api/provider-status`
- `POST /api/auth/login`, `/api/auth/register`
- `POST /api/auth/mfa/verify`, `/api/auth/2fa/setup`, `/api/auth/2fa/enable`,
  `/api/auth/2fa/disable`
- `POST /api/auth/email-verify/request`, `/api/auth/email-verify/confirm`
- `POST /api/auth/password-reset/request`, `/api/auth/password-reset/confirm`
- `POST /api/auth/password-change` (current + new password; revokes sessions)
- `POST /api/auth/logout` (revokes current token), `POST /api/auth/logout-all`
- `GET /api/auth/me` (includes email/verification/MFA status)
- Farms/fields/cycles/soil/activities/irrigation/costs/revenue/harvest/finance
- `GET /api/fields/{id}/weather`, `GET /api/fields/{id}/weather/history?days=90&force=true`
- `GET /api/fields/{id}/satellite/search?start=&end=&max_cloud_cover=&limit=`
- `POST /api/fields/{id}/satellite/load` (`scene_id` + search window)
- `GET /api/fields/{id}/satellite/scenes`, `GET /api/satellite/scenes/{id}/image?index=ndvi`
- `GET /api/fields/{id}/satellite/compare?scene_a=&scene_b=&index=ndvi`
- `GET /api/fields/{id}/analytics`
- `POST /api/fields/{id}/reports`, `GET /api/fields/{id}/reports`,
  `GET /api/fields/{id}/reports/{report_id}`, `.../export?format=json|csv`
- `POST /api/fields/{id}/recommendations/run`, `GET .../recommendations/runs`,
  `GET .../recommendations/runs/{run_id}/compare`
- `GET/POST /api/farms/{id}/export?entity=all&format=json|csv`
- `POST /api/sync/push`, `GET /api/sync/pull`
- `GET /api/audit?limit=`, `GET /api/audit/export?format=json|csv`
- `GET /api/account/audit`, `/api/account/audit/export?format=json|csv`
- `GET /api/account/export`

## Backup / restore / migrations

```bash
cd backend
python3 -m app.backup backup --dir ../data/backups
python3 -m app.backup run          # backup + retention cycle
python3 -m app.backup prune          # retention only (uses settings backup dir)
python3 -m app.backup restore --file ../data/backups/agrova-<stamp>.db
python3 -m app.backup verify --file ../data/backups/agrova-<stamp>.db
python3 -m app.backup restore --file ... --dry-run
python3 -m app.maintenance
```

Restore writes a `*.pre-restore-<timestamp>` safety copy, validates the backup, replaces
the live DB and runs migrations. Stop the app (or accept the in-process caveat) before
restoring; restart afterwards. The manifest includes counts, schema version and SHA-256.
`run`/`prune` apply retention by count (`AGROVA_BACKUP_RETAIN_BACKUPS`) and age
(`AGROVA_BACKUP_RETAIN_DAYS`); the background scheduler uses `AGROVA_BACKUP_INTERVAL_HOURS`
and starts on application startup. The CLI also has `backup`/`restore`/`run`/`prune`.

Schema changes are additive and idempotent; `migrate()` runs on startup and adds missing
columns/tables (v4). There is no destructive migration. For PostgreSQL, test migrations
and backup/restore separately; this deployment's verified path is SQLite.

## Tests / verification

```bash
cd backend
python3 -m pytest tests -q          # 66 passed, 1 skipped (conditional missing-rasterio branch)
cd frontend
npm test                            # 3/3 Vitest offline-queue/MFA-setup tests
npm run build                       # tsc --noEmit + vite build
```

Browser E2E (production build served by FastAPI): login demo → dashboard → field →
Satellite (search 7 scenes, load a new 2026-11-24 scene with 99% valid pixels, overlay on
MapLibre, compare newest two: NDVI 0.5415 vs 0.43466, +0.10684) → Analytics (NDVI/NDWI
trends, moisture, cycle yield, weather history 90 rows, generate report) → Recommendations
(history and compare latest two). Additional browser checks: Sync & data/settings screen
(password, 2FA, audit, account export/delete), PWA registration, and the offline/queue banner.
The exact numbers depend on the cached/provider data.

## Known limitations / honest notes

- Field perimeter uses an authalic-sphere haversine approximation (~0.2% ceiling); area
  is equal-area accurate. Use PROJ/geodetics for cadastral-grade work.
- NDVI/EVI/NDWI/NDMI/MNDWI are scene-window statistics; they are not per-pixel management
  zones and are affected by atmosphere, view geometry, soil/residue and cloud residuals.
- With fewer than three scenes the trend is labelled insufficient/low confidence; the UI
  shows that rather than inventing a trend.
- Open-Meteo archive/forecast values are model output, not station observations; ET0 is
  computed locally from those inputs. Historical daily data is capped at 92 days.
- The rate limiter is database-backed and shared across workers; if the database is
  unavailable it falls back to per-process memory (logged) and may allow requests during
  that window. It is a fixed-window limiter, not an exact token bucket. Scheduled backups
  run from the app scheduler or `run`/`prune` via cron/Task Scheduler.
- 2FA/TOTP, email verification, enumeration-safe password reset, optional Sentry and the
  shared limiter are implemented; TOTP/email/Sentry were verified in tests where their
  optional dependencies/config are available. PostgreSQL-specific paths, sentry_sdk
  ingestion and a real SMTP relay are not integration-tested here.
- Registration is available through `/api/auth/register` and the browser “Create an
  account” form; email verification must be completed when enabled. No
  dosing/diagnosis/yield guarantee exists by design.
- Satellite imagery is cached locally; old scenes remain until cleaned up manually. The
  provider archive/processing baseline can change, so scene metadata is stored with each load.

## License
MIT — see [LICENSE](LICENSE). Contributions are accepted under the same license.