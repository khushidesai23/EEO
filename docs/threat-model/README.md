# Initial threat model

## Scope and assumptions

The target is a self-hosted portfolio platform using synthetic data and trusted repositories at first. P0 is a local development API scaffold, not a production or hostile multi-tenant service. Authentication, project authorization, webhook processing, image builds, and Kubernetes workloads are not implemented yet. Keep the API on localhost and do not put real secrets or production data in this environment.

## Assets

- GitHub installation credentials and short-lived clone tokens (future)
- Project configuration, source code, image digests, and build logs (future)
- Environment secrets, database contents, and preview URLs (future)
- PostgreSQL records, audit history, signing keys, and operator credentials (future)

## Threats and planned controls

| Threat | Planned control | P0 status |
|---|---|---|
| Forged or replayed webhook | HMAC over raw body, constant-time comparison, delivery ID dedupe | Not implemented |
| Malicious PR/build instructions or dependency | Trusted-fork policy, isolated bounded builders, scoped tokens, egress controls | Not implemented |
| Secret disclosure through logs/images/prompts | Secret references, redaction, no secret build args, AI redaction | Not implemented |
| Cross-project data access | RBAC and project-scoped queries on every resource and stream | Not implemented; no user resources exist |
| Path traversal/symlink escape | Resolve and validate repository paths within checkout root | Not implemented |
| Tenant escape/resource exhaustion | Resource quotas, restricted pods/network policies, isolated builder; stronger runtime for hostile code | Not implemented |
| Public database exposure | Never create public DB routes; bind local Compose DB to loopback | Local DB binds loopback |
| Prompt/log injection | Treat repo text, logs, and model output as untrusted data | AI not implemented |
| Stale events/jobs mutating current state | Immutable generations, leases, fencing, idempotent reconciliation | Not implemented |

## Residual risks

Kubernetes namespaces are not a hard boundary for arbitrary hostile workloads. P0 provides no user authentication or authorization, so the local API must not be exposed to untrusted networks. The development database password is intentionally local-only and must never be reused.
