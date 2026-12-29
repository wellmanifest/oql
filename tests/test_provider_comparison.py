# SPDX-License-Identifier: Apache-2.0
"""Unit tests for operations/provider_comparison.py (Atlas r6.54)."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OPS_DIR = ROOT / "operations"
if str(OPS_DIR) not in sys.path:
    sys.path.insert(0, str(OPS_DIR))

from provider_comparison import (  # noqa: E402
    PROVIDER_COMPARISON_SCHEMA,
    compare_providers,
    compute_delivery_delay,
)

NOW = "2026-12-29T12:00:00Z"
FRESH = "2026-12-28T12:00:00Z"
STALE = "2026-10-01T12:00:00Z"


def _provider(
    pid: str,
    *,
    p50: float | None = 300.0,
    p90: float | None = 600.0,
    sample_n: int = 12,
    measured_at: str = FRESH,
    price: str | None = "200.00",
    currency: str = "PLN",
    unit: str = "job",
    confidence: str = "verified",
    quality: float | None = 0.85,
    quality_n: int = 12,
    confirmed: bool = True,
    lead_days: int | None = 4,
    on_time_rate: float | None = 0.92,
    events: list[dict] | None = None,
    plan: str = "basic",
) -> dict:
    contact_metrics: dict = {
        "p50_seconds": p50,
        "p90_seconds": p90,
        "sample_n": sample_n,
        "measured_at": measured_at,
    }
    if events is not None:
        contact_metrics = {"events": events, "measured_at": measured_at}
    return {
        "provider_id": pid,
        "plan": plan,
        "declared_response_seconds": 300,
        "contact_metrics": contact_metrics,
        "acceptance_metrics": {
            "p50_seconds": 3600.0,
            "p90_seconds": 7200.0,
            "sample_n": sample_n,
            "measured_at": measured_at,
        },
        "delivery": {"lead_days": lead_days, "on_time_rate": on_time_rate},
        "price": {
            "amount": price,
            "currency": currency,
            "unit": unit,
            "tax_mode": "net",
            "confidence": confidence,
        },
        "quality": {
            "verified_criteria_score": quality,
            "sample_n": quality_n,
            "confirmed_evidence": confirmed,
        },
    }


def _query(sort_by: str = "lowest_comparable_price", tier: str = "basic", **extra) -> dict:
    q = {
        "sort_by": sort_by,
        "tier": tier,
        "now": NOW,
        "currency": "PLN",
        "unit": "job",
        "contact_initiated_by": "client",
        "contact_consent_granted": False,
        "window_days": 30,
        "min_sample_n": 10,
    }
    q.update(extra)
    return q


class ProviderComparisonTests(unittest.TestCase):
    def test_auto_ack_and_reply_later_excluded_from_substantive_contact(self) -> None:
        events = [
            {"kind": "auto_ack", "seconds": 1},
            {"kind": "reply_later", "seconds": 5},
            {"kind": "missed_call"},
        ] + [{"kind": "substantive_reply", "seconds": 300} for _ in range(10)]
        p = _provider("p-events", events=events, lead_days=14, on_time_rate=0.6)
        res = compare_providers(query=_query(), providers=[p])
        card = res["providers"][0]
        self.assertEqual(card["response_status"], "MEASURED")
        self.assertEqual(card["response_p50_seconds"], 300.0)
        self.assertEqual(card["response_sample_n"], 10)
        self.assertEqual(card["no_response_count"], 1)
        self.assertEqual(card["acceptance_p50_seconds"], 3600.0)
        self.assertEqual(card["delivery_lead_days"], 14)

    def test_insufficient_sample_and_stale_data_return_unknown(self) -> None:
        low_n = _provider("low-n", sample_n=9, quality_n=5)
        stale = _provider("stale", measured_at=STALE)
        res = compare_providers(query=_query(), providers=[low_n, stale])
        by_id = {c["provider_id"]: c for c in res["providers"]}
        self.assertEqual(by_id["low-n"]["response_status"], "UNKNOWN")
        self.assertIsNone(by_id["low-n"]["response_p50_seconds"])
        self.assertEqual(by_id["low-n"]["response_sample_n"], 9)
        self.assertEqual(by_id["low-n"]["quality_status"], "UNKNOWN")
        self.assertEqual(by_id["stale"]["response_status"], "UNKNOWN")
        self.assertEqual(by_id["stale"]["response_measured_at"], STALE)

    def test_three_sorts_unknown_last_and_synthetic_price_vs_quality_scenario(self) -> None:
        cheap_limited = _provider("p-100", p50=3600.0, price="100.00", quality=0.45, plan="pro")
        verified_500 = _provider("p-500", p50=300.0, price="500.00", quality=0.96, plan="basic")
        slow_24h = _provider("p-24h", p50=86400.0, price="300.00", quality=0.70, currency="EUR")
        no_resp = _provider(
            "p-noresp",
            events=[{"kind": "no_response"}, {"kind": "reply_later", "seconds": 10}],
            price=None,
            confidence="unknown",
            quality=None,
            confirmed=False,
        )
        missing = _provider("p-missing", sample_n=0, price=None, confidence="unknown", quality=None, quality_n=0)

        items = [missing, no_resp, slow_24h, verified_500, cheap_limited]
        by_resp = compare_providers(query=_query("fastest_response"), providers=items)
        self.assertEqual(
            [c["provider_id"] for c in by_resp["providers"]],
            ["p-500", "p-100", "p-24h", "p-missing", "p-noresp"],
        )

        by_price = compare_providers(query=_query("lowest_comparable_price"), providers=items)
        # p-24h uses EUR so it is non-comparable (UNKNOWN) against PLN query and sorted last.
        self.assertEqual(by_price["providers"][0]["provider_id"], "p-100")
        self.assertEqual(by_price["providers"][1]["provider_id"], "p-500")
        self.assertEqual(by_price["providers"][2]["price_status"], "UNKNOWN")

        by_qual = compare_providers(query=_query("highest_documented_quality"), providers=items)
        self.assertEqual(
            [c["provider_id"] for c in by_qual["providers"][:3]],
            ["p-500", "p-24h", "p-100"],
        )
        self.assertEqual(by_qual["schema"], PROVIDER_COMPARISON_SCHEMA)
        self.assertIs(by_qual["authority"], False)
        self.assertIs(by_qual["auto_contact"], False)
        self.assertIs(by_qual["execution_allowed"], False)
        self.assertEqual(by_qual["production_gate"], "HOLD")

    def test_basic_vs_pro_keeps_identical_order_without_paid_boost(self) -> None:
        items = [
            _provider("a", p50=600.0, price="400.00", quality=0.90, plan="basic"),
            _provider("b", p50=300.0, price="150.00", quality=0.60, plan="pro"),
        ]
        basic = compare_providers(query=_query("highest_documented_quality", tier="basic"), providers=items)
        pro = compare_providers(query=_query("highest_documented_quality", tier="pro"), providers=items)
        self.assertEqual(
            [c["provider_id"] for c in basic["providers"]],
            [c["provider_id"] for c in pro["providers"]],
        )
        self.assertIs(basic["paid_boost_applied"], False)
        self.assertIs(pro["paid_boost_applied"], False)
        self.assertTrue(basic["tier_limitations"])
        self.assertEqual(pro["tier_limitations"], [])
        self.assertNotIn("response_p90_seconds", basic["providers"][0])
        self.assertIn("response_p90_seconds", pro["providers"][0])

    def test_unsolicited_contact_rejected_fail_closed(self) -> None:
        with self.assertRaisesRegex(ValueError, "UNSOLICITED_CONTACT_FORBIDDEN"):
            compare_providers(
                query=_query(contact_initiated_by="automated_campaign", contact_consent_granted=False),
                providers=[_provider("a")],
            )

    def test_delivery_delay_exact_20_percent_revision_and_invalid_denominator(self) -> None:
        # 2 days late on a 10-day window = 20.0%
        d = compute_delivery_delay(
            "2026-12-01T00:00:00Z",
            "2026-12-11T00:00:00Z",
            "2026-12-13T00:00:00Z",
            now="2026-12-14T00:00:00Z",
            revised_due="2026-12-15T00:00:00Z",
        )
        self.assertEqual(d["delay_percent"], 20.0)
        self.assertIs(d["delivered"], True)
        self.assertIs(d["baseline_preserved"], True)
        self.assertEqual(d["agreed_due"], "2026-12-11T00:00:00Z")
        self.assertEqual(d["revised_due"], "2026-12-15T00:00:00Z")

        # Open overdue delivery does not claim completion
        open_late = compute_delivery_delay(
            "2026-12-01T00:00:00Z",
            "2026-12-11T00:00:00Z",
            None,
            now="2026-12-13T00:00:00Z",
        )
        self.assertIs(open_late["delivered"], False)
        self.assertIs(open_late["overdue_open"], True)
        self.assertEqual(open_late["delay_percent"], 20.0)

        # Zero denominator never divides by zero or fakes 0%
        bad = compute_delivery_delay(
            "2026-12-10T00:00:00Z",
            "2026-12-10T00:00:00Z",
            "2026-12-12T00:00:00Z",
            now="2026-12-12T00:00:00Z",
        )
        self.assertIsNone(bad["delay_percent"])
        self.assertIs(bad["delay_denominator_invalid"], True)


if __name__ == "__main__":
    unittest.main()
