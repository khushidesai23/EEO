# ADR 0005: Traefik for initial preview routing

- Status: Accepted for local Kubernetes phase
- Context: Environments need unique HTTP preview routes without exposing database ports.
- Decision: Start with Traefik Ingress/Gateway adapter, local HTTP hostnames for development, and authenticated previews. Require wildcard DNS and TLS for cloud deployment; expose no database routes.
- Consequences: Route publication follows readiness, and deletion removes routes before workloads. Routing is not implemented in P0.
