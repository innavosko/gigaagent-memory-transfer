"""Source packet transport, review evidence and all-input gates.

Semantic judgments here are explicitly fictional fixtures, not model tests.
"""
import copy
import tempfile
import unittest
import zipfile
from pathlib import Path

from portable_memory.contributions import (add_expected_participant, approved_projection_baseline, approve_partial_collection,
    collection_digest, collection_inputs, collection_view, contribution_review_template,
    create_collection, export_contribution, namespace_memory, read_contribution,
    receive_contribution, set_participant_status, validate_collection_receipt,
    validate_contribution_review, validate_projected_references)
from portable_memory.errors import ValidationError
from portable_memory.model import digest, empty_memory, validate_memory
from test_common_profile import assessment_and_quality, confirmed, memory_of, record


def local_review(memory, assets=None, paths=None):
    assessment, quality = assessment_and_quality(memory)
    sources = sorted({s["id"] for r in memory["records"] for s in r["sources"]}) or ["empty-source"]
    result = contribution_review_template(memory, sources, assets=assets, selected_assets=paths, assessment=assessment)
    result["quality"] = quality
    result["completed_at"] = "2026-11-26T12:00:00+00:00"
    for source in result["sources"]:
        source.update(status="read", evidence_ref="synthetic:actual-tool-read")
    for asset in result["asset_checks"]:
        asset.update(status="checked", evidence_ref="synthetic:original-read-and-selection-check")
    result["scope_check"] = {"status": "checked", "evidence_ref": "synthetic:explicit-selection-and-exclusion-review"}
    return sources, result


class ContributionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.memory = memory_of(record("same-title", "Keep exact project scope"))

    def export(self, actor="main", part="own", version=1, *, memory=None, assets=None, paths=None, name=None):
        memory = self.memory if memory is None else memory
        sources, review = local_review(memory, assets, paths)
        path = self.root / (name or f"{actor}-{part}-{version}.zip")
        manifest = export_contribution(memory, path, participant_id=actor, contribution_id=part,
                                       version=version, source_ids=sources, review=review,
                                       assets=assets, selected_assets=paths)
        return path, manifest

    def collection(self, contributors=True):
        participants = [{"actor": "main", "role": "main", "expected_parts": ["own"]}]
        if contributors:
            participants.append({"actor": "helper", "role": "contributor", "expected_parts": ["own"]})
        return create_collection("main", participants)

    def test_exact_originals_and_local_review_roundtrip(self):
        assets = self.root / "assets"
        assets.mkdir()
        (assets / "project.md").write_bytes(b"# Exact original\nuser instructions\n")
        (assets / "not-selected.md").write_bytes(b"Must not be swept into packet")
        path, manifest = self.export(assets=assets, paths=["project.md"])
        packet = read_contribution(path)
        self.assertEqual(packet["memory"], self.memory)
        self.assertEqual(packet["originals"], {"project.md": (assets / "project.md").read_bytes()})
        self.assertFalse(manifest["recipient_ready"])
        self.assertNotIn("NEXT_STEPS.md", manifest["files"])

    def test_no_implicit_asset_sweep(self):
        with self.assertRaisesRegex(ValidationError, "selected_assets"):
            contribution_review_template(self.memory, ["quote-same-title"], assets=self.root)

    def test_template_not_completed_review_and_no_output(self):
        assessment, _ = assessment_and_quality(self.memory)
        review = contribution_review_template(self.memory, ["quote-same-title"], assessment=assessment)
        path = self.root / "unsafe.zip"
        with self.assertRaises(ValidationError):
            export_contribution(self.memory, path, participant_id="main", contribution_id="own", version=1,
                                source_ids=["quote-same-title"], review=review)
        self.assertFalse(path.exists())

    def test_stale_record_local_review_rejected(self):
        sources, review = local_review(self.memory)
        changed = copy.deepcopy(self.memory)
        changed["records"][0]["value"] = "Changed scope or meaning"
        with self.assertRaisesRegex(ValidationError, "stale"):
            validate_contribution_review(changed, sources, {}, review)

    def test_missing_unread_source_cannot_support_record(self):
        sources, review = local_review(self.memory)
        review["sources"][0]["status"] = "unavailable"
        with self.assertRaisesRegex(ValidationError, "unread"):
            validate_contribution_review(self.memory, sources, {}, review)

    def test_unsupported_fact_can_only_be_pending_and_honest(self):
        sources, review = local_review(self.memory)
        review["quality"]["checks"][0]["decision"] = "uncertain"
        with self.assertRaisesRegex(ValidationError, "limitation"):
            validate_contribution_review(self.memory, sources, {}, review)
        review["limitations"] = ["Synthetic fixture: source meaning still requires coordinator attention"]
        validate_contribution_review(self.memory, sources, {}, review)
        current = confirmed(self.memory)
        review["memory_sha256"] = digest(current)
        # Existing unchanged user confirmation survives an uncertain model pass.
        validate_contribution_review(current, sources, {}, review)
        # A new contradiction still cannot be disguised as an active fact.
        review["quality"]["checks"][0]["decision"] = "contradicted"
        with self.assertRaises(ValidationError):
            validate_contribution_review(current, sources, {}, review)

    def test_excluded_records_not_carried(self):
        excluded = confirmed(self.memory, "exclude")
        sources, review = local_review(excluded)
        with self.assertRaisesRegex(ValidationError, "Excluded"):
            validate_contribution_review(excluded, sources, {}, review)

    def test_changed_asset_invalidates_review(self):
        assets = self.root / "assets"
        assets.mkdir()
        original = assets / "work.md"
        original.write_bytes(b"first")
        sources, review = local_review(self.memory, assets, ["work.md"])
        original.write_bytes(b"second")
        with self.assertRaisesRegex(ValidationError, "stale for originals"):
            export_contribution(self.memory, self.root / "stale.zip", participant_id="main", contribution_id="own",
                                version=1, source_ids=sources, review=review, assets=assets, selected_assets=["work.md"])

    def test_unread_original_blocks_packet(self):
        assets = self.root / "assets"
        assets.mkdir()
        (assets / "opaque.bin").write_bytes(b"opaque")
        sources, review = local_review(self.memory, assets, ["opaque.bin"])
        review["asset_checks"][0]["status"] = "unchecked"
        with self.assertRaisesRegex(ValidationError, "unread original"):
            export_contribution(self.memory, self.root / "opaque.zip", participant_id="main", contribution_id="own",
                                version=1, source_ids=sources, review=review, assets=assets, selected_assets=["opaque.bin"])

    def test_inventory_tampering_rejected(self):
        path, _ = self.export()
        bad = self.root / "bad.zip"
        with zipfile.ZipFile(path) as source, zipfile.ZipFile(bad, "w") as output:
            for name in source.namelist():
                output.writestr(name, b"{}" if name == "memory.json" else source.read(name))
        with self.assertRaisesRegex(ValidationError, "checksums"):
            read_contribution(bad)

    def test_zip_traversal_and_duplicate_rejected(self):
        path, _ = self.export()
        for extra in ("../outside.txt", "MEMORY.json"):
            bad = self.root / ("unsafe" + str(len(extra)) + ".zip")
            with zipfile.ZipFile(path) as source, zipfile.ZipFile(bad, "w") as output:
                for name in source.namelist():
                    output.writestr(name, source.read(name))
                output.writestr(extra, b"unsafe")
            with self.assertRaises(ValidationError):
                read_contribution(bad)

    def test_one_sender_can_have_multiple_explicit_parts(self):
        state = create_collection("main", [{"actor": "main", "role": "main", "expected_parts": ["local", "cloud"]}])
        self.assertEqual(len(state["participants"]), 1)
        self.assertEqual(collection_view(state)["expected_count"], 2)

    def test_wait_until_all_expected_parts_then_one_common_review(self):
        state = self.collection()
        main, _ = self.export()
        state = receive_contribution(state, main, actor="main")
        self.assertFalse(collection_view(state)["ready_for_common_review"])
        with self.assertRaises(ValidationError):
            collection_inputs(state)
        helper, _ = self.export("helper")
        state = receive_contribution(state, helper, actor="main")
        self.assertTrue(collection_view(state)["ready_for_common_review"])
        result = collection_inputs(state)
        self.assertEqual(len(result["inputs"]), 2)
        ids = [x["memory"]["records"][0]["id"] for x in result["inputs"]]
        self.assertEqual(len(set(ids)), 2)
        self.assertEqual([x["original_memory"] for x in result["inputs"]], [self.memory, self.memory])
        self.assertTrue(result["common_review_required"])

    def test_repeat_is_idempotent_and_same_version_changed_content_rejected(self):
        path, _ = self.export()
        state = receive_contribution(self.collection(False), path, actor="main")
        self.assertEqual(receive_contribution(state, path, actor="main"), state)
        changed = copy.deepcopy(self.memory)
        changed["records"][0]["value"] = "Changed meaning"
        other, _ = self.export(memory=changed, name="different.zip")
        with self.assertRaisesRegex(ValidationError, "different content"):
            receive_contribution(state, other, actor="main")

    def test_new_version_invalidates_overview_and_old_version_rejected(self):
        path, _ = self.export()
        state = receive_contribution(self.collection(False), path, actor="main")
        receipt = {"collection_sha256": collection_digest(state)}
        validate_collection_receipt(state, receipt)
        later, _ = self.export(version=2)
        state = receive_contribution(state, later, actor="main")
        with self.assertRaisesRegex(ValidationError, "stale"):
            validate_collection_receipt(state, receipt)
        with self.assertRaisesRegex(ValidationError, "Older"):
            receive_contribution(state, path, actor="main")

    def test_missing_is_not_received_and_explicit_partial_is_bound(self):
        path, _ = self.export()
        state = receive_contribution(self.collection(), path, actor="main")
        state = set_participant_status(state, "helper", "own", "unavailable", note="Actual permission denied", actor="main")
        self.assertFalse(collection_view(state)["ready_for_common_review"])
        with self.assertRaises(ValidationError):
            approve_partial_collection(state, user_message="", evidence_ref="chat:turn3", collection_sha256=collection_digest(state), actor="main")
        state = approve_partial_collection(state, user_message="Use only main for now", evidence_ref="chat:turn3",
                                           collection_sha256=collection_digest(state), actor="main")
        self.assertTrue(collection_view(state)["ready_for_common_review"])
        self.assertEqual(collection_view(state)["received_count"], 1)
        helper, _ = self.export("helper")
        state = receive_contribution(state, helper, actor="main")
        self.assertIsNone(state["partial_decision"])

    def test_late_participant_invalidates_ready_overview(self):
        path, _ = self.export()
        state = receive_contribution(self.collection(False), path, actor="main")
        receipt = {"collection_sha256": collection_digest(state)}
        state = add_expected_participant(state, {"actor": "later", "role": "contributor", "expected_parts": ["project"]}, actor="main")
        self.assertFalse(collection_view(state)["ready_for_common_review"])
        with self.assertRaises(ValidationError):
            validate_collection_receipt(state, receipt)

    def test_packet_mutated_after_receipt_is_detected(self):
        path, _ = self.export()
        state = receive_contribution(self.collection(False), path, actor="main")
        other, _ = self.export(name="samecontentsdifferentzip.zip")
        path.write_bytes(other.read_bytes())
        with self.assertRaisesRegex(ValidationError, "changed"):
            collection_inputs(state)

    def test_unknown_sender_and_nonmain_updates_rejected(self):
        helper, _ = self.export("helper")
        with self.assertRaisesRegex(ValidationError, "Unexpected"):
            receive_contribution(self.collection(False), helper, actor="main")
        with self.assertRaisesRegex(ValidationError, "Only"):
            receive_contribution(self.collection(), helper, actor="helper")

    def test_project_names_scoped_and_prior_confirmation_kept_as_evidence_only(self):
        memory = confirmed(memory_of(record("project", scope="project:website")))
        a = namespace_memory(memory, "a", "own")
        b = namespace_memory(memory, "b", "own")
        self.assertNotEqual(a["records"][0]["scope"], b["records"][0]["scope"])
        self.assertEqual(a["records"][0]["review"], {"decision": "pending"})
        self.assertEqual(list(a["metadata"]["contribution_projection"]["original_reviews"].values())[0], memory["records"][0]["review"])
        validate_memory(a)
        self.assertEqual(memory["records"][0]["scope"], "project:website")

    def test_existing_skill_context_is_marked_for_explicit_rebinding(self):
        memory = memory_of(record("skill"))
        memory["records"][0].update(kind="skill", value={"project_context": {"original": "preserved"}})
        projected = namespace_memory(memory, "main", "skills", _include_context_proofs=False)
        self.assertTrue(projected["records"][0]["context_rebinding_required"])
        self.assertEqual(projected["records"][0]["value"], memory["records"][0]["value"])

    def test_plain_skill_paths_relocate_with_explicit_map_and_originals_unchanged(self):
        memory = memory_of(record("plain-skill"))
        memory["records"][0].update(kind="skill", value={"assets_path": "assets/skills/demo",
            "entry_path": "assets/skills/demo/SKILL.md", "note": "Do not rewrite prose containing assets/skills/demo."})
        original = copy.deepcopy(memory)
        files = {"skills/demo/SKILL.md": b"# Demo\nSee [rules](references/rules.md).",
                 "skills/demo/references/rules.md": b"Project-only rules"}
        projected = namespace_memory(memory, "helper", "skills", version=2, originals_paths=list(files))
        info = projected["metadata"]["contribution_projection"]
        prefix = "assets/" + info["namespace"] + "/v2/"
        value = projected["records"][0]["value"]
        self.assertEqual(value["assets_path"], prefix + "skills/demo")
        self.assertEqual(value["entry_path"], prefix + "skills/demo/SKILL.md")
        self.assertEqual(value["note"], original["records"][0]["value"]["note"])
        self.assertEqual(memory, original)
        payload = {prefix + path: data for path, data in files.items()}
        self.assertEqual(info["asset_paths"]["assets/skills/demo/SKILL.md"], prefix + "skills/demo/SKILL.md")
        validate_projected_references(projected, payload)
        self.assertEqual(payload[prefix + "skills/demo/SKILL.md"], files["skills/demo/SKILL.md"])

    def test_unselected_referenced_original_is_explicitly_unresolved_and_cannot_export(self):
        memory = memory_of(record("resource"))
        memory["records"][0].update(kind="resource", value={"file_path": "assets/project/result.md"})
        projected = namespace_memory(memory, "helper", "work", originals_paths=[])
        self.assertEqual(projected["records"][0]["asset_relocation"]["unresolved"][0]["original_path"], "assets/project/result.md")
        with self.assertRaisesRegex(ValidationError, "unresolved"):
            validate_projected_references(projected, {})

    def test_original_omitted_after_relocation_cannot_leave_a_broken_skill_pointer(self):
        memory = memory_of(record("skill"))
        memory["records"][0].update(kind="skill", value={"assets_path": "assets/skills/demo"})
        projected = namespace_memory(memory, "helper", "skills", originals_paths=["skills/demo/SKILL.md", "skills/demo/readme.md"])
        info = projected["metadata"]["contribution_projection"]
        with self.assertRaisesRegex(ValidationError, "SKILL.md"):
            validate_projected_references(projected, {info["asset_paths"]["assets/skills/demo/readme.md"]: b"readme"})

    def test_bound_skill_is_not_silently_rehashed_during_relocation(self):
        memory = memory_of(record("skill"))
        binding = {"entry_path": "assets/skills/demo/SKILL.md", "entry_sha256": "original-attested-sha"}
        memory["records"][0].update(kind="skill", value={"assets_path": "assets/skills/demo", "project_context": binding})
        projected = namespace_memory(memory, "helper", "skills", originals_paths=["skills/demo/SKILL.md"],
                                     _include_context_proofs=False)
        self.assertEqual(projected["records"][0]["value"]["project_context"], binding)
        with self.assertRaisesRegex(ValidationError, "rebuild"):
            validate_projected_references(projected, {})

    def test_collection_returns_exact_file_relocation_map_and_baseline_allows_it(self):
        memory = memory_of(record("resource"))
        memory["records"][0].update(kind="resource", value={"file_path": "assets/project.md"})
        memory = confirmed(memory)
        assets = self.root / "resource-files"
        assets.mkdir()
        (assets / "project.md").write_bytes(b"Exact chosen material")
        path, _ = self.export(memory=memory, assets=assets, paths=["project.md"])
        state = receive_contribution(self.collection(False), path, actor="main")
        item = collection_inputs(state)["inputs"][0]
        mapped = item["asset_path_map"]["assets/project.md"]
        self.assertEqual(item["memory"]["records"][0]["value"]["file_path"], mapped)
        self.assertEqual(item["originals"][mapped[len("assets/"):]], b"Exact chosen material")
        baseline = approved_projection_baseline(state, item["memory"])
        self.assertEqual(baseline["records"][0]["review"]["decision"], "active")
        validate_projected_references(item["memory"], {"assets/" + p: raw for p, raw in item["originals"].items()})

    def test_unchanged_record_fingerprint_survives_new_record_in_same_part(self):
        first = namespace_memory(self.memory, "main", "own")
        expanded = copy.deepcopy(self.memory)
        expanded["records"].append(record("new-work", "Later independent idea"))
        second = namespace_memory(expanded, "main", "own")
        self.assertEqual(first["records"][0], second["records"][0])

    def test_empty_reviewed_source_is_received_not_absent(self):
        path, _ = self.export(memory=empty_memory())
        state = receive_contribution(self.collection(False), path, actor="main")
        self.assertTrue(collection_view(state)["ready_for_common_review"])
        self.assertEqual(collection_inputs(state)["inputs"][0]["memory"]["records"], [])

    def test_reuse_actual_original_confirmation_only_after_exact_namespace_transform(self):
        memory = confirmed(self.memory)
        path, _ = self.export(memory=memory)
        state = receive_contribution(self.collection(False), path, actor="main")
        selected = collection_inputs(state)["inputs"][0]["memory"]
        baseline = approved_projection_baseline(state, selected)
        self.assertEqual(baseline["records"][0]["review"]["decision"], "active")
        self.assertEqual(baseline["records"][0]["review"]["reviewed_at"], memory["records"][0]["review"]["reviewed_at"])
        self.assertNotEqual(baseline["records"][0]["review"]["content_sha256"], memory["records"][0]["review"]["content_sha256"])
        self.assertEqual(baseline["records"][0]["review"]["original_content_sha256"], memory["records"][0]["review"]["content_sha256"])
        self.assertFalse(baseline["metadata"]["source_confirmation_reuse"]["new_user_approval"])
        self.assertTrue(baseline["metadata"]["common_review_required"])
        self.assertEqual(selected["records"][0]["review"], {"decision": "pending"})
        validate_memory(baseline)

    def test_baseline_never_turns_pending_source_into_approved_or_adds_omitted_facts(self):
        memory = confirmed(self.memory)
        memory["records"].append(record("unreviewed"))
        path, _ = self.export(memory=memory)
        state = receive_contribution(self.collection(False), path, actor="main")
        selected = collection_inputs(state)["inputs"][0]["memory"]
        selected["records"] = [r for r in selected["records"] if r["review"]["decision"] == "pending" and r["contribution_origin"]["original_record_id"] == "unreviewed"]
        baseline = approved_projection_baseline(state, selected)
        self.assertEqual(baseline["records"], [])

    def test_baseline_blocks_changed_content_scope_evidence_currency_or_forged_origin(self):
        memory = confirmed(self.memory)
        path, _ = self.export(memory=memory)
        state = receive_contribution(self.collection(False), path, actor="main")
        selected = collection_inputs(state)["inputs"][0]["memory"]
        for key, value in (("value", "Different"), ("scope", "another-project"), ("currency", "unknown"),
                           ("sources", [{"id": "forged", "locator": "forged"}]),
                           ("contribution_origin", {"original_record_id": "another"})):
            changed = copy.deepcopy(selected)
            changed["records"][0][key] = value
            with self.subTest(key=key), self.assertRaisesRegex(ValidationError, "exact source projection"):
                approved_projection_baseline(state, changed)

    def test_baseline_does_not_resurrect_a_new_explicit_exclusion(self):
        path, _ = self.export(memory=confirmed(self.memory))
        state = receive_contribution(self.collection(False), path, actor="main")
        selected = collection_inputs(state)["inputs"][0]["memory"]
        selected = confirmed(selected, "exclude")
        self.assertEqual(approved_projection_baseline(state, selected)["records"], [])

    def test_reused_baseline_still_requires_common_semantic_review(self):
        from portable_memory.common_profile import add_source, common_result, create_common
        memory = confirmed(self.memory)
        path, _ = self.export(memory=memory)
        state = receive_contribution(self.collection(False), path, actor="main")
        selected = collection_inputs(state)["inputs"][0]["memory"]
        common = create_common("main", previous=approved_projection_baseline(state, selected))
        common = add_source(common, {"id": "selected", "label": "Selected", "status": "provided", "note": "actual packet"},
                            selected, expected_revision=common["revision"], actor="main")
        with self.assertRaises(ValidationError):
            common_result(common)


if __name__ == "__main__":
    unittest.main()
