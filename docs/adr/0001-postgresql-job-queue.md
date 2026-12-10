# ADR 0001: PostgreSQL durable job queue first

- Status: Accepted for initial implementation
- Context: Lifecycle requests need durable, idempotent asynchronous processing. Operating multiple queue systems before measured need adds complexity.
- Decision: Use PostgreSQL transactions and a queue table with `SELECT ... FOR UPDATE SKIP LOCKED`, leases, fencing, bounded retries, and dead-letter state. Consider NATS JetStream or Temporal only after measured limits justify migration.
- Consequences: PostgreSQL is an operational dependency for queued work; transaction boundaries and lease recovery require integration tests. No queue worker is implemented in P0.
