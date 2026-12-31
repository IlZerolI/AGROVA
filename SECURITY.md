# Security policy

Please report security vulnerabilities privately rather than opening a public issue.

- Preferred: use GitHub private vulnerability reporting / security advisories for this repository.
- If that is unavailable, contact the project maintainer through the repository owner’s private channel.
- Include the affected version/commit, deployment mode (SQLite/PostgreSQL, Docker/local), environment, and a reproducible request or description.
- Do not include real credentials, API keys, private keys, user data, or production backups in a report.

Supported/tested configuration: AGROVA 2.0 with SQLite in the default deployment and the documented production configuration. See [docs/SECURITY.md](docs/SECURITY.md) for the threat model, controls, and residual risks. Live PostgreSQL, SMTP, Sentry, and external-provider outages require the corresponding integration/service to verify end-to-end.

Do not commit `.env`, `data/secret.key`, databases, logs, or backups. The repository’s `.gitignore` excludes them, but zip/web uploads can include them unless you clean first.