"""Meaning is supplied by a named reviewer; code enforces provenance and limits."""
import copy
import html
import unittest

from portable_memory.errors import ValidationError
from portable_memory.model import digest, record_digest
from portable_memory.recipients import (EXPORT_CONTENT_CHARS, PROVENANCE_SUFFIX, build_giga_export, build_giga_preview,
    giga_consolidation_template, giga_projection_quality_template, giga_projection_template,
    parse_giga_export, _save_payload, _validate_consolidation)
from portable_memory.common_profile import common_result, create_common
from test_common_profile import COORDINATOR, confirmed, memory_of, record, reviewed
import test_recipients as recipients_fixture
from test_recipients import attest, fact
from scripts.synthetic_fixture_audit import synthetic_review


class GigaConsolidationTests(unittest.TestCase):
    def fixture(self, count=1):
        return recipients_fixture.RecipientExportTests().projection(count)

    def merge(self, projection, indexes):
        entries = projection["entries"]
        output = copy.deepcopy(entries[indexes[0]])
        output["source_record_ids"] = [rid for index in indexes for rid in entries[index]["source_record_ids"]]
        output["source_record_hashes"] = {rid: value for index in indexes for rid, value in entries[index]["source_record_hashes"].items()}
        projection["entries"] = [entry for index, entry in enumerate(entries) if index not in indexes] + [output]
        return output

    def equivalent_fixture(self, extra_excluded=False):
        source = confirmed(memory_of(record("concise-a", "Предпочитает краткие ответы"),
                                     record("concise-b", "Просит отвечать лаконично"),
                                     *[record("other-" + str(i), "Независимый факт " + str(i)) for i in range(6)]))
        if extra_excluded:
            source["records"].extend(confirmed(memory_of(record("private", "User-excluded fictional material")), "exclude")["records"])
        groups = [{"id": "equivalent-style", "relation": "equivalent", "record_ids": ["concise-a", "concise-b"],
                   "canonical_id": "concise-a", "note": "Fictional reviewer: synonymous facts, same subject, scope and conditions."}]
        groups += [{"id": "independent-" + str(i), "relation": "compatible", "record_ids": ["other-" + str(i)],
                    "canonical_id": None, "note": "Fictional independent fact."} for i in range(6)]
        checked = synthetic_review(source, semantic_groups=groups)
        memory, review = checked["memory"], checked["review"]
        projection = giga_projection_template(memory, review)
        projection["metadata"]["subject"] = "Fictional user"
        for i, entry in enumerate(projection["entries"]):
            entry.update(disposition="ready", reason="Fictional confirmed fact.",
                         record=fact("fact-" + str(i), content="Вымышленное правило " + str(i)))
        return memory, review, attest(projection)

    def test_common_equivalent_alias_survives_template_consolidation_and_preview(self):
        memory, review, projection = self.equivalent_fixture()
        self.assertEqual({"concise-b": "concise-a"}, memory["metadata"]["common_profile"]["aliases"])
        self.assertEqual(8, len(memory["records"]))
        self.assertEqual(7, len(projection["entries"]))
        group = next(entry for entry in projection["entries"] if "concise-a" in entry["source_record_ids"])
        self.assertEqual(["concise-a", "concise-b"], group["source_record_ids"])
        records = {r["id"]: r for r in memory["records"]}
        self.assertEqual({rid: record_digest(records[rid]) for rid in ("concise-a", "concise-b")}, group["source_record_hashes"])
        preview = build_giga_preview(memory, review, projection)
        self.assertEqual(8, preview["consolidation"]["source_records_before"])
        self.assertEqual(7, preview["consolidation"]["canonical_records_before"])
        self.assertEqual(7, preview["consolidation"]["projected_facts_after"])
        self.assertEqual(1, preview["consolidation"]["alias_source_count"])
        self.assertIn("Исходных записей: 8", preview["markdown"])
        self.assertEqual(7, len(parse_giga_export(build_giga_export(memory, review, projection)["markdown"])["records"]))
        self.assertEqual(group["source_record_hashes"], next(item for item in preview["ready"] if item["name"] == group["record"]["name"])["source_record_hashes"])

    def test_alias_cannot_be_omitted_detached_or_bind_stale_hash(self):
        memory, review, projection = self.equivalent_fixture()
        for scenario in ("omit-alias", "alias-only", "stale-hash"):
            changed = copy.deepcopy(projection)
            entry = next(item for item in changed["entries"] if "concise-b" in item["source_record_ids"])
            if scenario == "stale-hash":
                entry["source_record_hashes"]["concise-b"] = "0" * 64
                error = "Stale projection record binding"
            else:
                removed = "concise-b" if scenario == "omit-alias" else "concise-a"
                entry["source_record_ids"].remove(removed)
                entry["source_record_hashes"].pop(removed)
                error = "canonical record and every alias together"
            with self.subTest(scenario=scenario), self.assertRaisesRegex(ValidationError, error):
                build_giga_preview(memory, review, attest(changed))

    def test_alias_provenance_does_not_restore_excluded_material_or_accept_stale_review(self):
        memory, review, projection = self.equivalent_fixture(extra_excluded=True)
        before = digest(memory)
        preview = build_giga_preview(memory, review, projection)
        self.assertEqual(1, preview["excluded_by_user_count"])
        self.assertEqual(8, preview["consolidation"]["source_records_before"])
        self.assertNotIn("private", {rid for entry in projection["entries"] for rid in entry["source_record_ids"]})
        self.assertEqual(before, digest(memory))
        stale = copy.deepcopy(review)
        stale["semantic"]["groups"][0]["note"] = "Changed after quality verification"
        with self.assertRaisesRegex(ValidationError, "stale"):
            build_giga_preview(memory, stale, projection)

    def test_consolidation_precedes_category_capacity_and_keeps_all_source_bindings(self):
        memory, review, projection = self.fixture(21)
        before = digest(memory)
        for entry in projection["entries"]:
            entry["record"]["memory_type"] = "user"
        merged = self.merge(projection, [0, 1])
        merged["record"]["content"] = "Пользователь применяет согласованные правила 0 и 1 в работе."
        result = build_giga_export(memory, review, attest(projection))
        report = result["report"]
        self.assertEqual(20, report["ready_counts"]["user"])
        self.assertTrue(all(item["disposition"] == "ready" for item in report["items"]))
        self.assertEqual(21, report["consolidation"]["source_records_before"])
        self.assertEqual(20, report["consolidation"]["projected_facts_after"])
        self.assertEqual(1, report["consolidation"]["consolidated_groups"])
        self.assertEqual({"rule-0", "rule-1"}, set(merged["source_record_ids"]))
        self.assertEqual(before, digest(memory))

    def test_pending_stale_and_changed_consolidation_fail_closed(self):
        memory, review, projection = self.fixture()
        projection["consolidation"] = giga_consolidation_template(projection)
        projection["quality"] = giga_projection_quality_template(projection)
        projection["quality"].update(decision="supported", note="Fictional check", reviewer={"kind": "human", "label": "Fixture"})
        with self.assertRaisesRegex(ValidationError, "Review synonymous"):
            build_giga_export(memory, review, projection)
        attest(projection)
        projection["entries"][0]["record"]["content"] += " Additional condition."
        projection["quality"] = {**giga_projection_quality_template(projection), "decision": "supported", "note": "Fixture", "reviewer": {"kind": "human", "label": "Fixture"}}
        with self.assertRaisesRegex(ValidationError, "Consolidation review is missing or stale"):
            build_giga_export(memory, review, projection)
        attest(projection)
        projection["consolidation"]["groups"][0]["note"] = "Changed after QA"
        with self.assertRaisesRegex(ValidationError, "quality check is missing or stale"):
            build_giga_export(memory, review, projection)

    def test_source_coverage_and_exact_duplicate_output_cannot_be_hidden(self):
        memory, review, projection = self.fixture(2)
        projection["entries"][1]["record"]["content"] = projection["entries"][0]["record"]["content"]
        with self.assertRaisesRegex(ValidationError, "Identical ready facts"):
            build_giga_export(memory, review, attest(projection))
        self.merge(projection, [0, 1])
        projection["entries"][0]["source_record_hashes"].pop("rule-1")
        with self.assertRaisesRegex(ValidationError, "Stale projection record binding"):
            build_giga_export(memory, review, attest(projection))

    def test_literal_source_duplicates_need_common_output_but_distinct_dates_stay_distinct(self):
        memory, review, projection = self.fixture(2)
        sources = {item["id"]: copy.deepcopy(item) for item in memory["records"]}
        sources["rule-1"]["value"] = sources["rule-0"]["value"]
        with self.assertRaisesRegex(ValidationError, "Identical source facts"):
            _validate_consolidation(projection, sources, review)
        sources["rule-0"]["sources"][0]["observed_at"] = "2025-01"
        sources["rule-1"]["sources"][0]["observed_at"] = "2026-01"
        self.assertEqual(2, _validate_consolidation(projection, sources, review)["projected_facts_after"])

    def test_distinct_project_scopes_cannot_be_merged(self):
        source = confirmed(memory_of(record("a", "Project A", scope="project:a"), record("b", "Project B", scope="project:b")))
        checked = common_result(reviewed(create_common(COORDINATOR, previous=source), predicates={"a": "a", "b": "b"}))
        memory, review = checked["memory"], checked["review"]
        projection = giga_projection_template(memory, review)
        projection["metadata"]["subject"] = "Fictional user"
        for i, entry in enumerate(projection["entries"]):
            entry.update(disposition="ready", reason="Fictional", record=fact(str(i)))
        self.merge(projection, [0, 1])
        with self.assertRaisesRegex(ValidationError, "different project or personal scopes"):
            build_giga_export(memory, review, attest(projection))

    def test_profile_rule_preference_normalization_requires_explicit_reason(self):
        records = [record("a", "Предпочитает краткие ответы"), record("b", "Просит отвечать кратко")]
        records[1]["kind"] = "rule"
        checked = common_result(reviewed(create_common(COORDINATOR, previous=confirmed(memory_of(*records))), predicates={"a": "a", "b": "b"}))
        memory, review = checked["memory"], checked["review"]
        projection = giga_projection_template(memory, review)
        projection["metadata"]["subject"] = "Fictional user"
        for i, entry in enumerate(projection["entries"]):
            entry.update(disposition="ready", reason="Fictional", record=fact(str(i)))
        self.merge(projection, [0, 1])
        attest(projection)
        with self.assertRaisesRegex(ValidationError, "explicit target-kind normalization"):
            build_giga_export(memory, review, projection)
        projection["consolidation"]["groups"][0]["kind_normalization"] = {
            "source_kinds": ["preference", "rule"], "memory_type": "feedback",
            "rationale": "Fictional reviewer: both describe the same short-reply preference, same user and scope."}
        projection["quality"] = {**giga_projection_quality_template(projection), "decision": "supported",
                                 "note": "Fictional QA", "reviewer": {"kind": "human", "label": "Fixture"}}
        result = build_giga_export(memory, review, projection)
        self.assertEqual(1, result["report"]["ready_counts"]["feedback"])

    def test_500_native_and_200_index_boundaries_and_date_overhead(self):
        memory, review, projection = self.fixture()
        target = projection["entries"][0]["record"]
        target.update(content="я" * EXPORT_CONTENT_CHARS, description="я" * 200)
        result = build_giga_export(memory, review, attest(projection))
        self.assertEqual(500, len(_save_payload(parse_giga_export(result["markdown"])["records"][0])["content"]))
        self.assertEqual(464, EXPORT_CONTENT_CHARS)
        self.assertEqual(500, len(target["content"] + PROVENANCE_SUFFIX + "\n"))
        for field, value in (("content", "я" * (EXPORT_CONTENT_CHARS + 1)), ("description", "я" * 201), ("observed_at", "2026-11")):
            changed = copy.deepcopy(projection)
            changed["entries"][0]["record"][field] = value
            result = build_giga_export(memory, review, attest(changed))
            self.assertEqual([], parse_giga_export(result["markdown"])["records"])
            self.assertEqual("reserve", result["report"]["items"][0]["disposition"])
            self.assertIn(value, html.unescape(result["markdown"]))
        dated = copy.deepcopy(target)
        dated["observed_at"] = "2026-11"
        dated["content"] = "я" * (EXPORT_CONTENT_CHARS - len("\nДата сведения: 2026-11."))
        self.assertEqual(500, len(_save_payload(dated)["content"]))

    def test_knowledge_limit_is_conditional_and_does_not_enable_procedure_import(self):
        memory, review, projection = self.fixture()
        report = build_giga_export(memory, review, projection)["report"]
        self.assertEqual(1000, report["budgets"]["verified_knowledge_chars"])
        self.assertFalse(report["budgets"]["knowledge_automatic_import"])
        projection["entries"][0]["record"]["memory_type"] = "knowledge"
        with self.assertRaisesRegex(ValidationError, "never knowledge"):
            build_giga_export(memory, review, attest(projection))


if __name__ == "__main__":
    unittest.main()
