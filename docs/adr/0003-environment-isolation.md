# ADR 0003: Per-environment namespaces with explicit limits

- Status: Accepted as initial isolation design; risk recorded
- Context: Preview services and data must be separated between environments.
- Decision: Use a dedicated namespace per environment, stable ownership labels, restricted workload policy, quotas, network policy, scoped credentials, and synthetic per-environment data. Builders are isolated from control-plane credentials. Do not claim namespace boundaries alone safely contain arbitrary hostile workloads; untrusted workloads may require dedicated nodes, VMs, or sandbox runtimes.
- Consequences: CNI enforcement and policy tests are deployment prerequisites. Kubernetes isolation is not implemented in P0.
