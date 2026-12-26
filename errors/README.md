# Error Catalog — wellmanifest/oql

Consumer error catalog required by `wellmanifest/logs` for `wellmanifest/oql`.

## Emitted Conformance Finding Codes

All codes below are emitted in `findings[*].rule` by `operations/conformance.py`.

| Code | Runbook | Topic |
| --- | --- | --- |
| `OQL-SCHEMA` | [`OQL-SCHEMA.md`](OQL-SCHEMA.md) | Schema validation error |
| `OQL-INPUT` | [`OQL-INPUT.md`](OQL-INPUT.md) | Input loading error |
| `OQL-002` | [`OQL-002.md`](OQL-002.md) | authority |
| `OQL-003` | [`OQL-003.md`](OQL-003.md) | composition |
| `OQL-005` | [`OQL-005.md`](OQL-005.md) | catalog |
| `OQL-006` | [`OQL-006.md`](OQL-006.md) | revision |
| `OQL-009` | [`OQL-009.md`](OQL-009.md) | addressing |
| `OQL-010` | [`OQL-010.md`](OQL-010.md) | effects |
| `OQL-012` | [`OQL-012.md`](OQL-012.md) | idempotency |
| `OQL-013` | [`OQL-013.md`](OQL-013.md) | state |
| `OQL-014` | [`OQL-014.md`](OQL-014.md) | readback |
| `OQL-016` | [`OQL-016.md`](OQL-016.md) | network |
| `OQL-017` | [`OQL-017.md`](OQL-017.md) | firmware |
| `OQL-018` | [`OQL-018.md`](OQL-018.md) | firmware-activation |
| `OQL-019` | [`OQL-019.md`](OQL-019.md) | fleet |
| `OQL-024` | [`OQL-024.md`](OQL-024.md) | tests |

## Runbook Registration Rule

Every new `findings[*].rule` code emitted by `operations/conformance.py` must be registered above with a matching `errors/{CODE}.md` runbook.
