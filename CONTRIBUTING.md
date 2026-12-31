# Contributing

Thanks for improving AGROVA. This project is a local-first agricultural intelligence demo/application; keep changes focused, tested, and honest about limits.

## Requirements
- Python 3.11+ (tested with 3.13), Node 20+ (tested with 24), npm.
- Optional `rasterio` for GeoTIFF ingestion; optional PostgreSQL driver for PostgreSQL deployments.
- Git.

## Local setup
Backend (from `backend/`):

```bash
python3 -m pip install -r requirements.txt pytest
python3 -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

Frontend (from `frontend/`):

```bash
npm ci
npm test
npm run build
npm run dev   # dev server on :5173, proxy to :8000
```

For a combined local run, build the frontend (`npm run build`) and serve `frontend/dist` from the backend, or run the Vite dev server with its proxy.

## Tests
```bash
cd backend
python -m pytest tests -q

cd ../frontend
npm test
npm run build
```

Expected default result: backend **66 passed, 1 skipped** (the skip is a missing optional rasterio branch; rasterio is installed in this environment), frontend **2/2 Vitest** plus a clean production build. The skip is not a failure of the feature coverage.

## Data and secrets
- Do not commit `.env`, `data/`, `data/secret.key`, databases, logs, backups, or `frontend/dist`.
- Demo data is synthetic and labelled. Weather archive/forecast are model output, not station observations. Satellite imagery is real provider imagery when processed; the UI shows unavailable/provenance states rather than fabricating imagery.
- Do not add real credentials, keys, or production data to code/tests/fixtures. Use environment variables or a secret manager.
- If you add a feature involving backups, ensure the manifest/checksum/integrity behavior stays covered by tests.

## Pull requests
- Include a clear problem statement, change summary, and test results.
- Keep API behavior backward-compatible where possible; document schema/config changes.
- Add or update tests for backend/frontend behavior. Do not weaken a security, auth, backup, or data-integrity test without explicit discussion.
- Update `README.md` or `docs/` when endpoints/config/UX behavior changes.
- For GitHub Actions/CI changes, verify YAML and, if possible, run the equivalent commands locally.
- Keep the diff reviewable; avoid unrelated reformatting.

## Reporting bugs
Use the bug report issue template. Include the commit/version, OS, backend/frontend versions, database/backend mode, reproduction steps, expected/actual behavior, and relevant logs with secrets/redactions removed.