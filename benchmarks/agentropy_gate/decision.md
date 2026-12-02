# G2 decision

**Extend OPA.** The preregistered threshold required four cases that all three
tools could not express and that shared a missing mechanism. OPA evaluated all
12 cases natively. Microsoft AGT evaluated all 12 through its built-in Rego
backend. Cedar evaluated six natively and six with host code. All 36 observed
verdicts matched the fixture. The count of common gaps was zero.

OPA owns policy evaluation over explicit facts. Veridian owns authenticated
evidence and exact-byte bindings, issuance, redemption, and postcondition
verification. The remaining implementation is a Python OPA extension. This
choice closes the standalone Rust and cross-language tracks for these cases.
The [comparison](README.md) contains the scored cells and replay commands.

## Execution

Each runner restarted after the separate mock rail committed and before the
worker reported success. All three attempted dispatch twice.

| Runtime | Unkeyed effects | Idempotent effects | Idempotent recovery |
| --- | ---: | ---: | --- |
| Restate 1.8.1, Python SDK 1.5.5 | 2 | 1 | Original receipt |
| Temporal server 1.32.2, Python SDK 1.37.0 | 2 | 1 | Original receipt |
| DBOS 3.7.0 | 2 | 1 | Original receipt |

Keep the SQLite store as the authority for the atomic redemption and enqueue
transaction. Each engine can checkpoint within its own execution boundary.
An independently committed rail still needs a stable idempotency key and
read-only outcome lookup. Replay with `durability.py`. [Restate durable steps](https://docs.restate.dev/develop/python/durable-steps) · [Temporal Activities](https://docs.temporal.io/activity-definition) · [DBOS transactions](https://docs.dbos.dev/python/tutorials/transaction-tutorial)

## Envelope

The DSSE fixture verified the exact typed permit and receipt offline. Biscuit
verified the action and audience constraints offline. Both accepted repeated
verification of the same valid artifact. Single-use and revocation remain
store responsibilities. Keep the existing versioned attestation profile to
avoid a wire migration for these scenarios. A standard DSSE interop adapter
can be evaluated when a consumer requires it. Replay with `envelopes.py`.
[DSSE protocol](https://github.com/dsse-lf/dsse/blob/master/protocol.md) · [Biscuit specification](https://doc.biscuitsec.org/reference/specifications)
