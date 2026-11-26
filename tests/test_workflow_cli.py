"""Real command-line sender route, using explicitly fictional model/user evidence."""
import copy
import hashlib
import tempfile
import unittest
import zipfile
from pathlib import Path

from portable_memory.contributions import read_contribution
from portable_memory.model import digest
from portable_memory.package import load_json, read_package
from portable_memory.recipients import build_giga_preview, giga_projection_template
from scripts.demo_common_profile import CLIJourney, COORDINATOR, confirmed, memory_of, record
from test_common_profile import assessment_and_quality
from test_recipients import attest, fact
from test_guidance import source as source_observation
from journey_fixtures import with_user_choices


class WorkflowCLITests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.flow = CLIJourney(self.root)
        self.assets = self.root / "originals"
        self.assets.mkdir()
        (self.assets / "rule.md").write_text("Before sending an email show the draft.\n", encoding="utf-8")
        (self.assets / "omitted.md").write_text("An unrelated source intentionally omitted.\n", encoding="utf-8")
        self.raw = confirmed(memory_of(record("work-rule", "Before sending an email show the draft.")))

    def selected(self, memory_path, assets, label):
        plan_path = self.flow.path(label + "-template")
        self.flow.cli("selection-template", memory_path, "--scope", "rules", "--assets", assets, "--out", plan_path)
        plan = load_json(plan_path)
        plan.update(scope_evidence_ref="synthetic:user-selected-rules", presented_evidence_ref="synthetic:selection-shown",
                    decision_evidence_ref="synthetic:actual-user-confirmed-selection")
        memory = load_json(memory_path)
        sources = sorted({s["id"] for r in memory["records"] for s in r["sources"]})
        records = [r["id"] for r in memory["records"]]
        for row in plan["records"]:
            row.update(category="rules", action="include", classification_evidence_ref="synthetic:source-backed-instruction")
            row["privacy"].update(status="checked_no_overlap", reviewer="Fictional human fixture", evidence_ref="synthetic:full-record-read")
        for row in plan["assets"]:
            row.update(category="rules", action="omit" if row["path"].endswith("omitted.md") else "include",
                       source_ids=sources, record_ids=records, selection_evidence_ref="synthetic:selected-original")
            row["privacy"].update(status="checked_no_overlap", reviewer="Fictional human fixture", evidence_ref="synthetic:full-file-read")
        chosen = self.flow.save(label + "-decision", plan)
        output, receipt = self.flow.path(label + "-selected"), self.flow.path(label + "-receipt")
        result = self.flow.cli("selection-apply", memory_path, "--assets", assets, "--plan", chosen,
                               "--out", output, "--receipt", receipt)
        self.assertTrue(result["summary"]["originals_unchanged"])
        return output, receipt

    def source_packet(self):
        source = self.flow.save("source-memory", self.raw)
        memory_path, selection_path = self.selected(source, self.assets, "local")
        memory = load_json(memory_path)
        assessment, quality = assessment_and_quality(memory)
        sources = sorted({s["id"] for r in memory["records"] for s in r["sources"]})
        review_template = self.flow.path("local-review-template")
        self.flow.cli("contribution-template", memory_path, "--selection", selection_path,
            "--assets", self.assets, "--sources", *sources,
            "--assessment", self.flow.save("local-assessment", assessment), "--out", review_template)
        review = load_json(review_template)
        review["quality"] = quality
        review["completed_at"] = "2026-11-26T12:00:00Z"
        review["scope_check"] = {"status": "checked", "evidence_ref": "synthetic:actual-selection-and-exclusion-review"}
        for item in review["sources"]:
            item.update(status="read", evidence_ref="synthetic:source-read")
        for item in review["asset_checks"]:
            item.update(status="checked", evidence_ref="synthetic:original-read")
        config = {"coordinator": COORDINATOR, "actors": [COORDINATOR], "sources": [source_observation()],
                  "known_answers": {"scope": ["rules"], "scope_version": 2,
                                    "destination": {"kind": "computer", "label": str(self.root)},
                                    "prepare_obsidian": True}}
        journey = self.root / "journey.sqlite"
        self.flow.cli("migration-create", "--config", self.flow.save("journey", with_user_choices(config)), "--store", journey)
        packet = self.flow.path("source-contribution", ".zip")
        self.flow.cli("contribution-export", memory_path, "--selection", selection_path,
                      "--assets", self.assets, "--sources", *sources, "--review", self.flow.save("local-review", review),
                      "--journey-store", journey, "--participant", COORDINATOR, "--part", "own", "--version", 1,
                      "--out", packet)
        self.assertEqual(set(read_contribution(packet)["originals"]), {"rule.md"})
        return packet, journey

    def collection(self, packet, *, extra=False):
        roster = [{"actor": COORDINATOR, "role": "main", "expected_parts": ["own"]}]
        if extra:
            roster.append({"actor": "helper", "role": "contributor", "expected_parts": ["own"]})
        state = self.flow.path("collection-created")
        self.flow.cli("collection-create", "--config", self.flow.save("collection-config", {
            "coordinator": COORDINATOR, "participants": roster}), "--out", state)
        received = self.flow.path("collection-received")
        self.flow.cli("collection-receive", state, "--packet", packet, "--actor", COORDINATOR, "--out", received)
        repeat = self.flow.path("collection-repeat")
        self.flow.cli("collection-receive", received, "--packet", packet, "--actor", COORDINATOR, "--out", repeat)
        self.assertEqual(load_json(received), load_json(repeat))
        return received

    def test_actual_cli_single_sender_to_three_files_and_verified_local_delivery(self):
        packet, journey = self.source_packet()
        collection = self.collection(packet)
        self.assertTrue(self.flow.cli("collection-view", collection)["ready_for_common_review"])
        coverage_template = self.flow.path("source-coverage-template")
        self.flow.cli("workflow-source-template", "--journey-store", journey, "--collection", collection, "--out", coverage_template)
        coverage = load_json(coverage_template)
        coverage["sources"][0].update(status="received", evidence_ref="synthetic:actual-source-read",
            bindings=[{"participant_id": COORDINATOR, "contribution_id": "own",
                       "source_ids": read_contribution(packet)["manifest"]["source_ids"],
                       "evidence_ref": "synthetic:actual-identity-and-provenance-check"}])
        source_coverage = self.flow.save("verified-source-coverage", coverage)
        materialized = self.flow.cli("collection-input", collection, "--out", self.root / "combined")
        self.assertTrue(materialized["common_review_required"])
        memory_path, selection_path = self.selected(materialized["memory"], materialized["assets"], "combined")
        created = self.flow.cli("workflow-common-create", "--memory", memory_path,
                               "--collection", collection, "--source-coverage", source_coverage,
                               "--journey-store", journey, "--store", self.flow.store)
        self.assertFalse(created["export_allowed"])
        self.flow.cli("common-result", "--store", self.flow.store, "--out", self.flow.path("too-early"),
                      "--report", self.flow.path("too-early-report"), expected=2)
        reviewed = self.flow.review()
        self.assertTrue(reviewed["export_allowed"])
        self.assertIsNone(reviewed["question"], "An unchanged actual source confirmation must not cause another user interview")
        checked_path, report_path = self.flow.result("checked")
        memory, report = load_json(checked_path), load_json(report_path)
        common_review = report["review"]
        projection = giga_projection_template(memory, common_review)
        projection["metadata"]["subject"] = "Synthetic command-line user"
        for entry in projection["entries"]:
            rid = entry["source_record_ids"][0]
            value = next(r["value"] for r in memory["records"] if r["id"] == rid)
            entry.update(disposition="ready", reason="Explicit fictional current source-supported rule.", record=fact(rid, content=value))
        projection = attest(projection)
        projection_path = self.flow.save("giga-projection", projection)
        preview = build_giga_preview(memory, common_review, projection)
        preview_path = self.flow.save("giga-preview", preview)
        options = ["--memory", checked_path, "--common-store", self.flow.store, "--journey-store", journey,
                   "--selection", selection_path, "--collection", collection, "--source-coverage", source_coverage,
                   "--assets", materialized["assets"], "--preview", preview_path]
        overview_path = self.flow.path("overview")
        overview = self.flow.cli("workflow-overview", *options, "--out", overview_path)
        not_shown = self.flow.save("not-shown-choice", {"type": "continue", "basis": overview["basis"],
            "evidence_ref": "synthetic:continuation", "user_message": "Looks correct"})
        self.flow.cli("workflow-event", overview_path, "--event", not_shown, "--out", self.flow.path("invalid-choice"), expected=2)
        shown_path = self.flow.path("shown-overview")
        self.flow.cli("workflow-event", overview_path, "--event", self.flow.save("shown-event", {
            "type": "shown", "basis": overview["basis"], "evidence_ref": "synthetic:overview-shown-in-dialogue",
            "markdown_sha256": digest(overview["markdown"])}), "--out", shown_path)
        accepted_path = self.flow.path("accepted-overview")
        self.flow.cli("workflow-event", shown_path, "--event", not_shown, "--out", accepted_path)
        final = self.flow.cli("workflow-export", *options, "--overview", accepted_path,
            "--projection", projection_path, "--out", self.root / "ready", "--result", self.flow.path("delivery-report"))
        self.assertEqual(len(final["user_delivery_files"]), 3)
        self.assertTrue(final["shared_set_complete"])
        self.assertFalse(final["attachments_verified"])
        for file in final["user_delivery_files"]:
            self.assertTrue(Path(file).is_file())
        full = next(Path(p) for p in final["user_delivery_files"] if p.endswith(".zip"))
        contents = read_package(full)
        self.assertFalse(any("NEXT_STEPS" in name for name in contents["files"]))
        originals = [name for name in contents["files"] if name.startswith("assets/")]
        self.assertEqual(len(originals), 1)
        self.assertEqual(contents["files"][originals[0]], (self.assets / "rule.md").read_bytes())
        self.assertTrue(any(name.startswith("wiki/") for name in contents["files"]))
        result_path = self.flow.save("result-for-delivery", final)
        receipt = copy.deepcopy(final["delivery_template"])
        self.flow.cli("workflow-delivery-check", result_path, "--receipt", self.flow.save("not-delivered", receipt), expected=2)
        for row in receipt["files"]:
            row.update(method="local_file", locator=row["path"], accessible=True,
                       evidence_ref="synthetic:actual-local-file-read:" + hashlib.sha256(Path(row["path"]).read_bytes()).hexdigest())
        checked = self.flow.cli("workflow-delivery-check", result_path, "--receipt", self.flow.save("delivery-evidence", receipt))
        self.assertEqual(checked["files"], 3)
        self.assertFalse(checked["native_memory_applied"])

    def test_cli_missing_part_needs_actual_partial_choice_and_late_sender_invalidates_it(self):
        packet, _ = self.source_packet()
        collection = self.collection(packet, extra=True)
        self.assertFalse(self.flow.cli("collection-view", collection)["ready_for_common_review"])
        self.flow.cli("collection-input", collection, "--out", self.root / "too-early", expected=2)
        unavailable = self.flow.path("unavailable")
        self.flow.cli("collection-status", collection, "--participant", "helper", "--part", "own",
            "--status", "unavailable", "--note", "Synthetic tool has no access", "--actor", COORDINATOR, "--out", unavailable)
        view = self.flow.cli("collection-view", unavailable)
        self.assertFalse(view["ready_for_common_review"])
        partial = self.flow.path("partial")
        self.flow.cli("collection-partial", unavailable, "--actor", COORDINATOR,
            "--decision", self.flow.save("partial-user-decision", {"user_message": "Continue with the one available sender",
                "evidence_ref": "synthetic:actual-user-turn", "collection_sha256": view["collection_sha256"]}), "--out", partial)
        self.assertTrue(self.flow.cli("collection-view", partial)["ready_for_common_review"])
        late = self.flow.path("late-sender")
        self.flow.cli("collection-add", partial, "--actor", COORDINATOR,
            "--participant", self.flow.save("new-participant", {"actor": "later", "role": "contributor", "expected_parts": ["own"]}), "--out", late)
        self.assertFalse(self.flow.cli("collection-view", late)["ready_for_common_review"])


if __name__ == "__main__":
    unittest.main()
