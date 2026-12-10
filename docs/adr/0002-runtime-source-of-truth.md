# ADR 0002: Split control-plane and runtime state ownership

- Status: Accepted for planned architecture
- Context: API requests need durable control-plane history while Kubernetes observes runtime resources.
- Decision: PostgreSQL is authoritative for user-facing requests, jobs, audit, and build metadata. Once submitted, the Kubernetes Environment custom resource spec is authoritative for desired runtime state; CR status is authoritative for observed runtime state. The API projects observed status into PostgreSQL. One owner mutates each managed runtime resource.
- Consequences: Reconciliation and projection must be idempotent and generation-fenced. Neither controller nor DB projection is implemented in P0.
