## Release evidence

Complete this record for the exact commit proposed for the GitHub release.

### Candidate

| Item | Evidence |
| --- | --- |
| Version and tag | |
| Full commit SHA | |
| Release owner and approval | |
| Pull request and CI runs | |
| Python, OPA, and TLC versions | |

### Verification

- [ ] Ruff lint, formatting, and strict mypy passed.
- [ ] Full pytest run and coverage gate passed. Record passed, skipped, expected
  failures, and coverage.
- [ ] Protocol vectors, OPA checks, the model and its five mutations, and the
  crash matrix passed. Record exactly what each run covered.
- [ ] Dependency audit and final threat review completed. Link the reviewed
  dependency inventory and any remaining findings.
- [ ] Independent clean-install walkthrough completed. Record platform,
  elapsed time, and failures.
- [ ] Protected-path checks passed for tracked files and release archives.

### Artifact and publication evidence

| Artifact | Version | SHA-256 | Publish attestation |
| --- | --- | --- | --- |
| Wheel | | | |
| Source distribution | | | |

- [ ] Twine validation and wheel-install smoke passed.
- [ ] GitHub release tag matches the version and commit approved by the maintainer.
- [ ] Trusted Publishing job succeeded and PyPI reports the approved version and files.

### Claim-to-test mapping

| Release claim | Test, benchmark, or CI evidence |
| --- | --- |
| | |

Link [migration notes](../RELEASING.md#permit-api-migration) and list any release
limitations that affect users.
