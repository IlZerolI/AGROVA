# Dependency / SBOM notes (verified on 2026-12-30 with Python 3.13)

## Backend (`backend/requirements.txt`)
FastAPI 0.115.0, uvicorn 0.30.0, SQLAlchemy 2.0.35, Pydantic 2.9.0, NumPy 2.5.3,
Shapely 2.2.0, pyproj 3.8.0, rasterio 1.5.2, python-multipart 0.0.12, httpx 0.27.0,
pytest 8.3.0, email-validator 2.4.0, cryptography 43.0.3.

Optional extras:
- `backend/requirements-postgres.txt`: psycopg[binary] >=3.2,<4.
- `backend/requirements-sentry.txt`: sentry-sdk >=2.0,<3.

## Frontend (`frontend/package-lock.json`)
React 18.3.x, MapLibre GL 5.24.1+ (security-patched), Mapbox draw, Vite 6, Vitest 5, jsdom 31, TypeScript 5.7.

## Recommended scans
- Backend: `pip-audit -r requirements.txt` and an SBOM tool (`syft`/Trivy) in CI.
- Frontend: `npm audit --audit-level=high` and `npm sbom`/CycloneDX generation.
- Pin exact versions in a lockfile/CI cache; regenerate and review lock changes deliberately.
- Note: the default backend `requirements.txt` is not hash-pinned; use a lockfile for reproducible production builds.