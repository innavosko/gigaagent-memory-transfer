import copy
import io
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from portable_memory.assets_review import scan_bytes
from portable_memory.errors import ValidationError
from portable_memory.model import confirm, review_template
from portable_memory.package import export_package, load_json, read_package
from portable_memory.selection import apply_selection, selection_template, validate_selection
from scripts.synthetic_fixture_audit import synthetic_review

ROOT = Path(__file__).resolve().parents[1]


class SelectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.assets = self.root / "assets"
        self.assets.mkdir()
        self.memory = load_json(ROOT / "examples/profile.json")

    def plan(self, scope, *, assets=None):
        # Scripted evidence over authored fictional inputs, not a real review.
        plan = selection_template(self.memory, scope, assets=assets)
        plan.update(scope_evidence_ref="fixture-user-message-1", presented_evidence_ref="fixture-preview-2",
                    decision_evidence_ref="fixture-user-message-3")
        for row in plan["records"]:
            row.update(category=row["suggested_category"], classification_evidence_ref="fictional-source-reading")
            row["action"] = "include" if row["category"] in scope and row["id"] not in plan["excluded_ids"] else "omit"
            row["privacy"].update(status="checked_no_overlap", reviewer="scripted fictional checker", evidence_ref="fictional-second-pass")
        for row in plan["assets"]:
            row.update(category="works", action="include" if "works" in scope else "omit",
                       source_ids=["demo-1"], record_ids=[], selection_evidence_ref="fictional-user-selected-original")
            row["privacy"].update(status="checked_no_overlap", reviewer="scripted fictional checker", evidence_ref="fictional-file-read")
        return plan

    def test_template_is_not_consent_and_empty_scope_is_rejected(self):
        with self.assertRaises(ValidationError):
            apply_selection(self.memory, selection_template(self.memory, ["profile"]))
        with self.assertRaises(ValidationError):
            selection_template(self.memory, [])
        with self.assertRaises(ValidationError):
            selection_template(self.memory, ["profile", "profile"])

    def test_rules_only_really_filters_profile_and_originals(self):
        (self.assets / "project.md").write_text("Fictional selected project", encoding="utf-8")
        selected = apply_selection(self.memory, self.plan(["rules"], assets=self.assets), assets=self.assets)
        self.assertEqual(["rule-1"], [r["id"] for r in selected["memory"]["records"]])
        self.assertEqual({}, validate_selection(selected["memory"], selected["selection"], assets=self.assets))
        audited = synthetic_review(selected["memory"])
        out = self.root / "rules.zip"
        export_package(audited["memory"], out, assets=self.assets, review=audited["review"], selection=selected["selection"])
        package = read_package(out)
        self.assertNotIn("assets/project.md", package["files"])
        self.assertEqual(["rule-1"], [r["id"] for r in package["memory"]["records"]])
        self.assertNotIn(b"project.md", package["files"]["selection-report.json"])

    def test_semantic_category_is_explicit_not_taken_from_suggestion(self):
        plan = self.plan(["rules"])
        row = next(r for r in plan["records"] if r["id"] == "calendar-1")
        row.update(category="rules", action="include")
        selected = apply_selection(self.memory, plan)
        self.assertEqual({"rule-1", "calendar-1"}, {r["id"] for r in selected["memory"]["records"]})
        row["classification_evidence_ref"] = ""
        with self.assertRaises(ValidationError):
            apply_selection(self.memory, plan)

    def test_changed_file_or_record_invalidates_final_selection(self):
        path = self.assets / "work.md"
        path.write_text("Fictional useful work", encoding="utf-8")
        result = apply_selection(self.memory, self.plan(["works"], assets=self.assets), assets=self.assets)
        path.write_text("Changed work", encoding="utf-8")
        with self.assertRaisesRegex(ValidationError, "inventory changed"):
            validate_selection(result["memory"], result["selection"], assets=self.assets)
        path.write_text("Fictional useful work", encoding="utf-8")
        result["memory"]["records"][0]["value"] = "New meaning"
        with self.assertRaisesRegex(ValidationError, "record content changed"):
            validate_selection(result["memory"], result["selection"], assets=self.assets)

    def test_later_currency_confirmation_uses_common_review_without_invalidating_selection(self):
        result = apply_selection(self.memory, self.plan(["rules"]))
        decision = review_template(result["memory"])
        decision["decisions"][0]["decision"] = "active"
        confirmed = confirm(result["memory"], decision)
        self.assertEqual({}, validate_selection(confirmed, result["selection"]))

    def test_secret_prose_blocks_export_and_reports_no_secret_value(self):
        path = self.assets / "work.md"
        path.write_text("password = this-is-a-test-secret", encoding="utf-8")
        scan = scan_bytes("work.md", path.read_bytes())
        self.assertTrue(scan["findings"])
        self.assertNotIn("this-is-a-test-secret", str(scan))
        with self.assertRaisesRegex(ValidationError, "credential/payment"):
            apply_selection(self.memory, self.plan(["works"], assets=self.assets), assets=self.assets)

    def test_exclusion_does_not_return_in_another_record_or_raw_zip(self):
        decision = review_template(self.memory)
        decision["decisions"] = [x for x in decision["decisions"] if x["id"] == "old-1"]
        decision["decisions"][0]["decision"] = "exclude"
        self.memory = confirm(self.memory, decision)
        old = next(r for r in self.memory["records"] if r["id"] == "old-1")
        other = next(r for r in self.memory["records"] if r["id"] == "idea-1")
        other["value"] = "Duplicate source: " + old["value"]
        with self.assertRaisesRegex(ValidationError, "excluded content"):
            apply_selection(self.memory, self.plan(["works"]))
        other["value"] = "Fictional independent work"
        with zipfile.ZipFile(self.assets / "history.zip", "w") as z:
            z.writestr("conversation.md", old["value"])
        with self.assertRaisesRegex(ValidationError, "excluded content"):
            apply_selection(self.memory, self.plan(["works"], assets=self.assets), assets=self.assets)

    def test_opaque_file_needs_actual_external_read_evidence(self):
        (self.assets / "image.bin").write_bytes(b"\xff\x00\x01")
        plan = self.plan(["works"], assets=self.assets)
        with self.assertRaisesRegex(ValidationError, "actual external read"):
            apply_selection(self.memory, plan, assets=self.assets)
        plan["assets"][0]["privacy"]["external_read_evidence"] = {"assets/image.bin": "fictional-view-image-output-5-and-review-6"}
        selected = apply_selection(self.memory, plan, assets=self.assets)
        self.assertIn("assets/image.bin", validate_selection(selected["memory"], selected["selection"], assets=self.assets))
        self.assertTrue(selected["selection"]["scan"]["assets/image.bin"]["unchecked"])

    def test_omitted_secret_file_is_not_read_as_clean_or_copied(self):
        (self.assets / ".env").write_text("password = test-value", encoding="utf-8")
        plan = self.plan(["works"], assets=self.assets)
        plan["assets"][0]["action"] = "omit"
        selected = apply_selection(self.memory, plan, assets=self.assets)
        self.assertEqual({}, validate_selection(selected["memory"], selected["selection"], assets=self.assets))
        self.assertEqual("password = test-value", (self.assets / ".env").read_text(encoding="utf-8"))

    def test_source_review_cannot_ignore_one_exclusion(self):
        decision = review_template(self.memory)
        decision["decisions"] = [x for x in decision["decisions"] if x["id"] == "old-1"]
        decision["decisions"][0]["decision"] = "exclude"
        self.memory = confirm(self.memory, decision)
        plan = self.plan(["rules"])
        next(x for x in plan["records"] if x["id"] == "rule-1")["privacy"]["checked_exclusions"] = []
        with self.assertRaisesRegex(ValidationError, "all current exclusions"):
            apply_selection(self.memory, plan)

    def test_unknown_or_omitted_asset_provenance_is_rejected(self):
        (self.assets / "work.md").write_text("Fictional work", encoding="utf-8")
        plan = self.plan(["works"], assets=self.assets)
        plan["assets"][0]["source_ids"] = ["imaginary-account"]
        with self.assertRaisesRegex(ValidationError, "provenance"):
            apply_selection(self.memory, plan, assets=self.assets)
        plan["assets"][0]["source_ids"] = ["demo-1"]
        plan["assets"][0]["record_ids"] = ["rule-1"]
        with self.assertRaisesRegex(ValidationError, "omitted records"):
            apply_selection(self.memory, plan, assets=self.assets)

    def test_obsidian_optional_index_does_not_overwrite_record_named_index(self):
        self.memory["records"][0]["id"] = "INDEX"
        selected = apply_selection(self.memory, self.plan(["profile"]))
        reviewed = synthetic_review(selected["memory"])
        for enabled in (False, True):
            output = self.root / f"obsidian-{enabled}.zip"
            export_package(reviewed["memory"], output, review=reviewed["review"], selection=selected["selection"], prepare_obsidian=enabled)
            files = read_package(output)["files"]
            self.assertIn("wiki/INDEX.md", files)
            self.assertEqual(enabled, "wiki/_index.md" in files)
            self.assertEqual(enabled, "Obsidian.md" in files)
            if enabled:
                self.assertIn(b"(INDEX.md)", files["wiki/_index.md"])

    def test_malformed_archive_stays_unchecked_instead_of_clean(self):
        result = scan_bytes("bad.zip", b"PK\x03\x04not-zip")
        self.assertTrue(result["unchecked"])
        self.assertEqual([], result["inspected"])

    def test_nested_archives_share_one_expansion_budget(self):
        inner = io.BytesIO()
        with zipfile.ZipFile(inner, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("notes.txt", b"A" * 700)
        outer = io.BytesIO()
        with zipfile.ZipFile(outer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("one.zip", inner.getvalue())
            archive.writestr("two.zip", inner.getvalue())
        with patch("portable_memory.assets_review.ARCHIVE_LIMIT", 1200):
            result = scan_bytes("nested.zip", outer.getvalue())
        self.assertTrue(result["unchecked"])
        self.assertLess(len(result["inspected"]), 2)


if __name__ == "__main__":
    unittest.main()
