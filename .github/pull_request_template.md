# Pull request checklist

- [ ] I have a clear problem statement and change summary.
- [ ] I added/updated tests for backend and/or frontend behavior.
- [ ] `cd backend && python -m pytest tests -q` passes (or I explain any environment-only skip).
- [ ] `cd frontend && npm test` and `npm run build` pass.
- [ ] I did not commit `.env`, `data/`, databases, logs, backups, secrets, or `frontend/dist`.
- [ ] API/config/UX changes are documented in `README.md` or `docs/`.
- [ ] Security/auth/backup/data-integrity behavior was not weakened without discussion.
- [ ] Demo data remains synthetic/labelled; no fabricated observations or unsupported diagnoses/dosing/yield claims.
- [ ] The diff is reviewable and unrelated reformatting is avoided.