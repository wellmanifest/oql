# OQL-INPUT — Input loading error

Emitted by `operations/conformance.py` during read-only OQL rollout review validation.

## Cause

Document cannot be opened, exceeds the 2 MiB limit, contains duplicate JSON keys, non-finite numbers, or invalid UTF-8/JSON.

## Remediation

Supply a valid UTF-8 JSON file <= 2 MiB with unique keys and finite numbers only.
