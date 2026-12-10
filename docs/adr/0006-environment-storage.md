# ADR 0006: Fresh environment storage and synthetic data

- Status: Accepted for initial implementation
- Context: Preview environments must not mutate or clone production data.
- Decision: Provision fresh per-environment storage and synthetic seed data. Retain PVCs during explicit suspension; clean storage according to an explicit reclaim policy and verify removal. Consider snapshots only when CSI support and restore tests exist.
- Consequences: Suspended environments continue to consume storage. No Kubernetes storage resources are implemented in P0.
