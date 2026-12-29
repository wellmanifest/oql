# SPDX-License-Identifier: Apache-2.0
"""Provider contact, response time, price, and quality comparison (Atlas r6.54).

Implements the read-only rules from ``FABLESS-PROVIDER-COMPARISON.md``:
- Distinguishes substantive contact from auto-ACK / ``reply_later`` / missed calls.
- Separates contact response time, acceptance time, and delivery lead time.
- Enforces minimum sample size and freshness (returning ``UNKNOWN`` when stale/insufficient).
- Enforces client-initiated or consented contact (no unsolicited outreach).
- Provides three stable sorts (``fastest_response``, ``lowest_comparable_price``,
  ``highest_documented_quality``) with ``UNKNOWN`` always last.
- Keeps Basic vs Pro ordering strictly identical (no paid rank boost).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

PROVIDER_COMPARISON_SCHEMA = "wellmanifest.oql/provider-comparison/v1alpha1"
DELIVERY_DELAY_SCHEMA = "wellmanifest.oql/delivery-delay/v1alpha1"
ALLOWED_SORTS = frozenset({
    "fastest_response",
    "lowest_comparable_price",
    "highest_documented_quality",
})
ALLOWED_TIERS = frozenset({"basic", "pro"})
ALLOWED_PRICE_CONFIDENCE = frozenset({"verified", "indicative", "unknown"})
NON_SUBSTANTIVE_EVENTS = frozenset({"auto_ack", "reply_later", "missed_call", "no_response"})


def _canonical_sha256(value: Any) -> str:
    raw = json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def _parse_utc(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.endswith("Z"):
        return None
    try:
        dt = datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError:
        return None
    if dt.tzinfo is None:
        return None
    return dt.astimezone(timezone.utc)


def _parse_decimal(value: Any) -> Decimal | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        dec = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    if not dec.is_finite() or dec < 0:
        return None
    return dec


def compute_delivery_delay(
    agreed_start: str,
    agreed_due: str,
    actual_delivery: str | None,
    *,
    now: str,
    revised_due: str | None = None,
) -> dict[str, Any]:
    """Compute delivery delay vs baseline agreed deadline without resetting lateness."""
    start_dt = _parse_utc(agreed_start)
    due_dt = _parse_utc(agreed_due)
    now_dt = _parse_utc(now)
    actual_dt = _parse_utc(actual_delivery) if actual_delivery is not None else None
    revised_dt = _parse_utc(revised_due) if revised_due is not None else None
    if start_dt is None or due_dt is None or now_dt is None:
        raise ValueError("INVALID_TIMESTAMP: agreed_start, agreed_due, and now must be RFC3339 UTC")
    if actual_delivery is not None and actual_dt is None:
        raise ValueError("INVALID_TIMESTAMP: actual_delivery must be RFC3339 UTC or None")
    if revised_due is not None and revised_dt is None:
        raise ValueError("INVALID_TIMESTAMP: revised_due must be RFC3339 UTC or None")

    end_ref = actual_dt if actual_dt is not None else now_dt
    delay_seconds = max(0.0, (end_ref - due_dt).total_seconds())
    agreed_duration = (due_dt - start_dt).total_seconds()
    if agreed_duration <= 0:
        delay_percent: float | None = None
        denom_invalid = True
    else:
        delay_percent = round((delay_seconds / agreed_duration) * 100.0, 4)
        denom_invalid = False

    return {
        "schema": DELIVERY_DELAY_SCHEMA,
        "agreed_start": agreed_start,
        "agreed_due": agreed_due,
        "revised_due": revised_due,
        "actual_delivery": actual_delivery,
        "delivered": actual_dt is not None,
        "overdue_open": actual_dt is None and now_dt > due_dt,
        "delay_seconds": delay_seconds,
        "delay_percent": delay_percent,
        "delay_denominator_invalid": denom_invalid,
        "baseline_preserved": True,
    }


def _evaluate_response(
    metrics: Mapping[str, Any] | None,
    *,
    now_dt: datetime,
    window_days: int,
    min_sample_n: int,
) -> dict[str, Any]:
    if not isinstance(metrics, Mapping):
        return {"status": "UNKNOWN", "p50_seconds": None, "p90_seconds": None, "sample_n": 0, "measured_at": None, "no_response_count": 0}

    # Count substantive replies separately from auto-ACK / reply_later / missed calls.
    events = metrics.get("events")
    no_response_count = int(metrics.get("no_response_count", 0) or 0)
    if isinstance(events, list):
        substantive_times: list[float] = []
        for ev in events:
            if not isinstance(ev, Mapping):
                continue
            kind = ev.get("kind")
            if kind in NON_SUBSTANTIVE_EVENTS:
                if kind in {"missed_call", "no_response"}:
                    no_response_count += 1
                continue
            if kind == "substantive_reply":
                secs = ev.get("seconds")
                if isinstance(secs, (int, float)) and not isinstance(secs, bool) and secs >= 0:
                    substantive_times.append(float(secs))
        if substantive_times:
            ordered = sorted(substantive_times)
            sample_n = len(ordered)
            mid = sample_n // 2
            p50 = ordered[mid] if sample_n % 2 == 1 else (ordered[mid - 1] + ordered[mid]) / 2.0
            p90 = ordered[min(sample_n - 1, int((sample_n - 1) * 0.9))]
        else:
            sample_n = 0
            p50 = None
            p90 = None
    else:
        sample_n = metrics.get("sample_n", 0)
        p50 = metrics.get("p50_seconds")
        p90 = metrics.get("p90_seconds")
        if type(sample_n) is not int or sample_n < 0:
            sample_n = 0

    measured_at = metrics.get("measured_at")
    measured_dt = _parse_utc(measured_at)
    is_fresh = measured_dt is not None and (now_dt - measured_dt).total_seconds() <= window_days * 86400
    is_valid_p50 = isinstance(p50, (int, float)) and not isinstance(p50, bool) and p50 >= 0
    is_valid_p90 = isinstance(p90, (int, float)) and not isinstance(p90, bool) and p90 >= 0

    if sample_n < min_sample_n or not is_fresh or not is_valid_p50:
        return {
            "status": "UNKNOWN",
            "reason": "insufficient_sample" if sample_n < min_sample_n else ("stale_measurement" if not is_fresh else "missing_latency"),
            "p50_seconds": None,
            "p90_seconds": None,
            "sample_n": sample_n,
            "measured_at": measured_at,
            "no_response_count": no_response_count,
        }
    return {
        "status": "MEASURED",
        "reason": None,
        "p50_seconds": float(p50),
        "p90_seconds": float(p90) if is_valid_p90 else float(p50),
        "sample_n": sample_n,
        "measured_at": measured_at,
        "no_response_count": no_response_count,
    }


def _evaluate_price(price: Mapping[str, Any] | None, *, currency: str | None, unit: str | None) -> dict[str, Any]:
    if not isinstance(price, Mapping):
        return {"status": "UNKNOWN", "amount": None, "currency": None, "unit": None, "tax_mode": None, "confidence": "unknown"}
    conf = price.get("confidence", "unknown")
    if conf not in ALLOWED_PRICE_CONFIDENCE:
        conf = "unknown"
    amount = _parse_decimal(price.get("amount"))
    p_cur = price.get("currency")
    p_unit = price.get("unit")
    comparable = (
        amount is not None
        and conf != "unknown"
        and (currency is None or p_cur == currency)
        and (unit is None or p_unit == unit)
    )
    if not comparable:
        return {
            "status": "UNKNOWN",
            "amount": None,
            "currency": p_cur,
            "unit": p_unit,
            "tax_mode": price.get("tax_mode"),
            "confidence": conf,
        }
    return {
        "status": "COMPARABLE",
        "amount": str(amount),
        "currency": p_cur,
        "unit": p_unit,
        "tax_mode": price.get("tax_mode"),
        "confidence": conf,
    }


def _evaluate_quality(quality: Mapping[str, Any] | None, *, min_sample_n: int) -> dict[str, Any]:
    if not isinstance(quality, Mapping):
        return {"status": "UNKNOWN", "score": None, "sample_n": 0, "confirmed_evidence": False}
    score = _parse_decimal(quality.get("verified_criteria_score"))
    sample_n = quality.get("sample_n", 0)
    confirmed = quality.get("confirmed_evidence") is True
    if score is None or type(sample_n) is not int or sample_n < min_sample_n or not confirmed:
        return {
            "status": "UNKNOWN",
            "score": None,
            "sample_n": sample_n if type(sample_n) is int else 0,
            "confirmed_evidence": confirmed,
        }
    return {
        "status": "VERIFIED",
        "score": float(score),
        "sample_n": sample_n,
        "confirmed_evidence": True,
    }


def compare_providers(
    *,
    query: Mapping[str, Any],
    providers: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Compare candidate providers strictly across response, price, and quality."""
    if not isinstance(query, Mapping):
        raise ValueError("INVALID_QUERY: expected mapping")
    sort_by = query.get("sort_by", "lowest_comparable_price")
    if sort_by not in ALLOWED_SORTS:
        raise ValueError(f"INVALID_SORT: {sort_by!r}")
    tier = query.get("tier", "basic")
    if tier not in ALLOWED_TIERS:
        raise ValueError(f"INVALID_TIER: {tier!r}")

    initiated_by = query.get("contact_initiated_by")
    consent_granted = query.get("contact_consent_granted") is True
    if initiated_by != "client" and not consent_granted:
        raise ValueError("UNSOLICITED_CONTACT_FORBIDDEN: requires client initiation or explicit consent")

    now_raw = query.get("now")
    now_dt = _parse_utc(now_raw)
    if now_dt is None:
        raise ValueError("INVALID_TIMESTAMP: query.now must be RFC3339 UTC")
    window_days = query.get("window_days", 30)
    min_sample_n = query.get("min_sample_n", 10)
    if type(window_days) is not int or window_days < 1:
        raise ValueError("INVALID_WINDOW_DAYS")
    if type(min_sample_n) is not int or min_sample_n < 1:
        raise ValueError("INVALID_MIN_SAMPLE_N")

    req_currency = query.get("currency")
    req_unit = query.get("unit")
    max_price = _parse_decimal(query.get("max_price")) if query.get("max_price") is not None else None
    max_resp = query.get("max_response_seconds")
    min_qual = query.get("min_quality_score")

    cards: list[dict[str, Any]] = []
    filtered_out: list[dict[str, str]] = []

    for raw in providers:
        if not isinstance(raw, Mapping) or not isinstance(raw.get("provider_id"), str) or not raw["provider_id"].strip():
            raise ValueError("INVALID_PROVIDER: missing provider_id")
        pid = raw["provider_id"].strip()
        resp = _evaluate_response(raw.get("contact_metrics"), now_dt=now_dt, window_days=window_days, min_sample_n=min_sample_n)
        acc = _evaluate_response(raw.get("acceptance_metrics"), now_dt=now_dt, window_days=window_days, min_sample_n=min_sample_n)
        price = _evaluate_price(raw.get("price"), currency=req_currency, unit=req_unit)
        quality = _evaluate_quality(raw.get("quality"), min_sample_n=min_sample_n)
        delivery_raw = raw.get("delivery") if isinstance(raw.get("delivery"), Mapping) else {}

        if max_price is not None and price["status"] == "COMPARABLE" and Decimal(price["amount"]) > max_price:
            filtered_out.append({"provider_id": pid, "reason": "exceeds_max_price"})
            continue
        if max_resp is not None and resp["status"] == "MEASURED" and resp["p50_seconds"] > float(max_resp):
            filtered_out.append({"provider_id": pid, "reason": "exceeds_max_response_seconds"})
            continue
        if min_qual is not None and quality["status"] == "VERIFIED" and quality["score"] < float(min_qual):
            filtered_out.append({"provider_id": pid, "reason": "below_min_quality_score"})
            continue

        # Sort keys ALWAYS place UNKNOWN last and NEVER use paid plan / tier.
        resp_key = (0, resp["p50_seconds"]) if resp["status"] == "MEASURED" else (1, 0.0)
        price_key = (0, Decimal(price["amount"])) if price["status"] == "COMPARABLE" else (1, Decimal(0))
        qual_key = (0, -quality["score"]) if quality["status"] == "VERIFIED" else (1, 0.0)

        card: dict[str, Any] = {
            "provider_id": pid,
            "response_status": resp["status"],
            "response_p50_seconds": resp["p50_seconds"],
            "response_sample_n": resp["sample_n"],
            "response_measured_at": resp["measured_at"],
            "no_response_count": resp["no_response_count"],
            "acceptance_status": acc["status"],
            "acceptance_p50_seconds": acc["p50_seconds"],
            "delivery_lead_days": delivery_raw.get("lead_days"),
            "on_time_rate": delivery_raw.get("on_time_rate"),
            "price_status": price["status"],
            "price_amount": price["amount"],
            "price_currency": price["currency"],
            "price_unit": price["unit"],
            "price_confidence": price["confidence"],
            "quality_status": quality["status"],
            "quality_score": quality["score"],
            "quality_sample_n": quality["sample_n"],
            "declared_response_seconds": raw.get("declared_response_seconds"),
            "paid_boost_applied": False,
            "_sort_keys": (resp_key, price_key, qual_key),
        }
        if tier == "pro":
            card["response_p90_seconds"] = resp["p90_seconds"]
            card["acceptance_p90_seconds"] = acc["p90_seconds"]
            card["sla_history_available"] = True
        cards.append(card)

    def _key_fn(item: dict[str, Any]) -> tuple[Any, ...]:
        resp_k, price_k, qual_k = item["_sort_keys"]
        if sort_by == "fastest_response":
            return (resp_k, qual_k, price_k, item["provider_id"])
        if sort_by == "highest_documented_quality":
            return (qual_k, resp_k, price_k, item["provider_id"])
        return (price_k, qual_k, resp_k, item["provider_id"])

    cards.sort(key=_key_fn)
    public_cards = [{k: v for k, v in card.items() if k != "_sort_keys"} for card in cards]

    body = {
        "schema": PROVIDER_COMPARISON_SCHEMA,
        "sort_by": sort_by,
        "tier": tier,
        "tier_limitations": (
            ["detailed_p90_and_sla_history_omitted"] if tier == "basic" else []
        ),
        "paid_boost_applied": False,
        "contact_initiated_by": initiated_by,
        "providers": public_cards,
        "filtered_out": filtered_out,
    }
    return {
        **body,
        "comparison_digest": _canonical_sha256(body),
        "authority": False,
        "auto_contact": False,
        "execution_allowed": False,
        "production_gate": "HOLD",
    }
