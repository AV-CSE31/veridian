# Releasing Veridian

Treat a release as an approval of one tested commit and its built distributions.
Record the evidence in the [release evidence template](.github/RELEASE_EVIDENCE_TEMPLATE.md).

## Prepare the candidate

- Start from a clean checkout of the candidate from `main` after its PR checks pass.
- Set the same approved version in `pyproject.toml` and `veridian/__init__.py`.
  A release tag must use that version with the `v` prefix. The publish workflow
  checks the tag against both source versions and the wheel and sdist metadata.
- Review the migration notes below against the previous published version. Record
  any additional changes in the release notes.
- Confirm PyPI Trusted Publishing is configured for this repository,
  `publish.yml`, and the `pypi` GitHub environment.
  [PyPI Trusted Publishing setup](https://docs.pypi.org/trusted-publishers/using-a-publisher/)

## Verify the candidate

Install the locked development environment and run the local quality gates.

```bash
uv sync --locked --extra dev --extra http --extra pdf --extra pydantic
uv run --no-sync ruff check .
uv run --no-sync ruff format --check .
uv run --no-sync mypy veridian --strict
uv run --no-sync pytest -x --tb=short --cov=veridian --cov-fail-under=85
uv run --no-sync python scripts/check_protected_paths.py --mode tracked
```

Set `OPA_EXECUTABLE` to the verified local OPA binary for the OPA tests. Run
the [permit model check](spec/permit/README.md#checks) and
[crash matrix](benchmarks/agentropy_gate/walkthrough.md#crash-checks). Record the
actual test totals, skipped tests, tool versions, and dependency audit scope.
Audit locked base dependencies and the packages selected by the `all` extra.
Record the inventories and any advisory decisions separately.

Build into a fresh output directory and validate both distribution archives.

```bash
uv run --no-sync python -m build --outdir dist
uv run --no-sync python -m twine check dist/*.whl dist/*.tar.gz
uv run --no-sync python scripts/check_package_artifacts.py dist/*.whl dist/*.tar.gz
sha256sum dist/*.whl dist/*.tar.gz
```

Have an independent tester install the candidate wheel in a fresh environment
and run the [synthetic payment walkthrough](benchmarks/agentropy_gate/walkthrough.md).
Record their platform, steps, elapsed time, and any failures. Close release-blocking
findings and repeat affected checks against the exact candidate commit.

## Approve, publish, and confirm

The maintainer approves the commit, version, tag, and completed release evidence
before publishing the GitHub release. Publishing the GitHub release triggers
`publish.yml`, which runs its gates and builds the distributions uploaded by
the PyPA action.

After the job succeeds, compare the release tag with the version and file hashes
on PyPI. Record the publish run and check the attestations for the uploaded
wheel and source distribution.
[Veridian on PyPI](https://pypi.org/project/veridian-ai/) · [PyPI provenance](https://docs.pypi.org/using-pypi/package-security/provenance/)

## Permit API migration

- Pass a `VerificationSnapshotV1` to `ExecutionPermitV1.issue()`. Use the same
  snapshot and verifier manifests that produced the decision.
- Configure `SqlitePermitStore(clock=...)` and `TrustedExecutor(state_provider=...)`
  at the trusted host boundary. Pass only `signed_permit` and `semantics` to
  `execute()`. For direct store redemption, provide a trusted `state_provider`
  and let the configured clock determine redemption time.
- Implement deadline handling at the destination before declaring
  `enforces_permit_window = True` on a dispatch adapter. Use the request's
  `not_before` and `expires_at` values. Local adapters can call
  `request.require_open(clock)` under the same guard that starts the effect.
- Accept both `ExecutionOutcome` and `UnresolvedExecution` from the executor.
  Unresolved intents and provisional receipts remain eligible for read-only
  lookup. A terminal receipt retains the signed provisional predecessor.
- Opening a permit store upgrades schemas 1 through 3 to schema 4. Back up a
  quiesced store, migrate the workers together, and reconcile any effects
  committed after the backup before restoring it.
- The decision algebra returns HOLD for an empty clause set. Bind each new
  decision to the exact verification snapshot digest.
