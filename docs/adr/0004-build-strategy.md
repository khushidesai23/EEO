# ADR 0004: Dockerfile and immutable prebuilt images first

- Status: Accepted for initial implementation
- Context: Reproducibility and digest-level provenance matter more than broad framework autodetection.
- Decision: Implement explicit Dockerfile builds and prebuilt OCI images first. Record image digests, use bounded isolated workers, and scope cache reuse to a project trust boundary. Add buildpacks only after a supported-language fixture matrix exists.
- Consequences: Repositories without supported build inputs receive explicit guidance; no build execution is implemented in P0.
