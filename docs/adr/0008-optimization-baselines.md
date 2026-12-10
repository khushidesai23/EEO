# ADR 0008: Measure deterministic optimization against simple baselines

- Status: Accepted for later optimization phase
- Context: Cache, impact analysis, admission, hibernation, AI, and ML claims need reproducible evidence.
- Decision: Compare dependency-aware rebuilds to full rebuild, admission heuristics to FIFO, resource prediction to median/quantile baselines, and AI diagnosis to deterministic rules. Publish fixture data, hardware, versions, seeds, repetitions, percentiles, failures, and raw results. Make no performance or accuracy claims without measurements.
- Consequences: Benchmark infrastructure follows core correctness; P0 reports no optimization results.
