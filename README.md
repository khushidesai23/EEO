# EEO

EEO is an AI-native ephemeral environment orchestrator. This repository is at the P0 foundation phase; it does not yet accept GitHub webhooks, create environments, or operate a Kubernetes cluster.

## Local setup (Windows + WSL2)

Run Linux development commands from the repository under your WSL home filesystem where possible (`~/src/EEO`) for better filesystem performance. Install WSL2 Ubuntu, Git, Python 3.12, `uv`, and Docker Desktop. Enable Docker Desktop's WSL integration for the Ubuntu distribution. Verify `docker compose version` inside WSL. The project does not modify Windows or WSL host settings.

```bash
cp .env.example .env
uv sync --locked --all-groups
docker compose up -d postgres
uv run --locked alembic upgrade head
make lint
make typecheck
make test
make api
```

The API listens on `http://127.0.0.1:8000`; liveness is `/api/v1/health/live`, readiness is `/api/v1/health/ready`, and OpenAPI is `/docs`. PostgreSQL is bound to localhost on port 5432. Compose uses a disposable local-only password; never reuse it outside development. To stop PostgreSQL while retaining its local data, run `docker compose stop postgres`. `make db-down` removes containers but preserves the named volume; do not remove volumes unless you intend to delete local database data.

For database integration, keep the Compose PostgreSQL service running before migrations or readiness checks. Use Python 3.12 as declared in `.python-version`; Python 3.13 is outside the supported range. CI also runs dependency auditing, secret scanning, and a vulnerability scan of the PostgreSQL development image.

## Architecture

P0 establishes one Python modular monolith, async FastAPI API process, PostgreSQL access, Alembic migrations, and local development/CI foundations. Planned separate API, durable job worker, Kubernetes operator, and optional AI worker processes will be introduced in their respective phases. See [the implementation plan](EEO_IMPLEMENTATION_PLAN.md), [ADRs](docs/adr/), [threat model](docs/threat-model/README.md), and [progress log](docs/PROGRESS.md).

## Security model and limits

The target is a reproducible self-hosted portfolio platform, not a certified public multi-tenant PaaS. Initial development uses synthetic data and trusted repositories. Local development identity is explicitly gated by `EEO_LOCAL_DEV_AUTH_ENABLED`; P0 does not yet implement authentication or authorization and exposes no user data. Do not expose this API to untrusted networks. Kubernetes namespaces alone are not considered a hard hostile-tenant boundary. Production OIDC, webhook verification, scoped GitHub tokens, workload isolation, policies, audit, and authorization are future work and are not claimed as present.

## Phase status

Only P0 is in scope until reviewed and approved. See `docs/PROGRESS.md` for executed commands, results, and known limitations. No cloud resources have been provisioned.
