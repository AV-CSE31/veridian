# Permit execution protocol

This specification covers the Python extension selected by G2. The wire vectors
define exact encodings and the TLA+ model checks the redemption and recovery
transitions. Durable state and external observations are separate trust boundaries.

## Normative rules

1. **Issue.** A trusted issuer makes a single-use permit from an ALLOW decision.
   The authorization binds the exact action, state, policy, audience, and timing
   window. The decision binds the exact verification snapshot bytes and verifier
   manifests. The snapshot binds the same authorization and state. Its capture
   time must fall inside the authorization window and precede or equal issuance.
2. **Register or revoke.** The store persists the canonical permit or a revocation
   tombstone. Once revoked, the identifier cannot be registered or redeemed.
   Redemption prevents subsequent revocation. Identical revocations are idempotent.
3. **Redeem.** Verify the signature, action digest, audience, and exact persisted
   permit. Under a SQLite write transaction, read the trusted state and policy as
   one pair, then read the trusted clock. The interval is half-open. When the
   freshness checks agree, atomically mark the permit redeemed and enqueue one
   exact dispatch intent with a durable idempotency key.
4. **Dispatch.** Only the worker that created the intent may call dispatch.
   The executor checks the signed time window again immediately before dispatch.
   It passes the window in the request and requires the adapter to enforce it
   with a trusted destination clock at the point the effect starts. A worker
   crash after intent creation can leave a pending intent for reconciliation.
5. **Recover.** Verify the signed permit and exact existing payload binding.
   Return an existing terminal receipt or query the rail through read-only
   lookup. Recovery reads no freshness input and never calls dispatch. With no
   receipt or lookup result, return `UnresolvedExecution` with status `unknown`.
   An existing provisional receipt remains available until lookup supplies a
   terminal result. Store the terminal result atomically with a signed link to
   its provisional predecessor. Receipt liveness assumes a committed result
   remains visible to lookup and a surviving worker eventually tries recovery.
6. **Verify the outcome.** Verify the receipt against trusted keys and bind it
   to the original permit and action. Bind the observed result bytes to the
   receipt. Evaluate the postcondition from the same contract version. Report
   verified, violated, or unresolved. The validity of facts reported by an
   adapter depends on the adapter and its evidence source.

Rule 1 addresses D1. Rules 2 and 3 address D4, D3, and D5. Rules 4 and 5
address D2.

## Transition reason codes

Effect failures expose an `EffectReason` through the exception's `reason`
attribute. The message supplies diagnostic context.

| Boundary | Reason codes |
| --- | --- |
| Permit binding | `invalid_permit`, `action_mismatch`, `audience_mismatch` |
| Register and revoke | `registration_conflict`, `revocation_conflict`, `permit_revoked`, `permit_not_registered`, `permit_already_redeemed` |
| Redemption and freshness | `clock_unavailable`, `freshness_unavailable`, `state_stale`, `policy_stale`, `permit_not_yet_valid`, `permit_expired`, `permit_replay_conflict`, `dispatch_deadline_unsupported` |
| Dispatch and reconciliation | `dispatch_failed`, `lookup_failed`, `outbox_missing`, `receipt_conflict`, `invalid_observation`, `effect_failure` |

## Decision precedence

| Clause set | Disposition |
| --- | --- |
| Empty | HOLD |
| Any hard violation | DENY |
| Hard unknown or error with no hard violation | HOLD |
| All hard clauses satisfied | ALLOW |
| Only soft clauses | ALLOW |

## Checks

Run `python spec/permit/check_model.py --tlc /absolute/path/tla2tools.jar`
with TLC 1.7.4. The model explores two workers, one crash, one revocation,
expiry, state rotation, and policy rotation. Its invariants cover a valid
dispatch intent, one intent per permit, freshness at redemption and effect
start, eventual terminal receipt recording with fair lookup, and recovery
without freshness reads. Five model mutations exercise these rules.

Run `pytest tests/regression/test_protocol_vectors.py` for exact canonical bytes,
digests, NFC handling, decision precedence, and Ed25519 edge cases. The
Ed25519 valid case is the empty-message vector from [RFC 8032](https://www.rfc-editor.org/rfc/rfc8032#section-7.1).
