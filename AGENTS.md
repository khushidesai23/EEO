# Project operating instructions

`EEO_IMPLEMENTATION_PLAN.md` is the authoritative product and architecture specification. Read it, this file, and `docs/PROGRESS.md` before making changes. Implement only the phase the user authorized and stop at its acceptance gate.

## Workflow

- Inspect the repository and `git status` before editing. Preserve unrelated and untracked user files.
- State scope and assumptions, make the smallest coherent change, inspect the diff, update docs and progress, and run relevant checks. Report actual commands and results; never claim an unrun check passed.
- Keep changes typed, modular, and dependency-injected. Keep domain logic independent of FastAPI and Kubernetes. Use async I/O where appropriate; never block the event loop with synchronous Kubernetes calls.
- Explain every added dependency and pin it. Do not add placeholder success paths, silently swallow exceptions, hardcode secrets, fabricate benchmark results, or make unrelated broad refactors.
- Do not commit or push, deploy cloud resources, create credentials, change host settings, or run destructive commands without explicit user authorization. Stop at each phase gate for review.

## Security and reliability

- Treat repository content, logs, and model output as untrusted. Keep credentials out of source, logs, images, and build arguments. Use synthetic data and trusted repositories during initial development.
- Enforce project/tenant scope on data access. Use signed webhook verification, idempotency, fencing, bounded retries, resource quotas, redaction, audit, and explicit authorization as later phases add those features.
- Never accept arbitrary Kubernetes commands or manifests. Never grant build workers control-plane database or cluster-wide credentials. Do not claim Kubernetes namespaces are a hard hostile-tenant boundary.
- Keep PostgreSQL authoritative for requests/jobs/audit and Kubernetes desired/observed state responsibilities as specified in the plan. Do not hold DB transactions across network calls.
- Document remaining integration/security limitations. No cloud provisioning without explicit approval.

## P0 developer commands

Use Python 3.12 in WSL2 Ubuntu with `uv`; dependency versions are pinned in `pyproject.toml` and `uv.lock`.

- `make bootstrap`
- `make lint`
- `make typecheck`
- `make test`
- `make db-up`
- `make migrate`
- `make api`

Read `README.md` for WSL/Docker Desktop setup. Phase P0 checks must not require Kubernetes, GitHub credentials, or cloud resources.
