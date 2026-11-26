"""Fictional complete exporter runs, with explicit scripted review evidence."""
import copy
import tempfile
import unittest
import uuid
from pathlib import Path

from portable_memory.common_profile import common_result, create_common
from portable_memory.contributions import create_collection, export_contribution, receive_contribution
from portable_memory.errors import ValidationError
from portable_memory.migration import apply_migration_event, create_migration, journey_basis
from portable_memory.model import digest
from portable_memory.package import load_json, read_package
from portable_memory.recipients import build_giga_preview, giga_projection_template
from portable_memory.selection import apply_selection, selection_template
from portable_memory.source_coverage import source_coverage_template
from portable_memory.workflow import (build_overview, export_workflow, materialize_collection,
                                      overview_event, verify_user_delivery)
from test_common_profile import COORDINATOR, confirmed, memory_of, record, reviewed
from test_contributions import local_review
from test_guidance import source
from journey_fixtures import with_user_choices
from test_recipients import attest, fact

ROOT = Path(__file__).resolve().parents[1]
INSTRUCTION = ROOT / "skills/gigaagent-memory-transfer/assets/import-instruction.md"


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.raw = memory_of(record("preference", "Fictional user prefers concise, precise answers."))
        self.raw["records"].append({**record("work", "Fictional project delivered a useful report."), "kind": "project"})
        self.originals = self.root / "originals"
        self.originals.mkdir()
        (self.originals / "work.md").write_text("# Fictional project\nSelected exact original.\n", encoding="utf-8")
        self.participants = [{"actor": COORDINATOR, "role": "main", "expected_parts": ["own"]}]
        self.collection = create_collection(COORDINATOR, self.participants)
        self.add_packet(version=1)
        self.journey = create_migration(with_user_choices({"coordinator": COORDINATOR, "sources": [source()],
            "known_answers": {"scope": ["profile", "works"], "scope_version": 2,
                              "skill_packaging": "decline", "destination": {"kind": "chat", "label": "Current chat"},
                              "prepare_obsidian": True}}))
        self.source_coverage = source_coverage_template(self.journey, self.collection)
        self.source_coverage["sources"][0].update(status="received", evidence_ref="fictional:source-materials-read",
            bindings=[{"participant_id": COORDINATOR, "contribution_id": "own",
                       "source_ids": sorted({s["id"] for r in self.raw["records"] for s in r["sources"]}),
                       "evidence_ref": "fictional:verified-source-to-packet-provenance"}])
        staged = materialize_collection(self.collection, self.root / "staged")
        self.assets = Path(staged["assets"])
        aggregate = load_json(staged["memory"])
        plan = selection_template(aggregate, ["profile", "works"], assets=self.assets)
        plan.update(scope_evidence_ref="fictional-user-scope", presented_evidence_ref="fictional-show-selection",
                    decision_evidence_ref="fictional-keep-all-selected")
        for item in plan["records"]:
            item.update(category=item["suggested_category"], action="include", classification_evidence_ref="fictional-source-read")
            item["privacy"].update(status="checked_no_overlap", reviewer="Fictional reviewer", evidence_ref="fictional-privacy-read")
        for item in plan["assets"]:
            item.update(category="works", action="include", source_ids=[aggregate["records"][1]["sources"][0]["id"]],
                        record_ids=[aggregate["records"][1]["id"]], selection_evidence_ref="fictional-user-original-choice")
            item["privacy"].update(status="checked_no_overlap", reviewer="Fictional reviewer", evidence_ref="fictional-original-read")
        selected = apply_selection(aggregate, plan, assets=self.assets)
        self.selection = selected["selection"]
        checked = common_result(reviewed(create_common(COORDINATOR, previous=confirmed(selected["memory"])),
                                         predicates={r["id"]: r["id"] for r in selected["memory"]["records"]}))
        self.memory, self.review = checked["memory"], checked["review"]
        self.projection = giga_projection_template(self.memory, self.review)
        self.projection["metadata"]["subject"] = "Fictional workflow user"
        for entry in self.projection["entries"]:
            rid = entry["source_record_ids"][0]
            source_record = next(r for r in self.memory["records"] if r["id"] == rid)
            entry.update(disposition="ready", reason="Explicit fictional supported fact.", record=fact(rid, content=source_record["value"]))
        self.projection = attest(self.projection)
        self.preview = build_giga_preview(self.memory, self.review, self.projection)

    def add_packet(self, version):
        sources, check = local_review(self.raw, self.originals, ["work.md"])
        packet = self.root / f"part-{version}.zip"
        export_contribution(self.raw, packet, participant_id=COORDINATOR, contribution_id="own", version=version,
                            source_ids=sources, review=check, assets=self.originals, selected_assets=["work.md"])
        self.collection = receive_contribution(self.collection, packet, actor=COORDINATOR)

    def overview(self):
        return build_overview(self.memory, self.review, self.journey, self.selection, self.collection,
                              source_coverage=self.source_coverage, assets=self.assets, preview=self.preview)

    def accepted_overview(self):
        overview = self.overview()
        overview = overview_event(overview, {"type": "shown", "basis": overview["basis"],
            "markdown_sha256": digest(overview["markdown"]), "evidence_ref": "fictional-preview-shown"})
        return overview_event(overview, {"type": "continue", "basis": overview["basis"],
            "evidence_ref": "fictional-user-continue", "user_message": "Continue with this reviewed set."})

    def export(self, overview=None):
        return export_workflow(self.memory, self.review, self.journey, self.selection, self.collection,
            overview if overview is not None else self.accepted_overview(), output=self.root / "exported", instruction=INSTRUCTION,
            source_coverage=self.source_coverage, assets=self.assets, projection=self.projection, preview=self.preview)

    def event(self, kind, data):
        if kind == "answer":
            data = {**data, "user_text": "Fictional user explicitly changes " + data["key"] + " to " + str(data["value"]),
                    "user_evidence": "synthetic:changed-choice-message"}
        self.journey = apply_migration_event(self.journey, {"id": str(uuid.uuid4()), "actor": COORDINATOR,
            "type": kind, "data": data}, expected_revision=self.journey["revision"])

    def test_complete_source_selection_review_three_files_and_actual_delivery(self):
        result = self.export()
        self.assertEqual({"client-memory-export-full.zip", "client-memory-export.md", "import-instruction.md"},
                         {Path(p).name for p in result["user_delivery_files"]})
        self.assertTrue(result["shared_set_complete"])
        self.assertFalse(result["attachments_verified"])
        full = read_package(self.root / "exported/client-memory-export-full.zip")
        self.assertIn("wiki/_index.md", full["files"])
        original = next(raw for name, raw in full["files"].items() if name.startswith("assets/") and name.endswith("work.md"))
        self.assertEqual((self.originals / "work.md").read_bytes(), original)
        self.assertFalse(any(name.endswith("NEXT_STEPS.md") for name in full["files"]))
        receipt = copy.deepcopy(result["delivery_template"])
        with self.assertRaises(ValidationError):
            verify_user_delivery(result, receipt)
        for row in receipt["files"]:
            row.update(method="chat_attachment", locator="synthetic-attachment:" + Path(row["path"]).name, evidence_ref="fictional-tool-read-verification", accessible=True)
        self.assertFalse(verify_user_delivery(result, receipt)["native_memory_applied"])
        Path(receipt["files"][0]["path"]).write_bytes(b"changed after export")
        with self.assertRaisesRegex(ValidationError, "changed"):
            verify_user_delivery(result, receipt)

    def test_generated_overview_does_not_count_as_shown_or_user_continuation(self):
        with self.assertRaisesRegex(ValidationError, "not shown"):
            self.export(self.overview())
        self.assertFalse((self.root / "exported").exists())
        overview = self.overview()
        with self.assertRaisesRegex(ValidationError, "first"):
            overview_event(overview, {"type": "continue", "basis": overview["basis"], "evidence_ref": "fictional-answer", "user_message": "Continue"})

    def test_later_part_version_invalidates_previously_shown_overview(self):
        overview = self.accepted_overview()
        self.add_packet(version=2)
        with self.assertRaisesRegex(ValidationError, "inventory|stale|received originals|collection changed"):
            self.export(overview)
        self.assertFalse((self.root / "exported").exists())

    def test_missing_part_blocks_before_final_overview(self):
        from portable_memory.contributions import add_expected_participant
        self.collection = add_expected_participant(self.collection, {"actor": "helper", "role": "contributor", "expected_parts": ["own"]}, actor=COORDINATOR)
        with self.assertRaisesRegex(ValidationError, "Wait for"):
            self.overview()

    def test_current_category_choice_cannot_be_widened_by_old_selection(self):
        self.event("answer", {"key": "scope", "value": ["profile"], "scope_version": 2})
        with self.assertRaisesRegex(ValidationError, "categories"):
            self.overview()

    def test_late_selected_source_cannot_hide_behind_complete_old_packet_collection(self):
        self.event("register_sources", {"observations": [source("late", "late-account")]})
        with self.assertRaisesRegex(ValidationError, "source inventory changed"):
            self.overview()

    def test_named_partial_source_requires_common_review_to_disclose_the_omission(self):
        previous = self.source_coverage
        self.event("register_sources", {"observations": [source("late", "late-account")]})
        self.source_coverage = source_coverage_template(self.journey, self.collection)
        for row in self.source_coverage["sources"]:
            if row["source_id"] == previous["sources"][0]["source_id"]:
                row.update(previous["sources"][0])
            else:
                row.update(status="unavailable", evidence_ref="fictional:source-access-failed", user_decision={
                    "user_message": "Continue without the unavailable later account", "evidence_ref": "fictional:actual-user-reply"})
        with self.assertRaisesRegex(ValidationError, "disclose"):
            self.overview()

    def test_unreviewed_or_changed_asset_blocks_final_output(self):
        original = next(self.assets.rglob("work.md"))
        original.write_text("Changed input file", encoding="utf-8")
        with self.assertRaisesRegex(ValidationError, "inventory changed"):
            self.export()
        self.assertFalse((self.root / "exported").exists())

    def test_contributor_cannot_produce_final_receiver_set(self):
        self.journey = create_migration(with_user_choices({"coordinator": COORDINATOR, "actors": [COORDINATOR], "sources": [source()],
            "participants": [{"actor": "remote-main", "role": "main"}, {"actor": COORDINATOR, "role": "contributor"}],
            "known_answers": {"scope": ["profile", "works"], "scope_version": 2,
                              "skill_packaging": "decline", "destination": {"kind": "chat", "label": "Current chat"}}}, mode="contributor"))
        with self.assertRaisesRegex(ValidationError, "contributor"):
            self.overview()

    def test_rejected_shortlist_work_cannot_return_through_selected_asset(self):
        self.event("answer", {"key": "skill_packaging", "value": "accept"})
        sid = self.journey["sources"][0]["id"]
        self.event("curation_result", {"basis": journey_basis(self.journey), "outcome": "candidates", "checked_sources": [sid],
            "candidates": [{"id": "work-candidate", "title": "Fictional report", "result": "A report", "reason": "Selected prior work",
                "kind": "work", "source_refs": [{"source_id": sid, "locator": "fictional:work", "evidence": "Fictional exact source"}],
                "record_ids": ["work"], "asset_paths": ["work.md"], "verification": {"mode": "second_pass", "evidence": "fictional-second-pass"}}]})
        result_hash = self.journey["curation"][COORDINATOR]["result_hash"]
        self.event("curation_shown", {"result_hash": result_hash, "display_evidence": "fictional-displayed-shortlist"})
        self.event("curation_decision", {"result_hash": result_hash, "user_evidence": "Skip this project", "decisions": {"work-candidate": "exclude"}})
        with self.assertRaisesRegex(ValidationError, "rejected"):
            self.overview()

    def test_no_eligible_giga_facts_preserves_full_package_without_fake_profile(self):
        for entry in self.projection["entries"]:
            entry.update(disposition="reserve", reason="Fictional reference material only; no standalone user memory fact.")
        self.projection = attest(self.projection)
        self.preview = build_giga_preview(self.memory, self.review, self.projection)
        result = self.export()
        self.assertFalse(result["shared_set_complete"])
        self.assertEqual(["client-memory-export-full.zip"], [Path(p).name for p in result["user_delivery_files"]])
        self.assertEqual([], result["gigaagent_upload_files"])
        self.assertFalse((self.root / "exported/client-memory-export.md").exists())


if __name__ == "__main__":
    unittest.main()
