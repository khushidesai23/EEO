# ADR 0007: AI remains optional and advisory

- Status: Accepted for planned AI features
- Context: Repository content and logs are untrusted, and the core orchestrator must work without an AI provider.
- Decision: AI is separately enabled per project, has no direct cluster-admin access, raw secrets, or unrestricted shell, and produces structured evidence-linked proposals requiring maintainer approval before changes. Redact credentials and enforce per-run budgets and retention settings.
- Consequences: Deterministic core paths remain available without AI. No AI or ML behavior is implemented in P0.
