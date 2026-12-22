# EEO — AI-Native Ephemeral Environment Orchestrator
## Implementation specification and Codex execution contract

Status: P0 through P5 CI passed on GitHub. P6 implements project-scoped selective image reuse, atomic runtime admission with aging, and explicit suspend/resume. README and measurements record actual local verification and benchmark evidence. Hosted P6 CI, distributed tracing, live GitHub App verification, and live OIDC provider verification remain pending. Manual previews use approved prebuilt image digests and a source SHA label. Target: a reproducible, self-hosted portfolio platform, not a certified multi-tenant public PaaS. Default development host: Windows 10 + WSL2 Ubuntu + Docker Desktop; execute Linux commands inside WSL. Use synthetic data and trusted repositories initially.

## 1. Product scope

A GitHub App receives pull request events, builds the exact revision of each affected service, provisions a complete isolated test stack in Kubernetes, publishes an authenticated preview URL, executes tests, reports status to GitHub, and removes resources on closure or expiry. Developers can also create manual environments, inspect logs, retry, suspend and resume. AI proposes configuration and diagnoses failures; ML predicts resource needs; coding agents use a scoped MCP interface. The core must work without any AI provider.

Actors: platform administrator (cluster policies, quotas, credentials), project maintainer (repository setup, configuration approval, environment operations), developer (own project environments), QA viewer (preview/test access), machine agent (explicitly scoped project operations). Non-goals: production hosting, arbitrary hostile public workloads, native mobile builds, Windows containers, automatic production database cloning, autonomous source-code merges, multi-cloud federation, billing/payment collection. Preview parity means same declared service versions and configuration shape, not production capacity or data.

### Functional requirements

| ID | Requirement | Acceptance |
|---|---|---|
| F01 | GitHub App installation and repository registration | Only installed, authorized repositories selectable; private clone via short-lived token |
| F02 | PR opened/reopened/synchronize/closed events | Create/update/delete correct environment; duplicate and stale events safe |
| F03 | Manual environment from branch or SHA | Resolve branch to immutable SHA; show creator and expiry |
| F04 | Declarative service configuration | Validate versioned schema, dependencies, ports, resource limits, paths and policies |
| F05 | Build images | Dockerfile and prebuilt OCI images initially; buildpacks later; logs and immutable digests |
| F06 | Deploy complete stack | Namespace, workloads, services, storage, configuration, secrets and health checks |
| F07 | Preview routing | Unique URL, TLS outside local development, access control, no unintended public DB ports |
| F08 | Lifecycle | Retry, cancel, update, suspend, resume, delete, TTL and orphan reconciliation |
| F09 | Dashboard | Project/environment list, state, SHA, URL, build/test logs, resource use, audit trail |
| F10 | GitHub feedback | Idempotent check/status and PR comment; never block lifecycle on comment failure |
| F11 | Testing | Declared test jobs run against preview; bounded runtime and logs |
| F12 | Optimization | Content-addressed build cache, impact analysis, resource admission, hibernation |
| F13 | AI onboarding | Validated configuration proposal, diff, approval; no silent writes |
| F14 | AI diagnosis | Evidence-linked hypothesis and bounded sandbox validation |
| F15 | ML | Resource prediction evaluated against simple baselines; safe fallback |
| F16 | MCP | Scoped create/status/log/test/delete tools with policy and audit |
| F17 | Operations | Metrics, traces, structured logs, backup/restore, documented deployment |

## 2. Architecture and decisions

```mermaid
flowchart TD
  GH[GitHub App] --> API[FastAPI control API]
  UI[React dashboard] --> API
  MCP[MCP adapter] --> API
  API --> DB[(PostgreSQL)]
  DB --> W[Durable job worker]
  W --> B[Isolated BuildKit workers]
  B --> REG[OCI registry]
  W --> K[Kubernetes API / Environment CR]
  K --> OP[Kopf reconciler]
  OP --> ENV[Per-environment namespace]
  REG --> ENV
  GW[Gateway / Traefik] --> ENV
  ENV --> OBS[OTel / Prometheus / Grafana]
  AI[Optional Python AI and ML worker] --> API
  OBS --> AI
```

One Python repository, separate processes for API, job worker, Kubernetes operator and optional AI worker. React + TypeScript UI. PostgreSQL is authoritative for user-facing requests, jobs, audit and build metadata; Kubernetes CR spec is authoritative for desired runtime state after submission; CR status records observed runtime state. API projects CR status into DB; never allow two controllers to mutate the same owned resources. Use immutable generation identifiers to fence stale work. Build workers have no control-plane DB credentials or cluster-wide credentials.

Initial stack: Python 3.12 (verify dependency compatibility), FastAPI, Pydantic v2, SQLAlchemy 2 async, asyncpg, Alembic, httpx, Kopf, Kubernetes Python client, pytest, React/Vite/TypeScript, PostgreSQL, BuildKit, OCI registry (local registry then GHCR), k3d, Traefik, GitHub Actions. Pin exact versions in lockfiles after compatibility testing. Use a PostgreSQL durable job queue first; NATS JetStream and Temporal are optional later migrations, not mandatory overlapping systems. Use Kubernetes-native Jobs for tests and builds; use rootless isolated BuildKit where supported. For cloud use Terraform, AWS EKS and a registry with suitable authentication; verify current provider and component versions before deployment. Local ingress can use HTTP on a documented localhost domain; cloud requires TLS. Use OpenTelemetry, Prometheus, Grafana; optional Qdrant, LangGraph, XGBoost, MCP SDK only after core works.

### Repository layout

Keep the layout aligned with implemented functionality. P0 uses `src/eeo/` for the API, settings, and PostgreSQL engine, `migrations/` for Alembic, `tests/` for verification, and `.github/workflows/` for CI. Root files hold setup, operating instructions, tool configuration, the dependency lockfile, and local Compose.

Add feature modules, fixtures, deployment assets, and frontend code only when the active phase uses them. Keep code together until there is a concrete reason to split it. Consolidate essential architecture, security, setup, and phase evidence in README. Keep larger artifacts separately only when their format or use requires it.

## 3. Detailed execution flow

1. Maintainer installs GitHub App; callback verifies state and installation ownership. Register repo by immutable GitHub repository ID; validate installation access. Store configuration and policy, not long-lived clone tokens.
2. GitHub POST webhook: enforce size limit, validate HMAC-SHA256 against raw bytes using constant-time comparison, validate event type and installation/repo association. Insert delivery ID and job atomically; return 202 after commit. Reject invalid signature. Duplicate delivery returns success without new job.
3. Worker claims event with lease and fencing token. Query current PR state from GitHub to handle out-of-order delivery. Determine desired SHA, base SHA, generation and expiry. Closed PR wins over stale synchronize. Do not execute fork PR code without explicit trusted approval.
4. Fetch exact SHA in isolated workspace; validate config against schema and administrator policy. Resolve dependency graph, image references, build context and service limits. Reject traversal, symlink escapes, cycles, unsupported features and secret references outside project scope.
5. Admission: check project concurrency, build slots, total requested resources and TTL. Queue if capacity temporarily unavailable; reject impossible requests. Create build records; deduplicate identical build inputs within project trust boundary.
6. Build worker clones using scoped token; do not persist token in image, build args or logs. Build with explicit context and Dockerfile; enforce CPU/memory/time/storage limits; push OCI image; record digest, duration and redacted logs. Cancel obsolete generation when possible. Failed build does not destroy last healthy preview.
7. Create/update Environment CR with immutable desired image digests, service specs, generation, expiry and policy references. Operator creates namespace and owned resources using stable labels and names. Apply default-deny network policies before workload creation. Provision secrets, PVCs, services, deployments/statefulsets and routing; use readiness/startup probes. Dependencies gate migrations/tests, not arbitrary sleeps.
8. Run migration/seed jobs once per applicable generation using synthetic data; wait for readiness. Execute configured smoke/integration tests in separate restricted Jobs. Route traffic to ready generation; on failed update retain previous healthy generation when supported (MVP may explicitly use rolling updates and report degraded state; do not promise atomic multi-service rollback).
9. Record URL, observed SHA, test results and state; update GitHub check/comment with stable identifiers. Dashboard streams bounded logs via SSE; authorization checked per stream.
10. Reconcile continuously: detect missing resources, unhealthy pods, stale generation, expiry, closed PR and orphan namespaces. Suspend by scaling supported workloads to zero and retaining PVCs; wake explicitly via UI/API initially. Delete route first, cancel jobs, remove namespace and owned storage, verify deletion, record final audit. Never delete unrelated namespaces. Registry cleanup is separate reference-aware retention job.

## 4. Configuration contract

```yaml
apiVersion: eeo.dev/v1alpha1
project: order-processing
environment:
  ttlMinutes: 1440
  idleMinutes: 60
services:
  api:
    build:
      strategy: dockerfile
      context: ./backend
      dockerfile: Dockerfile
    port: 8080
    expose: true
    dependsOn: [db]
    env:
      DB_HOST: db
    secretRefs:
      DB_PASSWORD: db-password
    resources:
      cpu: 250m
      memory: 256Mi
    readiness:
      path: /health/ready
  db:
    image: postgres:16
    port: 5432
    expose: false
    storage:
      size: 1Gi
      mountPath: /var/lib/postgresql/data
    secretRefs:
      POSTGRES_PASSWORD: db-password
    env:
      POSTGRES_DB: orders
    resources:
      cpu: 250m
      memory: 512Mi
    readiness:
      tcp: 5432
tests:
  smoke:
    image: curlimages/curl:8.12.1
    command: [curl, --fail, 'http://api:8080/health/ready']
    timeoutSeconds: 60
```

Example tags are illustrative; resolve and pin trusted digests for execution. Implement schema JSON export and CLI validation. Exactly one of image/build; unique DNS-safe service names; valid ports 1–65535; bounded service count, TTL, resource quantities and storage; DAG cycle detection with actionable errors; paths relative to repo root; allowlisted registry/base images where policy requires; env values literal, secrets references only; no privileged, hostNetwork, hostPath, arbitrary raw Kubernetes manifests or arbitrary host commands. Expose one HTTP service per route or service-specific subdomains. For frontend use same-origin reverse proxy or explicit public API URL; browser cannot resolve Kubernetes internal DNS. Support HTTP/TCP probes; migration jobs and test commands use container entrypoints/argv, never host shell interpolation. Configuration precedence: platform limits > project policy > repository configuration > permitted request overrides. Store validated normalized config hash per revision. Docker Compose import and Helm support are later optional adapters, not arbitrary manifest passthrough.

## 5. Data model and API

All IDs UUID unless external IDs; timestamps UTC; project/tenant scope on all queries; migrations and constraints required. Tables:

- users, organizations, memberships(role), github_installations(external_id unique), repositories(installation_id, external_repo_id unique), projects(repo_id, policy, config_path), project_memberships.
- environments(project_id, source_type, pr_number nullable, branch, desired_sha, observed_sha, generation, desired_state, observed_state, namespace unique, url, expires_at, last_activity_at, version, created_by); unique active PR environment per project; manual environments independent.
- revisions(environment_id, generation unique per env, sha, config_hash, normalized_config, status, failure_code).
- builds(project_id, revision_id, service, cache_key, image_digest, status, attempt, timestamps, log_ref, failure_code); cache_entries(project_id, key unique, digest, metadata, expiry).
- webhook_deliveries(delivery_id unique, event_type, repo_id, received_at, payload_digest, processing_state); avoid retaining raw sensitive payload unnecessarily.
- jobs(type, payload, dedupe_key unique, state, attempts, run_after, lease_until, lease_owner, fence, last_error); outbox(event_id unique, type, payload, published_at); audit_events(actor, action, target, result, correlation_id, timestamp, redacted_metadata).
- secret_refs(project_id, name, provider_ref); test_runs(revision_id, name, status, exit_code, log_ref); resource_samples(service fingerprint, CPU/memory summaries, timestamp); ai_runs(model, prompt_version, evidence_refs, output, approval_state, cost, latency); agent_tokens(hash, scopes, expires_at, revoked_at).

Use foreign keys, indexes on project/state/expiry, job runnable time and PR lookup; optimistic locking for environment updates; transaction boundaries for desired state + job/outbox. Queue claim via SELECT FOR UPDATE SKIP LOCKED, bounded lease, heartbeat, exponential backoff with jitter, max attempts, dead-letter state, manual retry. External side effects use stable resource names/idempotency keys; at-least-once, not exactly-once. Never hold DB transaction during network calls.

API prefix /api/v1. JSON error {code,message,request_id,details}; cursor pagination, stable sort, max page size; UTC timestamps; OpenAPI generated. Auth: local dev explicitly enabled test identity; production OIDC authorization code + PKCE, secure session cookies or validated bearer token; CSRF for cookie mutations. Enforce RBAC on every resource and stream.

| Method | Endpoint | Behavior |
|---|---|---|
| GET | /health/live, /health/ready | Process and dependency readiness; no secrets |
| POST | /webhooks/github | Signed event ingestion |
| GET | /github/installations, /github/repositories | Authorized installation inventory |
| POST/GET | /projects | Register/list |
| GET/PATCH | /projects/{id} | Details and policy update |
| POST | /projects/{id}/config/validate | Schema + policy errors |
| POST/GET | /projects/{id}/environments | Manual create/list |
| GET | /environments/{id} | Desired/observed status, generation, URL |
| POST | /environments/{id}/retry, /suspend, /resume | Idempotent state requests |
| DELETE | /environments/{id} | Asynchronous cleanup, 202 |
| GET | /environments/{id}/builds, /tests, /events, /metrics | Scoped metadata |
| GET | /builds/{id}/logs | Bounded SSE or paginated logs |
| POST | /environments/{id}/tests | Authorized test run |
| POST | /projects/{id}/ai/onboard | Proposal job |
| POST | /builds/{id}/ai/diagnose | Diagnosis job |
| GET/POST | /ai/runs/{id}, /ai/runs/{id}/approve | Inspect/approve proposal |
| GET | /projects/{id}/audit | Paginated audit records |

Mutations accept Idempotency-Key scoped to actor/project and payload hash; conflicting reuse returns 409. Use 401/403/404/409/422/429/503 appropriately; cross-tenant lookup should not leak existence. API must not accept arbitrary Kubernetes commands.

## 6. State machine and Kubernetes contract

Desired state: ACTIVE, SUSPENDED, DELETED. Observed state: REQUESTED, QUEUED, VALIDATING, BUILDING, PROVISIONING, TESTING, READY, UPDATING, DEGRADED, FAILED, SUSPENDING, SUSPENDED, RESUMING, DELETING, DELETED. Store phase timestamps, reason code, message, retryable flag, observedGeneration. Deletion allowed from any nonterminal state. Stale job cannot set READY after newer generation or deletion. Retry creates a new attempt, not duplicate environment. TTL absolute by default; resume does not silently extend it. PR closure overrides suspension. Distinguish build failure, policy rejection, capacity wait, readiness timeout, test failure and cleanup failure.

CRD: namespaced Environment in dedicated control namespace, spec {environmentId, projectId, generation, desiredState, expiresAt, services, imageDigests, policyRef}; status {observedGeneration, phase, conditions[], namespace, endpoints[], resourceRefs[]}. Use structural schema, status subresource, finalizer for external namespace cleanup. Cross-namespace owner references are invalid: use immutable ownership labels and explicit cleanup instead. Operator watches CR and owned resource events plus periodic resync; reconcile idempotently with bounded retries and leader election or single replica initially. Separate controller RBAC from workload service accounts; no cluster-admin. Namespace naming eeo-<short immutable id>; labels project/env/generation/managed-by; namespace creation only by trusted controller. Use resource quotas, LimitRange, restricted Pod Security, NetworkPolicy with CNI enforcement, no default SA token mount, nonroot where compatible, seccomp, dropped capabilities, bounded ephemeral storage. Explicitly allow DNS, required internal service traffic and approved egress. Kubernetes namespace is not a hard hostile-tenant security boundary; use dedicated nodes/VM or sandbox runtime for untrusted workloads later.

## 7. Build, cache, routing and storage details

Build strategy interface: detect(), validate(), build(), cancel(), collect_result(). Dockerfile strategy first; prebuilt digest second; buildpacks third with pinned builder/run images and supported language matrix. Never infer that package.json alone identifies a framework. For React static build provide runtime web server via Dockerfile or suitable buildpack. Validate buildpacks against Node, Python, Go and Java fixtures; unsupported repo produces explicit guidance. Build cache key includes source context digest (respect ignore rules), Dockerfile, lockfiles, build args excluding secrets, base image digests, builder/platform version and trust scope. Disable reuse for non-hermetic inputs unless explicitly safe. Registry auth scoped; image scan and SBOM (Trivy/Syft optional) before deployment; enforce policy for critical findings, document exceptions. Rootless BuildKit may require host-specific setup; do not silently enable privileged Docker socket mounts. Local trusted-only fallback must be documented.

Routing: Traefik Ingress or Gateway API adapter (choose one initially). Local wildcard localhost resolution or hosts mapping; cloud wildcard DNS and TLS certificate. Preview access through auth proxy or signed short-lived access token exchanged for secure cookie; no secrets in URLs/logs. Rate limit, validate host, no public DB routes. Health checks and route removal on delete; no public route before readiness. Storage: fresh PVC and synthetic seed per environment; use separate credentials. Later CSI snapshots only if storage class supports them; test restore and deletion. Suspend retains PVCs and image references, so storage still costs money. Database migrations must not touch shared/production DB. Use explicit storage reclaim policy and verify PVC/PV cleanup.

## 8. Frontend requirements

Pages: login, project list, connect repository, project setup/config editor, environment list, environment detail, build/test log viewer, resource metrics, AI proposal review, project settings/quotas, audit. Show state and reason, desired vs observed SHA, last update, TTL countdown, URL only when available, build attempts, test results, resource requests/usage. Filter by project/PR/state; pagination; empty/loading/error states; keyboard navigation and accessible labels; confirmation for deletion and AI changes. SSE reconnect with last event ID or fetch fallback; cap displayed logs and redact secrets; no arbitrary HTML from logs or model output. Use typed API client generated from OpenAPI or checked schema; no mock data in production. Frontend tests cover login, create, status transitions, errors and deletion.

## 9. Optimization and original engineering

A. Dependency-aware rebuild: construct DAG from explicit dependencies plus optional contract edges; map git diff paths to service contexts, shared libraries and global config; propagate impact through reverse edges; topological order; conservative full rebuild for unknown changes, lockfile/global changes or graph ambiguity. Reuse immutable images for unaffected services but still deploy isolated runtime instances in MVP. Do not share mutable DB or services merely to save cost. Later selective runtime sharing only for explicitly read-only safe dependencies with isolation tests. Compare against full rebuild on seeded changes; report recall of affected services, build time and false negatives.

B. Resource admission: implement deterministic first-fit-decreasing or dominant-resource heuristic for environment admission across capacity pools, not replacement of Kubernetes pod scheduler. Inputs CPU/memory/storage requests, quotas, pending jobs, priority, age; reserve capacity atomically, release on failure; fairness/aging avoids starvation; compare FIFO and heuristic using reproducible workloads. Kubernetes still places pods. Record admission latency, throughput, utilization and starvation.

C. Hibernation: explicit suspend first; idle detection from gateway requests plus active tests/builds; cooldown and lock prevent races; scale supported workloads to zero, preserve PVCs and desired replica counts; resume via API and readiness checks. Later wake-on-request via gateway holding page with timeout; avoid request loss claims. Benchmark warm/cold resume, compute savings, data integrity and false suspensions.

## 10. AI and ML scope

AI is advisory by default, separately enabled per project. No model gets direct cluster-admin access, raw secrets or unrestricted shell. Treat repository files, logs and retrieved text as untrusted data, not instructions. Redact credentials before inference; explicit provider consent and retention policy; local model option; per-run token/time/tool budgets; structured Pydantic outputs; record model/version, prompt version, evidence and cost; deterministic fallback when provider unavailable.

AI onboarding: scan repo tree, manifests, Dockerfiles, compose and environment variable references using deterministic parsers first. Build a typed service graph; LLM proposes eeo.yaml/Dockerfile with evidence file paths and assumptions; validate schema/policy, run sandbox build with restricted network; show diff and unresolved requirements; maintainer approves before writing branch/PR (optional later). Evaluate against manually labeled multi-framework fixtures: service/port/dependency accuracy, config validity, build success, human correction count, latency/cost. Compare rule-only baseline.

AI diagnosis: collect redacted build logs, exit codes, K8s events, probe failures, config and previous successful revision; retrieve relevant runbooks and historical failures via keyword search first, then Qdrant hybrid retrieval if justified. LangGraph nodes collect -> classify -> retrieve -> hypothesize -> verify -> report. Output root-cause hypothesis, confidence, evidence IDs, proposed diff, validation result; no automatic merge. Optional bounded sandbox rebuild of approved patch, maximum attempts and timeout. Test missing dependency, invalid port, OOM, image pull, failed migration, bad probe and prompt-injection fixtures. Compare deterministic rules vs agent on top-1 accuracy, evidence correctness, repair success, cost and latency.

ML resource prediction: collect per-service peak/percentile CPU and memory, duration, framework, source size, dependency count, requested resources and workload class. Train simple median/quantile baseline then XGBoost quantile/regression model; group/time split by repository to avoid leakage; evaluate MAE, under-provision rate, OOM and resource waste. Use safety margin, min/max policy, cold-start defaults; recommendations only until validated; no synthetic-data-only claims of production accuracy. Store model artifact/version and feature schema; detect drift and fall back. No GPU required.

MCP: expose list_projects, create_environment, get_environment, get_build_logs, run_tests, delete_environment; typed schemas, scoped short-lived credentials, project allowlist, rate/TTL/resource quotas, idempotency, audit. Destructive tools require explicit authorization policy; no raw kubectl or shell. MCP adapter calls same service/API authorization path; test malicious tool arguments, cross-project access and replay. Demo coding agent requests preview, tests, reads failure, retries and cleans up.

## 11. Security, reliability and observability

Threat model: forged webhook, replay, malicious PR/Dockerfile, dependency compromise, secret exfiltration, SSRF, path traversal, tenant escape, resource exhaustion, stale event, prompt injection, log injection, unauthorized preview. Controls: signed webhook, delivery dedupe, scoped tokens, trusted fork policy, isolated builders, egress policy, nonprivileged workloads, resource quotas, digest pinning, redaction, RBAC, input validation, TLS, audit, AI tool allowlists. Secrets via Kubernetes Secret with encryption at rest in cloud or external secret manager; never commit secrets; local dev uses generated test secrets. Restrict access to log storage and backups; define retention (default logs 7 days, audit 90 days, configurable); delete project data with explicit workflow. Use dependency scanning, secret scanning and container scans in CI. Document remaining risks; no claim of hard isolation.

Reliability: retry only transient errors; exponential backoff; deadlines per build/deploy/test/delete; cancellation and fencing; restart recovery; orphan scan; reconciliation after API outage; graceful worker shutdown; backup PostgreSQL and test restore; do not back up ephemeral data by default. Document manual recovery for stuck finalizers (inspect ownership before removing), failed registry, expired GitHub token, exhausted quota and cluster outage.

Observability: structured JSON logs with request_id, delivery_id, env_id, generation, job_id, trace_id; no secret values. OTel traces webhook -> queue -> build -> deploy -> test -> feedback. Prometheus metrics: webhook_total, queue_depth/age, job_attempts, build_duration, cache_hits, provision_duration, active_envs, requested/used resources, reconcile_errors, cleanup_age, test_failures, AI latency/cost. Avoid high-cardinality env IDs in metric labels. Grafana dashboards for lifecycle, builds, capacity, errors and AI. Alerts for stuck deletion, oldest job, failure rate and capacity. Initial SLO targets (not results): 95% trusted fixture previews ready within 5 min excluding queue, webhook acceptance p95 <500ms local, no orphan namespaces after cleanup grace in test suite. Measure hardware and sample size.

## 12. Implementation phases and acceptance gates

Each phase is a separate PR or small sequence of PRs. Do not start next phase until tests pass or user explicitly accepts documented blocker. Every phase updates README with material decisions, security considerations, and acceptance evidence. Update generated OpenAPI or schemas when the public contract changes. Estimates assume part-time development and are rough; full scope likely 14–20+ weeks, MVP 4–6 weeks depending on environment and Codex execution.

| Phase | Tasks | Exit gate |
|---|---|---|
| P0 Foundation | Repo scaffold, lockfiles, lint/type/test, local compose Postgres, settings, CI, consolidated README, and documented commands | Fresh clone starts API and DB; migrations and CI pass |
| P1 GitHub + jobs | App registration, signed webhook, delivery dedupe, PR state lookup, DB queue/leases, project RBAC, fake GitHub adapter | Duplicate/out-of-order/closed events and worker restart tests pass |
| P2 Build | Config schema/DAG, clone exact SHA, BuildKit adapter, local registry, digest/logs, timeouts/cancel | Python and Node fixture images build and run; bad build fails safely |
| P3 Deployment | k3d, CRD/Kopf, namespace policies, service/deployment/PVC, health, Traefik, smoke test, PR feedback | Two simultaneous PRs have different URLs and DBs; close cleans resources |
| P4 Product | Dashboard, manual create, auth, SSE, retries, TTL, audit, prebuilt images, migration/seed jobs | E2E UI workflow; unauthorized access denied; stale generation fenced |
| P5 Reliability | Orphan scan, fault injection, backup/restore, metrics/traces, CI e2e, security hardening | Kill worker/operator during build/deploy/delete; recovery verified |
| P6 Optimization | Cache, impact graph, admission heuristic, suspend/resume | Reproducible comparison vs baseline; DB persists across resume |
| P7 AI | Onboarding proposal, diagnosis graph, retrieval, sandbox validation, evaluation | Core works with AI disabled; labeled evaluation and injection tests pass |
| P8 ML + MCP | Metrics features, baseline/model, safe recommendations, scoped MCP | Held-out evaluation; MCP end-to-end demo and authorization tests |
| P9 Cloud + portfolio | Terraform, Helm, AWS deploy, TLS, cost controls, runbooks, demo, benchmark report | Clean deployment/teardown documented; real measurements and limitations published |

Optional after MVP: buildpacks, Compose import, CSI snapshots, NATS/Temporal migration if DB queue limits measured, multi-cluster placement, agent sandbox runtime, wake-on-request, GitLab adapter. Do not implement all by default.

## 13. Test matrix and benchmarks

Unit: schema validation, graph cycles/impact, state transitions, HMAC, authorization, cache key, quota admission, redaction, retry classification. Integration: real PostgreSQL migrations/transactions/lease expiry, GitHub mock server, registry and BuildKit, Kubernetes API/operator, SSE. E2E: PR open -> build -> URL -> test -> update -> close; two environments write different DB values; duplicate webhook; manual retry; TTL; suspend/resume; fork denial; invalid config; failed update; API/worker/operator restart. Security: forged/replayed webhook, cross-tenant IDs, path traversal/symlinks, malicious build, secret leakage, egress policy, public DB access, prompt injection, MCP scope. Chaos: kill worker after external side effect before DB commit, API timeout, registry failure, pod crash, node capacity shortage, deletion finalizer failure. Test only disposable resources; no destructive tests against production.

Benchmarks: fixed fixture repositories and commit sequences; record hardware, cluster version, concurrency, cold/warm cache, seed, repetitions, p50/p95/p99, failures. Compare full rebuild vs impact/cache, FIFO vs admission heuristic, always-on vs suspend, rules vs AI diagnosis, median vs ML. Run 1/5/10 concurrent environments locally as capacity permits; cloud scale tests only with budget approval. Publish raw CSV/JSON and scripts. Metrics: provisioning latency, build time, cache hit rate, CPU/memory requested vs used, cleanup latency, recovery time, correctness, AI accuracy/cost. Never fabricate numbers. Use actual measured resume bullets after completion.

## 14. Local and cloud operations

Local prerequisites: WSL2 Ubuntu, Docker Desktop WSL integration, Git, Python/uv, Node LTS, kubectl, k3d, Helm, adequate disk/RAM. Verify versions and available resources; do not modify host settings without approval. Use local registry, k3d single server, network-policy-capable CNI verified by test, PostgreSQL compose or Helm, Traefik. Use mock GitHub webhook first; real GitHub App requires public HTTPS callback via approved tunnel or deployed endpoint. Keep tunnel optional and protect API. Document direct commands for setup, checks, migrations, and local operation. Add automation when it removes repeated steps or prevents errors. Destructive targets require explicit confirmation or dedicated test cluster name. Document Windows/WSL filesystem performance and troubleshooting.

Cloud: Terraform modules for VPC, EKS, node groups, IAM workload identity, registry, DNS/TLS, storage, secrets and observability; use least privilege, encrypted volumes, private worker networking, budget alerts and resource tags. Decide managed vs in-cluster Postgres based on cost; document tradeoffs. Plan before apply; never provision billable resources without explicit user approval. EKS control plane, nodes, NAT, load balancers and storage may incur ongoing costs; provide teardown checklist including retained volumes, snapshots, registry and DNS. CI: lint/type/unit, integration DB, build images, scan, e2e on disposable cluster, publish only on approved release; use GitHub OIDC for cloud credentials. No long-lived cloud keys in repo.

## 15. Codex operating instructions

Create root AGENTS.md from the execution rules below. Read existing repository and this plan before edits. If repo already exists, inspect status and architecture; do not overwrite unrelated changes. For each task: state scope and assumptions; identify files and tests; implement smallest coherent change; run relevant tests; inspect diff; update README; report actual commands/results and blockers. Do not claim a test passed if not executed. Do not add dependencies without explaining purpose and pinning versions. Prefer typed, cohesive code and direct calls. Add adapters, dependency injection, modules, dependencies, or processes only to meet a concrete active-phase need. Use async I/O where useful; do not block event loop with synchronous Kubernetes SDK calls (use bounded thread executor or async client). Keep domain logic independent of FastAPI/Kubernetes. No placeholder success paths, silent exception swallowing, hardcoded secrets, fake benchmark results, unnecessary microservices or broad refactors. Mock external services only in tests or explicit dev mode. Do not commit/push, deploy cloud, create credentials, change host settings or run destructive commands without user authorization. Never expose secrets in output. If external access is missing, implement adapter + fixture tests and document real integration pending. Stop at phase gate and summarize before continuing.

Definition of done for each task: requirements linked; code and migrations; unit/integration tests as appropriate; error paths; auth/security; observability; docs; reproducible commands; no unrelated changes; acceptance evidence. Record phase status, verification commands, results, limitations, and significant architecture and security decisions in README. Keep supported tool configuration in pyproject.toml. Exclude virtual environments, generated caches, and secrets from Git and Docker build contexts.

### First prompt to Codex

Read EEO_IMPLEMENTATION_PLAN.md completely. Inspect the current repository and git status. Implement P0 only. Create AGENTS.md for operating instructions and consolidate setup, architecture, security, and progress in README. Scaffold a Python FastAPI modular monolith with typed settings, structured logging, health endpoints, async PostgreSQL integration, Alembic initial migration, pytest, lint/type checks, Docker Compose for local PostgreSQL, .env.example and GitHub Actions CI. Add files only when P0 uses them. Pin dependencies and document WSL setup. Run all feasible checks; report exact commands and results, blockers and files changed. Do not implement P1, provision cloud resources, push commits or invent test results. Stop for review.

### Subsequent prompt template

Read AGENTS.md, EEO_IMPLEMENTATION_PLAN.md and README.md. Inspect current code and verify previous phase gate. Implement phase P<N> only, splitting into small testable tasks. Preserve existing behavior. Follow acceptance criteria and security boundaries. Run unit/integration/e2e checks relevant to this phase, document actual results and remaining blockers, update the phase status and relevant decisions in README. Stop at phase gate for review; do not proceed to next phase automatically.

## 16. Portfolio deliverables

README with problem, quickstart, architecture, demo GIF/video, supported frameworks, limitations and security model. Public sample apps and reproducible benchmark scripts. Include essential architecture and threat information in README. Add diagrams, API schema, runbooks, and deployment or teardown artifacts when they serve an actual workflow. Demonstrate two PRs with isolated databases, update and cleanup, failed build diagnosis, cache/impact comparison, suspend/resume and MCP workflow. Resume: 3–4 bullets with actual measured outcomes only. No claim of world-first novelty or guaranteed hiring. The differentiator is measured orchestration correctness and optimization plus safe AI-assisted developer workflows, not merely a Vercel clone.
