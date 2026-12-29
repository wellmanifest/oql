"""Tests for read-only OQL offer-query qualification profile (Atlas r6.49)."""
from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "operations"))

import offer_query as oq


def _query(**overrides: Any) -> dict[str, Any]:
    doc: dict[str, Any] = {
        "schema": oq.QUERY_SCHEMA,
        "query_id": "kitchen-query-01",
        "declaration": {
            "dialect": oq.SUPPORTED_DIALECT,
            "grammar_version": oq.SUPPORTED_GRAMMAR_VERSION,
            "supported_subset": oq.SUPPORTED_SUBSET,
            "compiler_revision": "git:1a137c6",
            "transport_contract": "offline-json-v1",
        },
        "effect": "query",
        "evaluated_at": "2027-01-04T12:00:00Z",
        "filters": {
            "service_type": "kitchen_install",
            "area": "PL-MAZ",
            "time_window": {
                "start": "2027-01-05T07:00:00Z",
                "end": "2027-01-15T16:00:00Z",
                "mode": "within",
            },
            "max_cost": "12000",
            "currency": "PLN",
            "min_quality": "80",
            "required_capabilities": ["cnc", "install"],
            "exclude_stale_quotes": True,
            "require_confirmed_availability": True,
        },
        "sort_by": "quality_then_cost",
        "execution_authority": False,
        "auto_book": False,
    }
    doc.update(overrides)
    return doc


def _cand(cid: str, **overrides: Any) -> dict[str, Any]:
    item: dict[str, Any] = {
        "id": cid,
        "service_type": "kitchen_install",
        "area": "PL-MAZ",
        "provider_ref": f"synthetic:{cid}",
        "window": {"start": "2027-01-06T08:00:00Z", "end": "2027-01-08T16:00:00Z"},
        "cost": "10000",
        "currency": "PLN",
        "quality_score": "90",
        "capabilities": ["cnc", "install", "design"],
        "availability_status": "CONFIRMED",
        "quote_expires_at": "2027-01-10T12:00:00Z",
    }
    item.update(overrides)
    return item


def _rules(result: dict[str, Any]) -> set[str]:
    return {item["rule"] for item in result["findings"]}


class OfferQueryTests(unittest.TestCase):
    def test_happy_path_filtering_and_sort_modes(self) -> None:
        cands = [
            _cand("offer-a", cost="11000", quality_score="95"),
            _cand("offer-b", cost="9000", quality_score="90"),
            _cand("offer-c", cost="8000", quality_score="90"),
            _cand("offer-exp", cost="7000", quality_score="99", quote_expires_at="2027-01-04T12:00:00Z"),
        ]
        res = oq.qualify_offers(_query(sort_by="quality_then_cost"), cands)
        self.assertTrue(res["valid"], res["findings"])
        self.assertEqual(res["authority"], "none")
        self.assertFalse(res["execution_authority"])
        self.assertFalse(res["auto_book"])
        self.assertFalse(res["device_effects"])
        self.assertEqual([m["id"] for m in res["matched"]], ["offer-a", "offer-c", "offer-b"])
        self.assertEqual([e["id"] for e in res["excluded"]], ["offer-exp"])
        self.assertEqual(res["unknown"], [])

        res_cost = oq.qualify_offers(_query(sort_by="cost_asc"), cands)
        self.assertEqual([m["id"] for m in res_cost["matched"]], ["offer-c", "offer-b", "offer-a"])

        res_qual = oq.qualify_offers(_query(sort_by="quality_desc"), cands)
        self.assertEqual([m["id"] for m in res_qual["matched"]], ["offer-a", "offer-c", "offer-b"])

        # Contains mode: candidate window must cover entire requested window.
        q_contains = _query()
        q_contains["filters"]["time_window"] = {
            "start": "2027-01-06T09:00:00Z",
            "end": "2027-01-08T12:00:00Z",
            "mode": "contains",
        }
        res_contains = oq.qualify_offers(
            q_contains,
            [
                _cand("cover"),
                _cand("short", window={"start": "2027-01-06T10:00:00Z", "end": "2027-01-08T12:00:00Z"}),
            ],
        )
        self.assertEqual([m["id"] for m in res_contains["matched"]], ["cover"])
        self.assertEqual(res_contains["excluded"][0]["reasons"], ["time_window_mismatch"])

    def test_oql_001_rejects_foreign_dialects_versions_and_subsets(self) -> None:
        for bad_dialect in ("sql", "doql", "testql", "hardware-json", "oql-config"):
            with self.subTest(dialect=bad_dialect):
                q = _query()
                q["declaration"]["dialect"] = bad_dialect
                res = oq.qualify_offers(q, [_cand("c1")])
                self.assertFalse(res["valid"])
                self.assertIn("OQL-001", _rules(res))

        q_ver = _query()
        q_ver["declaration"]["grammar_version"] = "2.0.0"
        self.assertIn("OQL-001", _rules(oq.qualify_offers(q_ver, [_cand("c1")])))

        q_sub = _query()
        q_sub["declaration"]["supported_subset"] = "mutate-offers"
        self.assertIn("OQL-001", _rules(oq.qualify_offers(q_sub, [_cand("c1")])))

    def test_oql_010_rejects_non_query_effects_and_authority(self) -> None:
        for overrides in (
            {"effect": "configure"},
            {"effect": "actuate"},
            {"execution_authority": True},
            {"auto_book": True},
        ):
            with self.subTest(overrides=overrides):
                res = oq.qualify_offers(_query(**overrides), [_cand("c1")])
                self.assertFalse(res["valid"])
                self.assertIn("OQL-010", _rules(res))

    def test_oql_008_rejects_secrets_in_query_and_candidates(self) -> None:
        q_secret = _query(apiToken="ghp_" + "a" * 36)
        self.assertIn("OQL-008", _rules(oq.qualify_offers(q_secret, [_cand("c1")])))

        c_secret = _cand("c1", provider_ref="leak sk-" + "a" * 20)
        self.assertIn("OQL-008", _rules(oq.qualify_offers(_query(), [c_secret])))

    def test_oql_002_duplicate_id_and_oql_004_invalid_shapes(self) -> None:
        dup_res = oq.qualify_offers(_query(), [_cand("dup"), _cand("dup")])
        self.assertFalse(dup_res["valid"])
        self.assertIn("OQL-002", _rules(dup_res))

        q_bad_tw = _query()
        q_bad_tw["filters"]["time_window"]["start"] = "2027-01-20T00:00:00Z"
        self.assertIn("OQL-004", _rules(oq.qualify_offers(q_bad_tw, [_cand("c1")])))

        q_bad_dec = _query()
        q_bad_dec["filters"]["max_cost"] = "not-a-number"
        self.assertIn("OQL-004", _rules(oq.qualify_offers(q_bad_dec, [_cand("c1")])))

        q_extra = _query(unexpected=True)
        self.assertIn("OQL-004", _rules(oq.qualify_offers(q_extra, [_cand("c1")])))

    def test_oql_021_missing_values_stay_unknown_never_zero(self) -> None:
        cases = (
            ("no-cost", {"cost": None}, "missing_cost"),
            ("no-curr", {"currency": None}, "missing_currency"),
            ("no-qual", {"quality_score": None}, "missing_quality"),
            ("no-win", {"window": None}, "missing_window"),
            ("no-exp", {"quote_expires_at": None}, "missing_quote_expiry"),
            ("unk-avail", {"availability_status": "UNKNOWN"}, "unknown_availability"),
        )
        for cid, overrides, expected_reason in cases:
            with self.subTest(cid=cid):
                res = oq.qualify_offers(_query(), [_cand(cid, **overrides)])
                self.assertTrue(res["valid"])
                self.assertEqual(res["matched"], [])
                self.assertEqual(res["excluded"], [])
                self.assertEqual(res["unknown"], [{"id": cid, "unknown_reasons": [expected_reason]}])

    def test_explicit_exclusions_never_silently_convert_currency(self) -> None:
        cases = (
            ("bad-type", {"service_type": "printing"}, "type_mismatch"),
            ("bad-area", {"area": "PL-MAL"}, "area_mismatch"),
            ("bad-curr", {"currency": "EUR"}, "currency_mismatch"),
            ("high-cost", {"cost": "12000.01"}, "cost_exceeded"),
            ("low-qual", {"quality_score": "79.9"}, "quality_below_min"),
            ("no-cap", {"capabilities": ["cnc"]}, "missing_capabilities"),
            ("out-win", {"window": {"start": "2027-01-01T08:00:00Z", "end": "2027-01-08T16:00:00Z"}}, "time_window_mismatch"),
            ("stale", {"quote_expires_at": "2027-01-04T11:59:59Z"}, "stale_quote"),
            ("est", {"availability_status": "ESTIMATED"}, "unconfirmed_availability"),
            ("prelim", {"availability_status": "PRELIMINARY"}, "unconfirmed_availability"),
        )
        for cid, overrides, expected_reason in cases:
            with self.subTest(cid=cid):
                res = oq.qualify_offers(_query(), [_cand(cid, **overrides)])
                self.assertTrue(res["valid"])
                self.assertEqual(res["matched"], [])
                self.assertEqual(res["unknown"], [])
                self.assertEqual(res["excluded"], [{"id": cid, "reasons": [expected_reason]}])

    def test_cli_pass_fail_and_duplicate_json_key_rejection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            q_path = base / "query.json"
            c_path = base / "candidates.json"
            bad_q = base / "bad-query.json"
            dup_path = base / "dup.json"

            q_path.write_text(json.dumps(_query()), encoding="utf-8")
            c_path.write_text(json.dumps([_cand("offer-1")]), encoding="utf-8")
            bad_q.write_text(json.dumps(_query(effect="actuate")), encoding="utf-8")
            dup_path.write_text('{"schema":"a","schema":"b"}', encoding="utf-8")

            out_ok = io.StringIO()
            with contextlib.redirect_stdout(out_ok):
                code_ok = oq.main(["--query", str(q_path), "--candidates", str(c_path)])
            self.assertEqual(code_ok, 0)
            self.assertEqual(json.loads(out_ok.getvalue())["matched"][0]["id"], "offer-1")

            out_bad = io.StringIO()
            with contextlib.redirect_stdout(out_bad):
                code_bad = oq.main(["--query", str(bad_q), "--candidates", str(c_path)])
            self.assertEqual(code_bad, 1)
            self.assertIn("OQL-010", out_bad.getvalue())

            out_dup = io.StringIO()
            with contextlib.redirect_stdout(out_dup):
                code_dup = oq.main(["--query", str(dup_path), "--candidates", str(c_path)])
            self.assertEqual(code_dup, 1)
            self.assertIn("duplicate JSON key", out_dup.getvalue())


if __name__ == "__main__":
    unittest.main()
