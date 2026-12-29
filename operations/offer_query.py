"""Read-only OQL offer-query qualification profile (Atlas r6.49)."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

_OPS_DIR = str(Path(__file__).resolve().parent)
if _OPS_DIR not in sys.path:
    sys.path.insert(0, _OPS_DIR)

from conformance import date_time, load

QUERY_SCHEMA = "wellmanifest.oql/offer-query/v1alpha1"
RESULT_SCHEMA = "wellmanifest.oql/offer-query-result/v1alpha1"
SUPPORTED_DIALECT = "oql-offer-query-ast"
SUPPORTED_GRAMMAR_VERSION = "1.0.0"
SUPPORTED_SUBSET = "read-only-offer-filter"

AVAILABILITY_STATES = frozenset({"ESTIMATED", "PRELIMINARY", "CONFIRMED", "EXECUTED", "UNKNOWN"})
CONFIRMED_STATES = frozenset({"CONFIRMED", "EXECUTED"})
SORT_MODES = frozenset({"quality_then_cost", "cost_asc", "quality_desc"})
TIME_MODES = frozenset({"within", "contains"})

QUERY_FIELDS = frozenset(
    {
        "schema",
        "query_id",
        "declaration",
        "effect",
        "evaluated_at",
        "filters",
        "sort_by",
        "execution_authority",
        "auto_book",
    }
)
DECLARATION_FIELDS = frozenset(
    {
        "dialect",
        "grammar_version",
        "supported_subset",
        "compiler_revision",
        "transport_contract",
    }
)
FILTER_FIELDS = frozenset(
    {
        "service_type",
        "area",
        "time_window",
        "max_cost",
        "currency",
        "min_quality",
        "required_capabilities",
        "exclude_stale_quotes",
        "require_confirmed_availability",
    }
)
TIME_WINDOW_FIELDS = frozenset({"start", "end", "mode"})
CANDIDATE_WINDOW_FIELDS = frozenset({"start", "end"})
CANDIDATE_FIELDS = frozenset(
    {
        "id",
        "service_type",
        "area",
        "provider_ref",
        "window",
        "cost",
        "currency",
        "quality_score",
        "capabilities",
        "availability_status",
        "quote_expires_at",
    }
)

DENIED_KEY_MARKERS = frozenset(
    {"password", "secret", "token", "apikey", "authorization", "cookie"}
)
SECRET_VALUE_RE = re.compile(
    r"(?:ghp_[A-Za-z0-9]{10,}|github_pat_[A-Za-z0-9_]{10,}|sk-[A-Za-z0-9_-]{12,}"
    r"|AKIA[0-9A-Z]{16}|Bearer\s+[A-Za-z0-9._\-]{8,}"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----)"
)
_CURRENCY_RE = re.compile(r"[A-Z]{3}")
_ID_RE = re.compile(r"[a-z0-9][a-z0-9._:-]{0,127}")


def _canonical_sha256(value: Any) -> str:
    raw = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )
    return "sha256:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _parse_ts(value: Any) -> datetime | None:
    if not isinstance(value, str) or not date_time(value):
        return None
    return datetime.fromisoformat(value)


def _parse_decimal(value: Any) -> Decimal | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        dec = Decimal(value)
    except InvalidOperation:
        return None
    if not dec.is_finite() or dec < 0:
        return None
    return dec


def _is_non_empty_str(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _scan_secrets(value: Any, path: str, findings: list[dict[str, str]]) -> None:
    if isinstance(value, dict):
        for key, nested in value.items():
            norm = re.sub(r"[^a-z0-9]", "", str(key).lower())
            cur_path = f"{path}/{key}"
            if any(marker in norm for marker in DENIED_KEY_MARKERS):
                findings.append(
                    {"rule": "OQL-008", "path": cur_path, "message": f"secret-bearing key: {key}"}
                )
            _scan_secrets(nested, cur_path, findings)
    elif isinstance(value, list):
        for idx, item in enumerate(value):
            _scan_secrets(item, f"{path}/{idx}", findings)
    elif isinstance(value, str) and SECRET_VALUE_RE.search(value):
        findings.append(
            {"rule": "OQL-008", "path": path, "message": "credential-like value is forbidden"}
        )


def _fail(findings: list[dict[str, str]], rule: str, message: str, path: str = "") -> None:
    item = {"rule": rule, "message": message}
    if path:
        item["path"] = path
    findings.append(item)


def _check_closed(
    value: Any,
    expected: frozenset[str],
    path: str,
    findings: list[dict[str, str]],
) -> bool:
    if not isinstance(value, dict):
        _fail(findings, "OQL-004", "must be an object", path)
        return False
    actual = set(value)
    missing = sorted(expected - actual)
    unknown = sorted(actual - expected)
    if missing:
        _fail(findings, "OQL-004", f"missing fields: {', '.join(missing)}", path)
    if unknown:
        _fail(findings, "OQL-004", f"unknown fields: {', '.join(unknown)}", path)
    return not missing and not unknown


def _empty_invalid_result(findings: list[dict[str, str]]) -> dict[str, Any]:
    return {
        "schema": RESULT_SCHEMA,
        "valid": False,
        "query_id": None,
        "query_sha256": None,
        "declaration": None,
        "authority": "none",
        "execution_authority": False,
        "auto_book": False,
        "device_effects": False,
        "matched": [],
        "unknown": [],
        "excluded": [],
        "findings": findings,
    }


def _validate_query(query: Any, findings: list[dict[str, str]]) -> dict[str, Any] | None:
    _scan_secrets(query, "/query", findings)
    if not _check_closed(query, QUERY_FIELDS, "/query", findings):
        return None
    if query["schema"] != QUERY_SCHEMA:
        _fail(findings, "OQL-001", f"unsupported query schema: {query['schema']!r}", "/query/schema")
    if not isinstance(query["query_id"], str) or not _ID_RE.fullmatch(query["query_id"]):
        _fail(findings, "OQL-004", "invalid query_id", "/query/query_id")

    decl = query["declaration"]
    if _check_closed(decl, DECLARATION_FIELDS, "/query/declaration", findings):
        if decl["dialect"] != SUPPORTED_DIALECT:
            _fail(
                findings,
                "OQL-001",
                f"unsupported dialect: {decl['dialect']!r}",
                "/query/declaration/dialect",
            )
        if decl["grammar_version"] != SUPPORTED_GRAMMAR_VERSION:
            _fail(
                findings,
                "OQL-001",
                f"unsupported grammar_version: {decl['grammar_version']!r}",
                "/query/declaration/grammar_version",
            )
        if decl["supported_subset"] != SUPPORTED_SUBSET:
            _fail(
                findings,
                "OQL-001",
                f"unsupported subset: {decl['supported_subset']!r}",
                "/query/declaration/supported_subset",
            )
        for field in ("compiler_revision", "transport_contract"):
            if not _is_non_empty_str(decl[field]):
                _fail(findings, "OQL-001", f"{field} must be non-empty", f"/query/declaration/{field}")

    if query["effect"] != "query":
        _fail(findings, "OQL-010", "only read-only effect='query' is allowed", "/query/effect")
    if query["execution_authority"] is not False:
        _fail(
            findings,
            "OQL-010",
            "execution_authority must be false",
            "/query/execution_authority",
        )
    if query["auto_book"] is not False:
        _fail(findings, "OQL-010", "auto_book must be false", "/query/auto_book")

    evaluated_at = _parse_ts(query["evaluated_at"])
    if evaluated_at is None:
        _fail(findings, "OQL-004", "evaluated_at must be RFC3339 with timezone", "/query/evaluated_at")
    if query["sort_by"] not in SORT_MODES:
        _fail(findings, "OQL-004", f"unsupported sort_by: {query['sort_by']!r}", "/query/sort_by")

    flt = query["filters"]
    if not _check_closed(flt, FILTER_FIELDS, "/query/filters", findings):
        return None
    for opt_str in ("service_type", "area"):
        if flt[opt_str] is not None and not _is_non_empty_str(flt[opt_str]):
            _fail(
                findings,
                "OQL-004",
                f"{opt_str} must be non-empty string or null",
                f"/query/filters/{opt_str}",
            )
    tw_parsed: tuple[datetime, datetime, str] | None = None
    if flt["time_window"] is not None:
        tw = flt["time_window"]
        if _check_closed(tw, TIME_WINDOW_FIELDS, "/query/filters/time_window", findings):
            tw_start = _parse_ts(tw["start"])
            tw_end = _parse_ts(tw["end"])
            if tw_start is None or tw_end is None or tw_start >= tw_end:
                _fail(
                    findings,
                    "OQL-004",
                    "time_window requires RFC3339 start < end",
                    "/query/filters/time_window",
                )
            elif tw["mode"] not in TIME_MODES:
                _fail(
                    findings,
                    "OQL-004",
                    f"unsupported time_window mode: {tw['mode']!r}",
                    "/query/filters/time_window/mode",
                )
            else:
                tw_parsed = (tw_start, tw_end, tw["mode"])

    max_cost: Decimal | None = None
    if flt["max_cost"] is not None:
        max_cost = _parse_decimal(flt["max_cost"])
        if max_cost is None:
            _fail(
                findings,
                "OQL-004",
                "max_cost must be finite non-negative decimal string or null",
                "/query/filters/max_cost",
            )
    currency = flt["currency"]
    if currency is not None and (not isinstance(currency, str) or not _CURRENCY_RE.fullmatch(currency)):
        _fail(
            findings,
            "OQL-004",
            "currency must be 3 uppercase ISO letters or null",
            "/query/filters/currency",
        )
    min_quality: Decimal | None = None
    if flt["min_quality"] is not None:
        min_quality = _parse_decimal(flt["min_quality"])
        if min_quality is None or min_quality > Decimal(100):
            _fail(
                findings,
                "OQL-004",
                "min_quality must be decimal string in 0..100 or null",
                "/query/filters/min_quality",
            )
    req_caps = flt["required_capabilities"]
    if not isinstance(req_caps, list) or not all(_is_non_empty_str(c) for c in req_caps):
        _fail(
            findings,
            "OQL-004",
            "required_capabilities must be a list of non-empty strings",
            "/query/filters/required_capabilities",
        )
    for flag in ("exclude_stale_quotes", "require_confirmed_availability"):
        if type(flt[flag]) is not bool:
            _fail(findings, "OQL-004", f"{flag} must be boolean", f"/query/filters/{flag}")

    return {
        "evaluated_at": evaluated_at,
        "time_window": tw_parsed,
        "max_cost": max_cost,
        "min_quality": min_quality,
    }


def _validate_candidates(
    candidates: Any, findings: list[dict[str, str]]
) -> list[dict[str, Any]]:
    _scan_secrets(candidates, "/candidates", findings)
    if not isinstance(candidates, list):
        _fail(findings, "OQL-004", "candidates must be a list", "/candidates")
        return []
    seen_ids: set[str] = set()
    parsed: list[dict[str, Any]] = []
    for idx, cand in enumerate(candidates):
        path = f"/candidates/{idx}"
        if not _check_closed(cand, CANDIDATE_FIELDS, path, findings):
            continue
        cid = cand["id"]
        if not isinstance(cid, str) or not _ID_RE.fullmatch(cid):
            _fail(findings, "OQL-004", "invalid candidate id", f"{path}/id")
            continue
        if cid in seen_ids:
            _fail(findings, "OQL-002", f"duplicate candidate id: {cid}", f"{path}/id")
            continue
        seen_ids.add(cid)
        for field in ("service_type", "area", "provider_ref"):
            if not _is_non_empty_str(cand[field]):
                _fail(findings, "OQL-004", f"{field} must be non-empty", f"{path}/{field}")

        window_parsed: tuple[datetime, datetime] | None = None
        if cand["window"] is not None:
            win = cand["window"]
            if _check_closed(win, CANDIDATE_WINDOW_FIELDS, f"{path}/window", findings):
                w_start = _parse_ts(win["start"])
                w_end = _parse_ts(win["end"])
                if w_start is None or w_end is None or w_start >= w_end:
                    _fail(findings, "OQL-004", "window requires RFC3339 start < end", f"{path}/window")
                else:
                    window_parsed = (w_start, w_end)

        cost_val: Decimal | None = None
        if cand["cost"] is not None:
            cost_val = _parse_decimal(cand["cost"])
            if cost_val is None:
                _fail(
                    findings,
                    "OQL-004",
                    "cost must be finite non-negative decimal string or null",
                    f"{path}/cost",
                )
        curr = cand["currency"]
        if curr is not None and (not isinstance(curr, str) or not _CURRENCY_RE.fullmatch(curr)):
            _fail(findings, "OQL-004", "currency must be 3 uppercase letters or null", f"{path}/currency")
        qual_val: Decimal | None = None
        if cand["quality_score"] is not None:
            qual_val = _parse_decimal(cand["quality_score"])
            if qual_val is None or qual_val > Decimal(100):
                _fail(
                    findings,
                    "OQL-004",
                    "quality_score must be decimal string in 0..100 or null",
                    f"{path}/quality_score",
                )
        caps = cand["capabilities"]
        if not isinstance(caps, list) or not all(_is_non_empty_str(c) for c in caps):
            _fail(findings, "OQL-004", "capabilities must be list of non-empty strings", f"{path}/capabilities")
        if cand["availability_status"] not in AVAILABILITY_STATES:
            _fail(
                findings,
                "OQL-004",
                f"invalid availability_status: {cand['availability_status']!r}",
                f"{path}/availability_status",
            )
        exp_parsed: datetime | None = None
        if cand["quote_expires_at"] is not None:
            exp_parsed = _parse_ts(cand["quote_expires_at"])
            if exp_parsed is None:
                _fail(
                    findings,
                    "OQL-004",
                    "quote_expires_at must be RFC3339 with timezone or null",
                    f"{path}/quote_expires_at",
                )
        parsed.append(
            {
                "raw": cand,
                "window": window_parsed,
                "cost": cost_val,
                "quality": qual_val,
                "quote_expires_at": exp_parsed,
            }
        )
    return parsed


def _sort_key(entry: dict[str, Any], sort_by: str) -> tuple[Any, ...]:
    cost = entry["cost"]
    quality = entry["quality"]
    cid = entry["raw"]["id"]
    cost_part = (cost is None, Decimal(0) if cost is None else cost)
    qual_part = (quality is None, Decimal(0) if quality is None else -quality)
    if sort_by == "cost_asc":
        return (*cost_part, *qual_part, cid)
    return (*qual_part, *cost_part, cid)


def qualify_offers(query: Any, candidates: Any) -> dict[str, Any]:
    """Deterministically qualify offer candidates against a read-only OQL query AST."""
    findings: list[dict[str, str]] = []
    q_meta = _validate_query(query, findings)
    c_entries = _validate_candidates(candidates, findings)
    if findings or q_meta is None:
        return _empty_invalid_result(findings)

    flt = query["filters"]
    evaluated_at: datetime = q_meta["evaluated_at"]
    tw_spec = q_meta["time_window"]
    max_cost: Decimal | None = q_meta["max_cost"]
    min_quality: Decimal | None = q_meta["min_quality"]
    req_caps = frozenset(flt["required_capabilities"])

    matched_entries: list[dict[str, Any]] = []
    unknown: list[dict[str, Any]] = []
    excluded: list[dict[str, Any]] = []

    for entry in c_entries:
        cand = entry["raw"]
        excl_reasons: list[str] = []
        unk_reasons: list[str] = []

        if flt["service_type"] is not None and cand["service_type"] != flt["service_type"]:
            excl_reasons.append("type_mismatch")
        if flt["area"] is not None and cand["area"] != flt["area"]:
            excl_reasons.append("area_mismatch")
        if flt["currency"] is not None:
            if cand["currency"] is None:
                unk_reasons.append("missing_currency")
            elif cand["currency"] != flt["currency"]:
                excl_reasons.append("currency_mismatch")
        if max_cost is not None:
            if entry["cost"] is None:
                unk_reasons.append("missing_cost")
            elif entry["cost"] > max_cost:
                excl_reasons.append("cost_exceeded")
        if min_quality is not None:
            if entry["quality"] is None:
                unk_reasons.append("missing_quality")
            elif entry["quality"] < min_quality:
                excl_reasons.append("quality_below_min")
        if req_caps and not req_caps.issubset(cand["capabilities"]):
            excl_reasons.append("missing_capabilities")
        if tw_spec is not None:
            tw_start, tw_end, mode = tw_spec
            if entry["window"] is None:
                unk_reasons.append("missing_window")
            else:
                w_start, w_end = entry["window"]
                ok = (
                    (tw_start <= w_start and w_end <= tw_end)
                    if mode == "within"
                    else (w_start <= tw_start and tw_end <= w_end)
                )
                if not ok:
                    excl_reasons.append("time_window_mismatch")
        if flt["exclude_stale_quotes"]:
            if entry["quote_expires_at"] is None:
                unk_reasons.append("missing_quote_expiry")
            elif entry["quote_expires_at"] <= evaluated_at:
                excl_reasons.append("stale_quote")
        if flt["require_confirmed_availability"]:
            avail = cand["availability_status"]
            if avail == "UNKNOWN":
                unk_reasons.append("unknown_availability")
            elif avail not in CONFIRMED_STATES:
                excl_reasons.append("unconfirmed_availability")

        if excl_reasons:
            excluded.append({"id": cand["id"], "reasons": excl_reasons})
        elif unk_reasons:
            unknown.append({"id": cand["id"], "unknown_reasons": unk_reasons})
        else:
            matched_entries.append(entry)

    matched_entries.sort(key=lambda item: _sort_key(item, query["sort_by"]))
    matched = [
        {
            "id": item["raw"]["id"],
            "provider_ref": item["raw"]["provider_ref"],
            "cost": item["raw"]["cost"],
            "currency": item["raw"]["currency"],
            "quality_score": item["raw"]["quality_score"],
            "availability_status": item["raw"]["availability_status"],
        }
        for item in matched_entries
    ]
    return {
        "schema": RESULT_SCHEMA,
        "valid": True,
        "query_id": query["query_id"],
        "query_sha256": _canonical_sha256(query),
        "declaration": dict(query["declaration"]),
        "authority": "none",
        "execution_authority": False,
        "auto_book": False,
        "device_effects": False,
        "matched": matched,
        "unknown": unknown,
        "excluded": excluded,
        "findings": [],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--query", type=Path, required=True)
    parser.add_argument("--candidates", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        query = load(args.query)
        candidates = load(args.candidates)
    except (OSError, UnicodeDecodeError, ValueError, RecursionError) as error:
        result = _empty_invalid_result([{"rule": "OQL-INPUT", "message": str(error)}])
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 1
    result = qualify_offers(query, candidates)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if result["valid"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
