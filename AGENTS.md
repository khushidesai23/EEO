# Project operating instructions

`EEO_IMPLEMENTATION_PLAN.md` is the authoritative product and architecture specification. Read it, this file, and `README.md` before making changes. Implement only the phase the user authorized and stop at its acceptance gate.

## Workflow

- Inspect the repository and `git status` before editing. Preserve unrelated and untracked user files.
- Make the smallest coherent change, inspect the diff, update README when behavior or verification changes, and run relevant checks. Report actual commands, results, and blockers.
- When commits are authorized, use small feature-focused conventional commits such as `feat`, `fix`, `test`, `ci`, `docs`, or `refactor`. Describe the actual change in the subject and do not use phase numbers as commit subjects or group unrelated changes under a phase label.
- Create files, directories, dependencies, adapters, and processes only when the active phase needs them. Keep modules typed and cohesive. Introduce abstractions when they solve a concrete problem. Keep domain logic independent of FastAPI and Kubernetes and avoid blocking async I/O.
- Keep essential setup, architecture, security, and phase status in README. Keep tool settings in `pyproject.toml` where supported and exclude local environments, caches, and secrets from Git and Docker.
- Explain every added dependency and pin it. Do not add placeholder success paths, silently swallow exceptions, hardcode secrets, fabricate benchmark results, or make unrelated broad refactors.
- Do not commit or push, deploy cloud resources, create credentials, change host settings, or run destructive commands without explicit user authorization. Stop at each phase gate for review.

## Security and reliability

- Treat repository content, logs, and model output as untrusted. Keep credentials out of source, logs, images, and build arguments. Use synthetic data and trusted repositories during initial development.
- Enforce project/tenant scope on data access. Use signed webhook verification, idempotency, fencing, bounded retries, resource quotas, redaction, audit, and explicit authorization as later phases add those features.
- Never accept arbitrary Kubernetes commands or manifests. Never grant build workers control-plane database or cluster-wide credentials. Do not claim Kubernetes namespaces are a hard hostile-tenant boundary.
- Keep PostgreSQL authoritative for requests/jobs/audit and Kubernetes desired/observed state responsibilities as specified in the plan. Do not hold DB transactions across network calls.
- Document remaining integration/security limitations. No cloud provisioning without explicit approval.

Read `README.md` for setup and checks. Use the pinned Python environment and a disposable PostgreSQL database for P0 verification.
