# OQL-SCHEMA — Schema validation error

Emitted by `operations/conformance.py` during read-only OQL rollout review validation.

## Cause

Input document fails Draft 2020-12 validation against `schemas/rollout-review.schema.json`.

## Remediation

Fix the field/type/format reported at `finding.path` and re-run `python3 operations/conformance.py <document>`.
