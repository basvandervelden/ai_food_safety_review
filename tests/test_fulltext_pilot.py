import unittest
from unittest.mock import patch
from agent.fulltext_pilot import run, select_records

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
        ok = {"status": "ok", "format": "xml", "sections": {"Methods": "not for export"}}
        unavailable = {"status": "unavailable"}
        with patch("agent.fulltext_pilot.sources.fetch_openalex", side_effect=[ok, unavailable]), \
             patch("agent.fulltext_pilot.sources.fetch_europe_pmc", side_effect=[ok, ok]), \
             patch("agent.fulltext_pilot.sources.usable_sections", return_value={"methods": True, "results": True}):
            result = run(records, {}, ("openalex", "europe_pmc"))
        self.assertEqual(result["by_route"]["europe_pmc"]["methods_and_results_n"], 2)
        self.assertEqual(result["by_route"]["europe_pmc"]["additional_usable_n"], 1)
        self.assertEqual(result["usable_across_routes_n"], 2)
        self.assertNotIn("not for export", str(result))
