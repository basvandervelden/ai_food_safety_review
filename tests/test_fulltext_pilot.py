import unittest
from io import BytesIO
import json
from unittest.mock import patch
from agent.fulltext_pilot import free_openalex_budget, run, select_records

class PilotTest(unittest.TestCase):
    def test_select_deduplicates_and_excludes_baseline(self):
        raw = {"papers": [
            {"doi": "10.1/A", "source_group": "automated_candidate"},
            {"doi": "10.1/a", "source_group": "automated_candidate"},
            {"doi": "10.1/b", "source_group": "original_review"},
            {"doi": "10.1/c", "source_group": "automated_candidate"},
        ]}
        self.assertEqual(select_records(raw, 2, 1), select_records(raw, 2, 1))
        self.assertEqual({row["doi"] for row in select_records(raw, 2, 1)}, {"10.1/A", "10.1/c"})
        with self.assertRaises(ValueError):
            select_records(raw, 3, 1)

    def test_report_counts_increment_without_persisting_text(self):
        records = [{"doi": "10.1/a"}, {"doi": "10.1/b"}]
        ok = {"status": "ok", "format": "xml", "discovered": True, "processing_allowed": True, "sections": {"Methods": "not for export"}}
        unavailable = {"status": "unavailable"}
        with patch("agent.fulltext_pilot.sources.fetch_openalex", side_effect=[ok, unavailable]), \
             patch("agent.fulltext_pilot.sources.fetch_europe_pmc", side_effect=[ok, ok]), \
             patch("agent.fulltext_pilot.sources.usable_sections", return_value={"methods": True, "results": True}):
            result = run(records, {}, ("openalex", "europe_pmc"))
        self.assertEqual(result["by_route"]["europe_pmc"]["methods_and_results_n"], 2)
        self.assertEqual(result["by_route"]["europe_pmc"]["additional_usable_n"], 1)
        self.assertEqual(result["usable_across_routes_n"], 2)
        self.assertEqual(result["body_retrieved_across_routes_n"], 2)
        self.assertEqual(result["by_route"]["europe_pmc"]["processing_allowed_n"], 2)
        self.assertNotIn("not for export", str(result))

    def test_budget_fails_closed_for_prepaid_unverified_or_low_balance(self):
        def rates(**kwargs):
            defaults = {
                "endpoint_costs_usd": {"content": 0.01}, "prepaid_balance_usd": 0,
                "daily_budget_usd": 1, "daily_remaining_usd": 0.72,
            }
            return BytesIO(json.dumps({"rate_limit": {**defaults, **kwargs}}).encode())

        with patch("agent.fulltext_pilot.urlopen", return_value=rates()):
            self.assertTrue(free_openalex_budget("example_key", 20))
        for case in ({"prepaid_balance_usd": 2}, {"daily_remaining_usd": 0.25},
                     {"endpoint_costs_usd": {}}, {"daily_budget_usd": 5}):
            with patch("agent.fulltext_pilot.urlopen", return_value=rates(**case)):
                self.assertFalse(free_openalex_budget("example_key", 20))
