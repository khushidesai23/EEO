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

For local development, set `EEO_ALLOW_LOCAL_AUTH=true`, `EEO_LOCAL_AUTH_TOKEN`, and `EEO_LOCAL_AUTH_USER_ID`. Restrict this single-identity bearer mode to loopback. The P4 section describes OIDC access for project members. Set `EEO_GITHUB_WEBHOOK_SECRET`, `EEO_GITHUB_APP_ID`, `EEO_GITHUB_APP_SLUG`, and `EEO_GITHUB_APP_PRIVATE_KEY` from the App registration. Keep the private key out of source and logs.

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

Builds accept explicit Dockerfiles and digest-qualified image references in `eeo.yaml`. Repository contexts and Dockerfiles must stay inside the checkout. Config validation rejects unknown fields and dependency cycles. Build logs are bounded and scrub common credential formats. Keep secrets out of both the repository and Dockerfile output. Registry traffic stays on loopback, image reuse is opt-in as described below, and Dockerfile `RUN` uses BuildKit's isolated network. Base image pulls still require registry access. Use only trusted inputs with this local builder, which shares the operator's Docker engine and does not enforce hard per-build CPU or memory quotas.

## P3 local deployment

The local operator reconciles typed `Environment` resources in `eeo-control`. A preview gets an owned namespace, restricted pods, internal Services, a quota, network policies, and optional persistent storage and a generated database password. Traefik routes only exposed services after all Deployments report ready. Setting `spec.desiredState` to `DELETED` removes the route and namespace. Removing the resource itself runs the namespace cleanup finalizer.

Use k3d 5.9.0 with its bundled K3s 1.35.5 and a compatible kubectl. Run these commands in WSL2 from the checkout. They create a dedicated cluster with ingress bound to loopback.

```sh
k3d registry create eeo-p3-registry --port '127.0.0.1:5000' \
  --image 'registry:3.1.0@sha256:8a7c1aae9db5028cbc1cfe83e5969d270a50e8bc0b72eef3cc5657542ec383c9'
k3d cluster create eeo-p3-local --registry-use k3d-eeo-p3-registry:5000 \
  -p '127.0.0.1:8080:80@loadbalancer' \
  --kubeconfig-update-default=false --kubeconfig-switch-context=false --wait
export KUBECONFIG="$(mktemp)"
k3d kubeconfig get eeo-p3-local > "$KUBECONFIG"
kubectl apply -f deploy/environment.yaml
kubectl apply -f deploy/operator-rbac.yaml
uv run --locked kopf run -m eeo.preview_operator --namespace eeo-control --standalone
```

Use the service accounts from `deploy/operator-rbac.yaml` for separate, scoped kubeconfigs. Locally, use only kubeconfigs for the dedicated cluster. Start the P1 webhook worker and, in a separate process, start the preview bridge with the bridge kubeconfig:

```sh
docker compose up -d --build --wait postgres
uv run --locked alembic upgrade head
# In separate terminals
uv run --locked python -m eeo.worker
EEO_PREVIEW_REGISTRY=k3d-eeo-p3-registry:5000 EEO_PREVIEW_PORT=8080 \
  uv run --locked python -m eeo.preview_bridge
```

Use one bridge per development cluster. It consumes requests recorded when an operator-approved `build-pr` succeeds. The P1 worker must have an open snapshot for the exact SHA before deployment starts. Every build uses a distinct namespace. A ready preview remains available until its replacement passes the smoke check or the PR closes. A PR closure or expiry removes the preview and volume. For build output, the bridge rewrites the loopback registry address to the k3d registry name while preserving the digest. Start the k3d registry on port 5000 instead of the P2 Compose registry when using this setup.

The preview manifest uses the build schema. Each deployed service requires a port of at least 1024. Optional fields include `uid`, `storage: {size: 1Gi, mountPath: /var/lib/postgresql/data}`, and `passwordEnv: POSTGRES_PASSWORD` or `DB_PASSWORD` for the generated preview password. Use `readiness: {path: /health}` for an HTTP probe and routed smoke check. Without a path, the routed smoke check expects HTTP 200 at `/`. Database Services remain internal.

Set `EEO_PREVIEW_GITHUB_FEEDBACK=1` to enable feedback. The GitHub App needs Checks and Pull requests write permission in addition to the P1/P2 read permissions. Feedback updates an App-owned check for the build and one App-owned PR comment. Failed feedback is retried separately so cleanup can continue. The feedback reports local readiness without posting a public URL.

Run the signed fixture PR lifecycle against a disposable control database and the dedicated cluster. Keep any standalone preview bridge stopped during the test, which drives bridge reconciliation itself:

```sh
EEO_TEST_K3D=k3d-eeo-p3-local EEO_TEST_INGRESS_PORT=8080 \
  EEO_PREVIEW_REGISTRY=k3d-eeo-p3-registry:5000 \
  uv run --locked pytest tests/integration/test_preview_k3d.py
```

The stack is for trusted local workloads. The operator's cluster role can manage resources across namespaces, so use a dedicated cluster. Preview HTTP is loopback only and requires the forwarded port. Keep the default local storage class on the dedicated cluster to reclaim PVC data on deletion. The operator packages are pinned: Kopf manages reconciliation and finalizers, and the Kubernetes client applies resources and queries readiness.

## P4 dashboard

Run the local API, preview operator, and bridge as above. With Node 22.12 or newer, start the dashboard from the locked frontend directory:

```sh
cd frontend
npm ci
npm run dev
```

Open the loopback address printed by Vite. Vite proxies API requests to FastAPI on port 8000. Sign in with the local development token or an OIDC JWT access token for this API. The UI keeps the token in memory for the session. Project members can view previews, persisted build logs, and audit events. Project maintainers can create, retry, and delete previews. Refresh shows asynchronous state changes.

For OIDC, set `EEO_OIDC_ISSUER`, `EEO_OIDC_AUDIENCE`, and `EEO_OIDC_JWKS_URL`. Use a trusted HTTPS issuer and configure it to issue RS256 JWT access tokens with type `at+jwt` for the API audience. Provision project membership for `oidc:<first 24 hex characters of SHA-256 of the issuer>:<subject>`. The dashboard accepts access tokens obtained from the provider. Installation registration and project creation remain local operator actions.

For manual previews, set `EEO_PREVIEW_IMAGE_PREFIXES` to a JSON array of administrator-approved repository prefixes ending in `/`. The form accepts an exact source SHA label and a JSON version of the preview manifest, using digest-qualified images. This flow deploys the approved images directly and does not fetch a branch or attest to the relation between an image and the supplied SHA. The API caps active manual requests per project, records create/retry/delete decisions in the audit trail, and deduplicates requests using an `Idempotency-Key` scoped to the actor and project. TTL expiry and explicit deletion both use the preview bridge cleanup path.

Optional `jobs.migrate` and `jobs.seed` entries use approved digest-qualified images and the image entrypoint. Each entry identifies its internal `dependsOn` services and may provide `uid`, `env`, `timeoutSeconds`, and `passwordEnv: DB_PASSWORD`. The controller waits for ready prerequisite Service endpoints, runs migration before seed once for the preview generation, and starts the remaining workloads after both jobs succeed. Failed Jobs keep the route unpublished. P6 records a failing state and cleans the owned namespace before releasing its capacity reservation.

`npm run build` checks TypeScript and bundles the dashboard. The browser test needs disposable API and Kubernetes services, a fixture project, a fixture token, and an approved manifest. Set `EEO_UI_PROJECT`, `EEO_UI_TOKEN`, and `EEO_UI_MANIFEST`, then run `npm run test:browser`. Use a Playwright-installed Chromium or specify its local executable with `EEO_UI_BROWSER`. The image fixture in `frontend/tests/fixtures/init` uses `JOB_KIND=migrate` or `JOB_KIND=seed` to initialize the disposable database.

## P5 reliability

The queue worker reclaims expired work, rejects completions with stale or expired leases, and stops retrying after eight claims. It also marks abandoned builds failed after their persisted deadline. To replace a failed build, approve the revision again through the existing build command. An interrupted build can leave an uploaded image tag, which needs registry retention or manual cleanup.

The orphan scan reports namespaces labeled by the preview operator when their Environment owner no longer exists and they are at least 15 minutes old. Run it with a dedicated cluster kubeconfig:

```sh
uv run --locked python -m eeo.reliability --context k3d-eeo-p3-local
```

Review the reported namespaces before running the same command with `--delete`. Deletion is limited to dedicated EEO k3d contexts. The scanner checks both the owner UID and environment identity again, then sends UID and resource-version preconditions with deletion. It skips unmarked resources and aborts on an incomplete Kubernetes inventory. An older orphan without the P5 manager label needs manual inspection. For stuck finalizers, inspect the Environment, namespace owner label, PVCs, and Kubernetes events before taking any manual action.

Set a separate `EEO_METRICS_TOKEN` to expose `GET /metrics` to an authenticated scraper. Job, build, and preview counts use a fixed set of state labels. The endpoint also reports the age of the oldest runnable job. API logs have a generated request ID, and signed webhook jobs carry it through the queue. Keep both the API and scraper local.

To verify a restore after tests, use a disposable Compose database and run:

```sh
docker compose exec -T -e EEO_RESTORE_DRILL=1 postgres sh -s < scripts/verify-restore.sh
```

The drill dumps the control database, restores into a new database, compares the migration revision and control-table counts, then removes the scratch database and archive. Preview databases and registry contents are outside this backup. Keep real control-plane backups private and periodically restore them into an isolated environment.

CI runs a dedicated k3d job that restarts the operator during deployment and deletion, then tests orphan cleanup. The local equivalent uses the P3 integration test command with `EEO_TEST_RESTART_OPERATOR=1` and the operator stopped before the test starts. The test starts and stops its own controller process. Use a fresh control database for each suite run.

## P6 optimization work

Dependency impact inspection is available through the build CLI. Supply repository-relative
paths from a Git diff, including both paths for a rename:

```sh
uv run --locked python -m eeo.build impact /path/to/repo/eeo.yaml backend/app.py
```

The result contains directly affected services and their transitive dependents in build
order. Unknown paths, manifest changes, Dockerfiles, Docker ignore rules, and lockfiles
conservatively select the entire graph. Overlapping contexts select all matching services.
An empty diff selects no services. The command reports impact only.

Image reuse is opt-in for trusted local builds. For registered projects, add
`--reuse-images` to `build-pr`. For a local repository, add `--cache-scope <project-uuid>`
to `build`. Use the project's actual UUID and a dedicated trusted registry. The builder
stores content-addressed cache tags within the project's service repository and returns
immutable image digests on hits. Cache metadata remains in the local registry. Keep registry
write access restricted to trusted operators. Removing registry data removes the cache.

Cache keys include the project UUID, service context, normalized configuration,
service and dependency contents and file modes, global inputs, Docker server
version/platform, and buildx version. Source changes in independent service contexts
preserve their cached images. Unknown paths, Dockerfiles, lockfiles, and configuration
changes invalidate all affected keys conservatively.
The initial subset requires one digest-qualified FROM followed by COPY, CMD, ENTRYPOINT,
WORKDIR, ENV, EXPOSE, USER, or LABEL instructions. Base-image ONBUILD hooks, Docker ignore
files, RUN, ARG, stages, syntax directives, and continuations disable reuse. These inputs
use the existing full-build path. A missing cache tag triggers a full build, with the cache
miss recorded in its log. Builds retain their deadline, approval checks, and failure fencing.

Runtime admission uses PostgreSQL reservations and a transaction-scoped advisory lock.
Configure the dedicated cluster's request budget with `EEO_CAPACITY_CPU_MILLIS` (8000),
`EEO_CAPACITY_MEMORY_MIB` (16384), `EEO_CAPACITY_STORAGE_GIB` (64), and
`EEO_CAPACITY_ENVIRONMENTS` (8). These are administrator budgets. Align them with available
cluster capacity. Each project admits at most four running previews. Initialization overhead
is included. Dominant-resource decreasing order backfills fitting requests. After 60 seconds,
FIFO aging prevents younger requests bypassing an older request. Requests report
`capacity_wait` while queued or `capacity_exceeded` when individually impossible.
Reservations persist across bridge restarts. Failure releases capacity after confirmed
namespace deletion. Suspension releases compute after observed zero replicas while retaining
storage accounting. Kubernetes continues to schedule individual pods.

Requests must also fit the existing namespace quota of 2 CPU, 4 GiB memory, and 16 GiB
storage. A final regression test verified rejection against this quota even when the total
cluster budget had room. The backup/restore drill passed on the final schema.

Maintainers can call `POST /api/v1/environments/{id}/suspend` and `/resume`, or use
the dashboard controls. Both require a project-scoped idempotency key. Suspension starts
from READY and resume starts from SUSPENDED, which prevents overlapping transitions.
The bridge fences lifecycle changes with a persisted control version. Suspension removes
routing and scales the complete owned Deployments to zero. Resume restores the declared
single replica per workload, waits for readiness and the smoke check, and reuses PVCs and
completed initialization Jobs. Original expiry stays fixed. PR closure and deletion override
suspension. Automatic idle detection and wake-on-request remain later work.

Reproduce the build comparison against a disposable registry and run the synthetic
admission comparison with:

```sh
uv run --locked python scripts/benchmark_optimization.py --registry-port 5000 --repetitions 3 --output build-measurements.json
uv run --locked python scripts/benchmark_optimization.py --admission-only --output admission-measurements.json
```

Raw evidence is in `measurements/optimization.json`, `measurements/admission.json`, and
`measurements/lifecycle.json`. The build experiment used Docker 28.3.2 with 8 logical CPUs
and about 7.56 GiB of Docker memory on Windows, with other acceptance workloads running.
Each change case has three samples. Cold cache population took 18.843 seconds.

| Changed input | Full rebuild median seconds | Selective cache median seconds |
|---|---|---|
| Web source | 6.969 | 22.844 |
| API source and dependent web | 17.110 | 14.437 |
| Global lockfile | 26.047 | 27.532 |

There were zero missed affected services across the nine change cases. Registry pulls and
inspection overhead often outweighed saved builds for these small fixtures. The sample size
and concurrent workload limit performance conclusions. The synthetic 30-request scheduling
model used seed 42. FIFO finished in 52 model seconds, and dominant-resource ordering with
aging finished in 41. These results describe the model. Real PostgreSQL tests separately
verify atomic reservation and release. A single live Kubernetes sample suspended in 12.265
seconds and resumed in 8.203 seconds with two-second polling. Both workload replicas went
to zero, the route disappeared, and the PVC identity and stored database value survived.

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

P3 passed local acceptance on disposable k3d 5.9.0, PostgreSQL, and a local registry. The cluster test used two signed fixture PR events and real BuildKit images. The restricted bridge and operator produced separate Traefik URLs and PostgreSQL volumes. Cross-preview database traffic was blocked. A signed close event removed the first route, namespace, and volume while the second database remained usable. A mocked GitHub API verified that repeating feedback updates the existing App check and comment without creating duplicates.

The [first hosted P3 run](https://github.com/khushidesai23/EEO/actions/runs/50792661388) failed during pytest collection because the unit and cluster test shared a module name. The renamed test passed in [hosted P3 CI](https://github.com/khushidesai23/EEO/actions/runs/50795748323). The local run passed 26 tests with the opt-in k3d test run separately. Alembic upgrade, downgrade to P2, and re-upgrade passed. Ruff, mypy, actionlint, lockfile validation, and pip-audit passed. Trivy reported zero fixable HIGH or CRITICAL findings on the PostgreSQL test image. A live GitHub App run remains pending.

P4 passed local acceptance. The Chromium browser test signed in, created a manual preview, observed it ready, and deleted it through the dashboard. Its k3d migration and seed Jobs finished, and PostgreSQL returned the seeded value `42`. The fresh PostgreSQL suite passed 29 tests with one opt-in P3 test skipped and the existing Starlette warning. Authorization and idempotency tests cover unauthenticated and cross-project denial, viewer write denial, SSE log replay and redaction, and rejection of stale status writes after deletion. The P4 migration upgraded, downgraded to P3, and upgraded again. Ruff, mypy, actionlint, npm clean install, TypeScript build, and npm audit passed. [Hosted P4 CI](https://github.com/khushidesai23/EEO/actions/runs/50981801836) passed. OIDC access token validation used signed fixtures. Verification with a live OIDC provider remains pending.

P5 local verification passed against disposable PostgreSQL 16 and k3d 5.9.0. With BuildKit fixtures enabled, pytest passed 35 tests with one opt-in Kubernetes test skipped and the existing Starlette warning. The separate Kubernetes test passed with operator restarts during provisioning and deletion and a verified orphan cleanup. The recovery suite killed the queue worker process and a build process paused at a fixture checkpoint. The new worker reclaimed the lease, and the stopped build was marked failed without a deployment request. The restore drill restored the Alembic revision and control-table row counts. The P5 migration upgraded, downgraded to P4, and upgraded again. Hosted P5 CI passed in [run 50994011361](https://github.com/khushidesai23/EEO/actions/runs/50994011361). End-to-end OpenTelemetry span export remains pending.

P6 passed local acceptance. The final fresh PostgreSQL suite with `EEO_TEST_BUILDS=1`
passed 55 tests with the opt-in Kubernetes case skipped and the existing Starlette warning.
The separate `EEO_TEST_RESTART_OPERATOR=1` Kubernetes case passed in 174.52 seconds using
scoped bridge/operator accounts. It verified suspension, resume, persistent data, closure
while suspended, restart recovery, cross-preview isolation, and final cleanup. The migration
upgraded, downgraded to the previous revision, and upgraded again. Targeted tests also
verified concurrent admission and lifecycle fencing. An initial collection failure from
duplicate admission test basenames was corrected by renaming the unit module. Two initial
cluster attempts exposed Deployment patch and field-ownership issues. The final controller
applies the complete owned Deployment for both suspension and resume. Raw measured build,
scheduling, and lifecycle evidence is in `measurements/`. Hosted CI for these local commits
is pending. P7 requires separate approval.
