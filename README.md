# EEO

EEO will create isolated preview environments for pull requests. Phase P0 provides the FastAPI control API, PostgreSQL connectivity, and an Alembic baseline. The health endpoints and generated API schema are the current public surface.

## Local development

Use Python 3.12, uv, and Docker Compose. On Windows, run the commands in WSL2 Ubuntu with Docker Desktop integration enabled for that distribution. Keep the checkout under your Linux home directory for faster file access.

```sh
uv sync --locked
docker compose up -d --build --wait postgres
uv run --locked alembic upgrade head
uv run --locked uvicorn eeo.main:app --reload --host 127.0.0.1 --port 8000
```

The API serves `/api/v1/health/live`, `/api/v1/health/ready`, and `/openapi.json`, with interactive docs at `/docs`. Readiness checks PostgreSQL and returns 503 if it cannot complete the query within five seconds. If port 5432 is occupied, set `EEO_POSTGRES_PORT` to a free loopback port and update `EEO_DATABASE_URL` to match. Use `.env.example` as a template for local overrides. `docker compose down` stops the service and preserves the named volume.

## P1 GitHub integration

`POST /api/v1/webhooks/github` accepts signed `pull_request` events for registered repositories, limits bodies to 1 MB, and stores a delivery plus durable job atomically. Duplicate delivery IDs receive 202 without duplicate work. The worker runs with `uv run --locked python -m eeo.worker`; it claims jobs with PostgreSQL `SKIP LOCKED`, leases, bounded retry backoff and fencing, then fetches the current PR state before saving it so stale event payloads do not override GitHub's current state. GitHub App installation starts at `POST /api/v1/github/installations/start`; a one-time, expiring state is consumed at `/api/v1/github/installations/callback`. App JWTs mint short-lived installation tokens in memory for repository sync and private PR lookups. `POST/GET /api/v1/projects` and `GET /api/v1/projects/{id}` scope project visibility to membership.

Project routes are disabled until local auth is explicitly enabled with `EEO_ALLOW_LOCAL_AUTH=true`, `EEO_LOCAL_AUTH_TOKEN`, and `EEO_LOCAL_AUTH_USER_ID`. Restrict this single-identity bearer mode to loopback development; production authentication requires OIDC and project-scoped identities. Set `EEO_GITHUB_WEBHOOK_SECRET`, `EEO_GITHUB_APP_ID`, `EEO_GITHUB_APP_SLUG`, and `EEO_GITHUB_APP_PRIVATE_KEY` from the App registration. Keep the private key out of source and logs.

After updating, run migrations before the API or worker: `uv run --locked alembic upgrade head`. Test the P1 integration suite only against a disposable PostgreSQL database.

## P2 builds

Use a dedicated Docker Desktop or Linux Docker engine for trusted local builds. Start the loopback-only registry, validate the manifest, and build a full commit SHA:

```sh
docker compose up -d registry
uv run --locked python -m eeo.build schema
uv run --locked python -m eeo.build validate /path/to/repo/eeo.yaml
uv run --locked python -m eeo.build build /path/to/repo <full-commit-sha>
```

Use `build-pr <project-uuid> <pr-number> <full-commit-sha>` for a registered GitHub project. This is a local operator command. The operator approves the exact SHA by invoking it. The command checks that the PR is open and its head belongs to the registered repository, gets a short-lived contents-read token, and checks the head again before recording a successful result. The token is confined to the Git fetch subprocess. PostgreSQL records the attempt, configuration hash, image digests, durations, and bounded logs. A failed or cancelled build produces a failure record instead of a successful result. Use Ctrl+C to cancel. A hard process kill can leave an interrupted attempt in the running state; abandoned registry uploads require manual cleanup.

P2 accepts explicit Dockerfiles and digest-qualified image references in `eeo.yaml`. Repository contexts and Dockerfiles must stay inside the checkout. Config validation rejects unknown fields and dependency cycles. Runtime fields for storage, secret injection, and test jobs are outside P2. Build logs are bounded and scrub common credential formats. Keep secrets out of both the repository and Dockerfile output. Registry traffic stays on loopback, cache reuse is disabled, and Dockerfile `RUN` uses BuildKit's isolated network. Base image pulls still require registry access. Use only trusted inputs with this local builder, which shares the operator's Docker engine and does not enforce hard per-build CPU or memory quotas.

## P3 local deployment

The local operator reconciles typed `Environment` resources in `eeo-control`. A preview gets an owned namespace, restricted pods, internal Services, a quota, network policies, and optional persistent storage and a generated database password. Traefik routes only exposed services after all Deployments report ready. Setting `spec.desiredState` to `DELETED` removes the route and namespace. Removing the resource itself runs the namespace cleanup finalizer.

Use k3d 5.9.0 with its bundled K3s 1.35.5 and a compatible kubectl. Run these commands in WSL2 from the checkout. They create a dedicated cluster with ingress bound to loopback.

```sh
k3d cluster create eeo-p3-local -p '127.0.0.1:8080:80@loadbalancer' \
  --kubeconfig-update-default=false --kubeconfig-switch-context=false --wait
export KUBECONFIG="$(mktemp)"
k3d kubeconfig get eeo-p3-local > "$KUBECONFIG"
kubectl apply -f deploy/environment.yaml
kubectl apply -f deploy/operator-rbac.yaml
uv run --locked kopf run -m eeo.preview_operator --namespace eeo-control --standalone
```

Use the operator service account from `deploy/operator-rbac.yaml` for an in-cluster operator. For the local command, use only a kubeconfig for the dedicated cluster. The test submits synthetic environments directly to the CRD. From another terminal with the same cluster kubeconfig, run:

```sh
EEO_TEST_K3D=k3d-eeo-p3-local EEO_TEST_INGRESS_PORT=8080 \
  uv run --locked pytest tests/integration/test_preview.py
```

The stack is for trusted local workloads. The operator's cluster role can manage resources across namespaces, so use a dedicated cluster. Preview HTTP is loopback only and requires the forwarded port. Keep the default local storage class on the dedicated cluster to reclaim PVC data on deletion. The operator packages are pinned: Kopf manages reconciliation and finalizers, and the Kubernetes client applies resources and queries readiness.

## Checks

```sh
uv lock --check
uv run --locked ruff check .
uv run --locked mypy
uv run --locked pytest
```

To run the Python and Node image acceptance tests, start the registry as above, then run `EEO_TEST_BUILDS=1 uv run --locked pytest tests/integration/test_build.py`. When overriding the registry port, set `EEO_REGISTRY_PORT` and pass the same value to `build --registry-port` or `build-pr --registry-port`.

The integration tests require a disposable PostgreSQL database. CI applies migrations, runs the tests, audits Python dependencies, scans for committed secrets, and scans the PostgreSQL image built by Compose. The image uses a digest-pinned PostgreSQL 16.16 base and applies security updates from its Alpine release. The entrypoint uses Alpine's `su-exec` to switch to the PostgreSQL user. Trivy fails on fixable HIGH or CRITICAL OS and library findings without a CVE ignore list. Use `docker compose build --no-cache postgres` to refresh the Alpine packages locally.

## Architecture

Keep one Python modular monolith. Add modules and processes as the active phase needs them. PostgreSQL owns requests, jobs, audit records, and build metadata. Use a transactional PostgreSQL queue with leases, fencing, and bounded retries. Kubernetes owns desired and observed runtime state after submission. Give each managed resource a single controller and use generations to reject stale updates.

Start with explicit Dockerfile builds and immutable prebuilt image digests. Scope caches to the project's trust boundary. Route ready previews through Traefik with authentication and TLS outside local development. Give each preview fresh storage with synthetic data and define reclaim behavior. Suspension retains its storage. Measure optimization against simple, reproducible baselines. Keep AI optional and advisory, redact inputs, and require approval before writing proposed changes.

## Security

P0 exposes health and schema endpoints and has no user authentication. Keep the API and development database on loopback. Use the example credentials only with disposable local data. Keep real credentials out of source, images, and logs. Readiness reports a generic error and logs only the error type.

Later phases must verify webhook signatures and deduplicate deliveries, enforce project RBAC and scoped tokens, and validate repository paths and untrusted inputs. Isolate builders from control-plane credentials. Use workload quotas, restricted pods, and network policies that the CNI actually enforces. Kubernetes namespaces alone cannot contain arbitrary hostile workloads. Treat repository files, logs, and model output as untrusted. The [implementation plan](EEO_IMPLEMENTATION_PLAN.md) specifies the phase gates and remaining controls.

## Status

P0 verification passed locally on PostgreSQL 18.0: tests, Alembic upgrade/downgrade/upgrade, lockfile, lint, type, dependency audit, offline migration SQL, and Compose configuration. The patched PostgreSQL image passed all three jobs in [GitHub CI](https://github.com/khushidesai23/EEO/actions/runs/50781186286). The local Trivy 0.69.3 scan found zero fixable HIGH or CRITICAL findings.

P1 implementation and local acceptance tests are complete. Against a fresh disposable PostgreSQL 18.0 cluster, all 10 tests passed and the migration upgraded, downgraded to base, and upgraded again. Coverage includes forged HMAC rejection, callback state replay prevention, duplicate delivery handling, stale PR refresh, worker lease recovery and fencing, repository-scoped App tokens, and project membership scope. Production OIDC and live GitHub App installation verification remain pending.

P2 passed local acceptance on Docker Desktop and disposable PostgreSQL 16.16. With `EEO_TEST_BUILDS=1`, pytest passed all 22 tests. Python and Node fixture images were built from the requested Git SHA, pushed to a disposable registry, and run by immutable digest. A later broken commit failed while the previously built images remained usable. Alembic upgraded to P2, downgraded to P1, and upgraded again. Ruff, mypy, pip-audit, the lockfile check, and actionlint passed. PyYAML is pinned for parsing repository manifests, with pinned type stubs for mypy. All three jobs passed in [hosted P2 CI](https://github.com/khushidesai23/EEO/actions/runs/50789930916). A live private-repository build still requires a configured GitHub App and approved fixture.

P3 is in progress. On a disposable k3d 5.9.0 cluster, the controller ran under its operator service account. The cluster test passed: two synthetic Environment resources returned HTTP 200 on distinct Traefik hosts, their PostgreSQL volumes held separate values, and cross-preview database traffic timed out. Closing one returned HTTP 404 and removed its namespace and persistent volume while the other database remained usable. The separate PostgreSQL and BuildKit regression run passed 25 tests with the existing Starlette warning. Ruff, mypy, actionlint, the lockfile check, and pip-audit passed. The bridge from GitHub PR state and P2 build records to Environment resources, and reporting status back to GitHub, remain open.
