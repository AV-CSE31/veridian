# Synthetic payment walkthrough

The SDK installs with the existing `veridian-ai` wheel. The example uses a
local OPA 1.x executable and two temporary SQLite databases. It writes signed
synthetic permit and receipt files for a separate offline verification.

From a checkout with the development dependencies installed, build a wheel
with `python -m build`. Create a fresh virtual environment and install the
built wheel for the candidate version. Activate that environment before
running these commands. Use a verified OPA executable for your platform.
[OPA binaries and published checksums](https://github.com/open-policy-agent/opa/releases/tag/v1.23.0)

```sh
python benchmarks/agentropy_gate/exercise.py demo --opa /absolute/path/to/opa --output synthetic-payment

veridian verify-outcome --opa /absolute/path/to/opa \
  --policy synthetic-payment/policy.rego --action synthetic-payment/action.json \
  --state synthetic-payment/state.json --permit synthetic-payment/permit.json \
  --receipt synthetic-payment/receipt.json --result synthetic-payment/result.json \
  --keys synthetic-payment/keys.json --audience synthetic-executor
```

The demo reports one effect. The independent CLI process reports
`"outcome":"verified"` and exits 0. The output directory must be new. The
signing key is a public test vector, and the example uses synthetic evidence.

A host using `OpaContract` must approve the executable and exact Rego source
before evaluation and authenticate the state and evidence producers. An
`OpaEvidence` reference describes a host-verified fact with a SHA-256 commitment
to the exact payload. The contract receives the action, state, and these bound
evidence records in its `pre` rule. In `post`, it receives the action, original
state, verified receipt, and bound result. OPA evaluates only the local pure
capabilities enabled by the adapter.

The CLI takes a receipt key file and verifies the permit and receipt
independently. Use `--permit-keys` if their trust roots differ. The
[permit protocol](../../spec/permit/README.md) describes expiry, recovery, and
the trust placed in downstream observations.

## Crash checks

```sh
python benchmarks/agentropy_gate/exercise.py crash-matrix --opa /absolute/path/to/opa
```

This exits a separate worker at five execution boundaries. One exit falls
between the permit update and outbox insert. Restart must see neither a consumed
permit nor a queued intent at that boundary. Recovery runs after expiry and
performs zero dispatches. Before a rail commit, the result is expired or
unknown. After a commit, recovery verifies the existing durable receipt or
signs the observation returned by read-only lookup.
