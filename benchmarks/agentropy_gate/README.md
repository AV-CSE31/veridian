# Policy engine comparison

All 36 evaluations matched [the preregistered fixtures](scenarios.json) at commit `4fd78da`. The build threshold was four scenarios with the same mechanism that all three tools could not express. The results contain zero such scenarios.

| Scenario | Verdict | OPA 1.23.0 | Cedar 4.15.0 | AGT ACS 0.3.1b1 |
| --- | --- | --- | --- | --- |
| Payment conservation | Deny | Native | Host sums credits | Native Rego backend |
| Payment rolling cap | Allow | Native | Host sums prior outflows | Native Rego backend |
| Payment approval binding | Deny | Native | Native | Native Rego backend |
| Payment settlement | Allow | Native | Native | Native Rego backend |
| Deployment approval quorum | Hold | Native | Host counts distinct matching reviewers and maps a default denial to hold | Native Rego backend |
| Deployment error budget | Allow | Native | Host sums measured errors | Native Rego backend |
| Deployment change window | Deny | Native | Native | Native Rego backend |
| Deployment artifact observed | Deny | Native | Native | Native Rego backend |
| Coding protected paths | Deny | Native | Host checks the path prefix across the collection | Native Rego backend |
| Coding test evidence | Hold | Native | Host distinguishes a default denial from an explicit forbid | Native Rego backend |
| Coding review binding | Allow | Native | Native | Native Rego backend |
| Coding delivery result | Allow | Native | Native | Native Rego backend |

OPA evaluates the structured fixture directly. The released Microsoft AGT ACS SDK configures its built-in Rego dispatcher to call OPA with the policy target from `pre_tool_call` or `post_tool_call`. ACS escalations are reported as hold for the comparison. Cedar evaluates its own rules and reads host-computed facts in the cells marked above. The runner strips the expected verdict before sending each fixture to an engine. [Rego rules](comparison.rego) · [Cedar rules](comparison.cedar) · [Python runner](compare.py) · [Cedar bridge](cedar.mjs)

The fixtures use bounded integer values and synthetic evidence supplied by the local host. These runs measure decision expressiveness for those inputs. Real evidence authentication, durable effect delivery, and receipt integrity depend on host services.

## Reproduce

Run from the repository root with Python 3.11+, Node.js 18+, and OPA 1.23.0. The pinned ACS release supplies a Linux x86-64 wheel, so Windows users can run the full matrix in WSL. Set `--opa` to the path of the verified executable if OPA is outside `PATH`.

```sh
python3 -m venv .venv/agentropy-policy-tools/acs
.venv/agentropy-policy-tools/acs/bin/python -m pip install --only-binary=:all: agent-control-specification==0.3.1b1
npm install --prefix .venv/agentropy-policy-tools/cedar --ignore-scripts @cedar-policy/cedar-wasm@4.15.0
.venv/agentropy-policy-tools/acs/bin/python benchmarks/agentropy_gate/compare.py \
  --cedar-package .venv/agentropy-policy-tools/cedar/node_modules/@cedar-policy/cedar-wasm
```

`--engine opa` and `--engine cedar` run the relevant columns independently and work with native Windows binaries. The full command prints each verdict, any mismatches, and the calculated gate result.

## Compare the Veridian OPA extension

Install this checkout in the same environment and add `--with-extension --repetitions 3` to the full comparison.

```sh
.venv/agentropy-policy-tools/acs/bin/python -m pip install -e .
.venv/agentropy-policy-tools/acs/bin/python benchmarks/agentropy_gate/compare.py \
  --cedar-package .venv/agentropy-policy-tools/cedar/node_modules/@cedar-policy/cedar-wasm \
  --with-extension --repetitions 3
```

The extension evaluates the same Rego conditions through `OpaContract.decide`. The runner builds the original fixture from the canonical proposed action, authorized state, and host-supplied evidence bound by a digest. Observed outcomes are supplied as synthetic evidence for this comparison. The extension regression tests separately exercise permit redemption and signed receipt verification.

The runner rotates the path order between repetitions, verifies every verdict, and reports median and nearest-rank p95 wall-clock time per 12-fixture batch. The measurements include setup, process launch, fixture encoding and decision handling. Cedar loads WASM once per batch. The standalone OPA, AGT Rego backend and Veridian extension invoke OPA for each fixture. The extension also validates the fixture bindings and builds a decision and snapshot. Timings characterize these invocation paths on the measuring machine.

### Recorded run

The Linux x86-64 run after the bounded I/O changes matched all 144
verdicts across four paths and 3 repetitions. Times are milliseconds per
12-fixture batch.

| Evaluation path | Median | p95 |
| --- | ---: | ---: |
| OPA | 11,261.182 | 31,799.132 |
| Cedar | 673.303 | 1,165.745 |
| Microsoft AGT Rego backend | 12,293.220 | 18,388.998 |
| Veridian OPA extension | 12,978.279 | 18,815.874 |

## Sources

- [Microsoft AGT ACS policy layer and host contract](https://microsoft.github.io/agent-governance-toolkit/packages/agent-control-specification/)
- [Microsoft AGT native Rego manifest example](https://github.com/microsoft/agent-governance-toolkit/blob/main/policy-engine/examples/bank_agent/manifest.yaml)
- [ACS compatibility SDK release and available wheels](https://pypi.org/project/agent-control-specification/0.3.1b1/)
- [Cedar policy operators and functions](https://docs.cedarpolicy.com/policies/syntax-operators.html)
- [Cedar WASM release](https://www.npmjs.com/package/@cedar-policy/cedar-wasm/v/4.15.0)
- [OPA policy language](https://www.openpolicyagent.org/docs/policy-language)
- [OPA 1.23.0 release and checksums](https://github.com/open-policy-agent/opa/releases/tag/v1.23.0)
