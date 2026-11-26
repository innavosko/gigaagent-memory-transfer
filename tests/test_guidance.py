"""Observable journey behavior and persistence; only fictional sources."""
import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import uuid

from portable_memory.errors import ValidationError
from portable_memory.guidance import journey_view, validate_journey_ready
from portable_memory.migration import MigrationStore, apply_migration_event, create_migration, effective_scope, journey_basis
from portable_memory.curation import enforce_curation_selection, selected_curation_items


def source(oid="web", resource="history", interface="web", verified=True):
    return {"id": oid, "label": resource, "kind": "history",
            "identity": {"namespace": "test", "account_id": "fictional", "workspace_id": "personal", "resource_id": resource} if verified else None,
            "identity_evidence": "Fictional identity confirmed in test" if verified else None,
            "surface": {"agent_id": "agent", "product": "ChatGPT", "interface": interface},
            "selected": True, "input": None}


class GuidedJourneyTests(unittest.TestCase):
    def state(self, answers=None, sources=None):
        return create_migration({"coordinator": "main", "actors": ["main", "source-agent"],
                                 "known_answers": answers or {}, "sources": sources if sources is not None else [source()]})

    def event(self, state, kind, data, actor="main"):
        return apply_migration_event(state, {"id": str(uuid.uuid4()), "actor": actor, "type": kind, "data": data}, expected_revision=state["revision"])

    def answer(self, state, key, value):
        return self.event(state, "answer", {"key": key, "value": value})

    def test_same_history_web_and_desktop_is_one_source(self):
        view = journey_view(self.state(sources=[source(), source("desktop", interface="desktop")]))
        self.assertEqual(view["role"], "single_sender")
        self.assertEqual(len(view["sources"]), 1)

    def test_multiple_sources_do_not_invent_multiple_agents(self):
        self.assertEqual(journey_view(self.state(sources=[source(), source("work", "work-history")]))["role"], "single_sender")
        self.assertEqual(journey_view(self.state(sources=[source(verified=False)]))["role"], "single_sender")
        self.assertEqual(journey_view(self.state(sources=[]))["role"], "single_sender")

    def test_view_does_not_claim_shown_or_approve_any_action(self):
        state = self.state()
        before = copy.deepcopy(state)
        view = journey_view(state)
        self.assertEqual(state, before)
        self.assertFalse(view["export_choices_ready"])
        self.assertFalse(view["native_memory_applied"])
        self.assertEqual(view["question"]["answer_key"], "scope")
        self.assertEqual({n["kind"] for n in view["notices"]}, {"role", "start_offer", "history_export", "preparation"})

    def test_common_export_does_not_require_or_invent_a_receiver_choice(self):
        state = self.state({"scope": ["profile"], "obsidian": {"choice": "skip"},
                            "destination": {"kind": "upload", "label": "Download"}})
        before = copy.deepcopy(state)
        view = journey_view(state)
        self.assertEqual(state, before)
        self.assertNotIn("recipient", view["known_choices"])
        self.assertNotIn("save_format", view["known_choices"])
        self.assertTrue(view["export_choices_ready"])
        self.assertEqual(view["preparation_mode"], "both")
        self.assertEqual(view["export_command"], "workflow-export")
        self.assertNotIn((view["question"] or {}).get("answer_key"), {"recipient", "save_format"})
        self.assertFalse(view["native_memory_applied"])

    def test_explicit_pro_only_request_keeps_its_original_scope(self):
        state = self.state({"scope": ["profile"], "recipient": "gigaagent_pro"})
        view = journey_view(state)
        self.assertEqual(view["preparation_mode"], "gigaagent_pro")
        self.assertEqual(view["export_command"], "workflow-export")
        self.assertEqual(view["known_choices"]["recipient"], "gigaagent_pro")
        self.assertFalse(any(n["kind"] == "preparation" for n in view["notices"]))

    def test_role_notice_reappears_only_when_participating_agents_change(self):
        state = self.state({"scope": ["profile"]})
        role = journey_view(state)["notices"][0]
        state = self.event(state, "journey_shown", {"item_id": role["id"]})
        self.assertFalse(any(n["kind"] == "role" for n in journey_view(state)["notices"]))
        state = self.event(state, "register_sources", {"observations": [source("work", "work-history")]})
        self.assertEqual(journey_view(state)["role"], "single_sender")
        self.assertFalse(any(n["kind"] == "role" for n in journey_view(state)["notices"]))
        state = self.event(state, "participants", {"participants": [{"actor": "main", "role": "main"}, {"actor": "source-agent", "role": "contributor"}], "user_evidence": "Main will combine this and a second sender's export"})
        self.assertEqual(journey_view(state)["role"], "main")
        self.assertTrue(any(n["kind"] == "role" for n in journey_view(state)["notices"]))
        self.assertEqual(state["answers"]["scope"], ["profile"])

    def test_offer_decline_and_obsidian_choice_survive_resume(self):
        state = self.state({"scope": ["profile", "projects"], "recipient": "gigaagent"})
        self.assertEqual(journey_view(state)["question"]["answer_key"], "skill_packaging")
        state = self.answer(state, "skill_packaging", "decline")
        self.assertEqual(journey_view(state)["question"]["answer_key"], "destination")
        state = self.answer(state, "obsidian", {"choice": "skip"})
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.sqlite"
            MigrationStore.create(path, state)
            restored = MigrationStore(path).load()
        view = journey_view(restored)
        self.assertEqual(view["question"]["answer_key"], "destination")
        self.assertEqual(view["known_choices"]["skill_packaging"], "decline")

    def test_explicit_profile_only_does_not_expand_scope_to_skills(self):
        state = self.state({"scope": ["profile"], "recipient": "gigaagent"})
        self.assertEqual(journey_view(state)["question"]["answer_key"], "destination")

    def test_pending_question_not_asked_again_or_replaced_with_another(self):
        state = self.state({"scope": ["profile", "projects"], "recipient": "gigaagent_pro"})
        q = journey_view(state)["question"]
        state = self.event(state, "journey_shown", {"item_id": q["id"]})
        view = journey_view(state)
        self.assertIsNone(view["question"])
        self.assertEqual(view["awaiting_answer"]["id"], q["id"])
        state = self.answer(state, "skill_packaging", "later")
        self.assertEqual(journey_view(state)["question"]["answer_key"], "destination")

    def test_gigaagent_requires_compatible_format_after_target_change(self):
        answers = {"scope": ["profile"], "recipient": "gigaagent_pro", "obsidian": {"choice": "skip"},
                   "destination": {"kind": "upload", "label": "Download"}, "save_format": "portable_bundle"}
        state = self.state(answers)
        self.assertTrue(journey_view(state)["export_choices_ready"])
        state = self.answer(state, "recipient", "gigaagent")
        view = journey_view(state)
        self.assertFalse(view["export_choices_ready"])
        self.assertEqual(view["question"]["answer_key"], "save_format")
        self.assertEqual([o["value"] for o in view["question"]["options"]], ["markdown"])
        state = self.answer(state, "save_format", "markdown")
        self.assertTrue(journey_view(state)["export_choices_ready"])
        self.assertTrue(journey_view(state)["semantic_review_required"])

    def test_only_coordinator_records_current_notices_and_answers(self):
        state = self.state()
        item = journey_view(state)["notices"][0]["id"]
        with self.assertRaises(ValidationError):
            self.event(state, "journey_shown", {"item_id": item}, actor="source-agent")
        with self.assertRaises(ValidationError):
            self.event(state, "journey_shown", {"item_id": "invented"})
        self.assertEqual(journey_view(state, "source-agent")["notices"], [])
        self.assertIsNone(journey_view(state, "source-agent")["question"])

    def test_invalid_choices_are_rejected(self):
        for key, value in [("recipient", "madeup"), ("obsidian", {"choice": "automatic_connection"}),
                           ("save_format", "install_everything"), ("skill_packaging", "auto")]:
            with self.subTest(key=key), self.assertRaises(ValidationError):
                self.answer(self.state(), key, value)

    def test_cli_shows_guided_role_and_one_question(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "migration.sqlite"
            MigrationStore.create(path, self.state())
            result = subprocess.run([sys.executable, "-B", "-m", "portable_memory", "journey-view", "--store", str(path)],
                                    cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(result.returncode, 0, result.stderr)
        view = json.loads(result.stdout)
        self.assertEqual(view["role"], "single_sender")
        self.assertEqual(view["question"]["answer_key"], "scope")

    def test_desktop_can_have_account_local_and_cloud_sources_without_inferred_access(self):
        account = source("desktop", interface="desktop")
        account["locations"] = [{"kind": "account", "label": "History in account", "access": "unknown"}]
        local = source("project-local", "local-project", "desktop")
        local["locations"] = [{"kind": "local", "label": "Provided project folder", "access": "available", "evidence": "Fictional file read"}]
        cloud = source("project-cloud", "cloud-project", "desktop")
        cloud["locations"] = [{"kind": "cloud", "label": "User-named cloud folder", "access": "unknown"}]
        state = self.state({"scope": ["profile"], "recipient": "gigaagent"}, [account, local, cloud])
        view = journey_view(state)
        self.assertEqual(len(view["sources"]), 3)
        self.assertEqual({i["locations"][0]["kind"] for i in view["source_locations"]}, {"account", "local", "cloud"})
        self.assertEqual(view["question"]["answer_key"], "destination")
        self.assertTrue(all(not s["collection_ready"] for s in state["sources"]))

    def test_location_choice_is_explicit_and_does_not_duplicate_known_history(self):
        state = self.state({"scope": ["profile"]}, [source(), source("desktop", interface="desktop")])
        q = journey_view(state)["question"]
        self.assertEqual(q["answer_key"], "source_locations")
        state = self.event(state, "journey_shown", {"item_id": q["id"]})
        obs = source("desktop", interface="desktop")
        obs["locations"] = [{"kind": "account", "label": "Only shared account history", "access": "unknown"}]
        state = self.event(state, "register_sources", {"observations": [obs]})
        self.assertEqual(len(state["sources"]), 1)
        self.assertEqual(journey_view(state)["question"]["answer_key"], "destination")

    def test_source_location_known_access_requires_evidence(self):
        obs = source()
        obs["locations"] = [{"kind": "cloud", "label": "Some folder", "access": "available"}]
        with self.assertRaises(ValidationError):
            self.state(sources=[obs])

    def test_declined_obsidian_is_not_offered_again_as_output_format(self):
        state = self.state({"scope": ["profile"], "recipient": "gigaagent_pro", "obsidian": {"choice": "skip"},
                            "destination": {"kind": "upload", "label": "Download"}})
        view = journey_view(state)
        self.assertNotEqual((view["question"] or {}).get("answer_key"), "save_format")
        self.assertFalse(view["prepare_obsidian"])
        self.assertTrue(view["export_choices_ready"])

    def test_explicit_pro_defaults_to_zip_but_incompatible_old_format_needs_choice(self):
        state = self.state({"scope": ["profile"], "recipient": "gigaagent_pro",
                            "destination": {"kind": "chat", "label": "This chat"}})
        self.assertTrue(validate_journey_ready(state)["export_choices_ready"])
        state = self.answer(state, "save_format", "obsidian_vault")
        view = journey_view(state)
        self.assertFalse(view["export_choices_ready"])
        self.assertEqual(view["question"]["answer_key"], "save_format")
        self.assertEqual([o["value"] for o in view["question"]["options"]], ["portable_bundle"])
        state = self.answer(state, "save_format", "portable_bundle")
        self.assertTrue(validate_journey_ready(state)["prepare_obsidian"])

    def shortlist(self, state, kind="work"):
        return {"basis": journey_basis(state), "outcome": "candidates", "checked_sources": [state["sources"][0]["id"]],
                "candidates": [{"id": "idea", "kind": kind, "title": "Fictional useful result",
                                "result": "Decision and original template", "reason": "Reusable for the next project",
                                "source_refs": [{"source_id": state["sources"][0]["id"], "locator": "provided.md#decision", "evidence": "A quoted fictional decision"}],
                                "record_ids": ["work-1"], "asset_paths": ["template.md"],
                                "verification": {"mode": "second_pass", "evidence": "Re-read the fictional source and checked conditions"}}]}

    def test_four_independent_categories_and_no_consent_from_proposal(self):
        q = journey_view(self.state())["question"]
        self.assertEqual({x["value"] for x in q["options"]}, {"profile", "rules", "works", "skills"})
        self.assertFalse(q["proposal_is_consent"])
        state = self.answer(self.state(), "scope", ["rules"])
        self.assertEqual(effective_scope(state["answers"]), ["rules"])
        self.assertEqual(journey_view(state)["question"]["answer_key"], "destination")
        with self.assertRaises(ValidationError):
            self.answer(state, "scope", [])

    def test_legacy_combined_profile_survives_without_expanding_modern_profile(self):
        self.assertEqual(effective_scope({"scope": ["profile"]}), ["profile", "rules"])
        self.assertEqual(effective_scope({"scope": ["profile"], "scope_version": 2}), ["profile"])
        self.assertEqual(effective_scope({"scope": ["projects"]}), ["works"])

    def test_accepted_shortlist_blocks_destination_until_shown_and_chosen(self):
        state = self.state({"scope": ["works", "skills"], "skill_packaging": "accept",
                            "destination": {"kind": "chat", "label": "This chat"}})
        view = journey_view(state)
        self.assertEqual(view["next_action"]["action"], "discover_works")
        self.assertFalse(view["export_choices_ready"])
        with self.assertRaises(ValidationError):
            validate_journey_ready(state)
        state = self.event(state, "curation_result", self.shortlist(state))
        self.assertEqual(journey_view(state)["next_action"]["action"], "show_shortlist")
        result_hash = state["curation"]["main"]["result_hash"]
        decision = {"result_hash": result_hash, "decisions": {"idea": "keep"}, "user_evidence": "Keep this result"}
        with self.assertRaises(ValidationError):
            self.event(state, "curation_decision", decision)
        state = self.event(state, "curation_shown", {"result_hash": result_hash, "display_evidence": "Shown in host reply 12"})
        self.assertEqual(journey_view(state)["next_action"]["action"], "select_works")
        state = self.event(state, "curation_decision", decision)
        self.assertTrue(validate_journey_ready(state)["curation_ready"])
        self.assertEqual(selected_curation_items(state)["include_asset_paths"], ["template.md"])
        # A new source cannot reuse the previous approval or previously shown list.
        state = self.event(state, "register_sources", {"observations": [source("new", "other-account")]})
        self.assertEqual(journey_view(state)["next_action"]["action"], "discover_works")
        self.assertEqual(selected_curation_items(state)["status"], "not_selected")

    def test_no_candidates_requires_shown_reason_but_no_fake_selection(self):
        state = self.state({"scope": ["works"], "skill_packaging": "accept"})
        data = {"basis": journey_basis(state), "outcome": "no_candidates", "checked_sources": [state["sources"][0]["id"]],
                "candidates": [], "reason": "The supplied fictional fragment contains no reusable work"}
        state = self.event(state, "curation_result", data)
        self.assertEqual(journey_view(state)["next_action"]["action"], "show_shortlist")
        state = self.event(state, "curation_shown", {"result_hash": state["curation"]["main"]["result_hash"], "display_evidence": "Explained the checked fragment and result"})
        self.assertEqual(journey_view(state)["question"]["answer_key"], "destination")

    def test_shortlist_rejects_unknown_source_and_tampered_content(self):
        state = self.state({"scope": ["works"], "skill_packaging": "accept"})
        data = self.shortlist(state)
        data["candidates"][0]["source_refs"][0]["source_id"] = "not-a-source"
        with self.assertRaises(ValidationError):
            self.event(state, "curation_result", data)
        state = self.event(state, "curation_result", self.shortlist(state))
        state["curation"]["main"]["candidates"][0]["result"] = "Invented after verification"
        with self.assertRaises(ValidationError):
            journey_view(state)

    def test_contributor_can_own_a_separate_local_store_and_dialogue(self):
        state = create_migration({"coordinator": "local", "actors": ["local"], "sources": [source()],
                                  "participants": [{"actor": "remote-main", "role": "main"}, {"actor": "local", "role": "contributor"}]})
        view = journey_view(state)
        self.assertEqual(view["role"], "contributor")
        self.assertEqual(view["question"]["answer_key"], "scope")
        self.assertEqual(view["export_command"], "contribution-export")
        self.assertFalse(any("три" in n["message"] for n in view["notices"]))

    def test_contributor_choices_and_shown_questions_are_isolated(self):
        state = create_migration({"coordinator": "main", "actors": ["main", "helper"], "sources": [source()],
                                  "participants": [{"actor": "main", "role": "main"}, {"actor": "helper", "role": "contributor"}]})
        q = journey_view(state, "helper")["question"]
        state = self.event(state, "journey_shown", {"item_id": q["id"]}, actor="helper")
        self.assertIsNone(journey_view(state, "helper")["question"])
        self.assertIsNotNone(journey_view(state, "main")["question"])
        state = self.event(state, "answer", {"key": "scope", "value": ["rules"], "user_evidence": "Rules only for this sender"}, actor="helper")
        self.assertEqual(journey_view(state, "helper")["effective_scope"], ["rules"])
        self.assertNotIn("scope", state["answers"])

    def test_three_destinations_and_optional_notes_do_not_add_an_interview(self):
        for place in ("chat", "computer", "cloud"):
            for notes in (False, True):
                with self.subTest(place=place, notes=notes):
                    state = self.state({"scope": ["rules"], "destination": {"kind": place, "label": "Explicit chosen place"},
                                        "prepare_obsidian": notes})
                    view = validate_journey_ready(state)
                    self.assertEqual(view["prepare_obsidian"], notes)
                    self.assertNotEqual((view["question"] or {}).get("answer_key"), "obsidian")

    def test_declining_new_skills_keeps_scope_and_existing_skill_sources(self):
        state = self.state({"scope": ["works", "skills"]})
        state = self.answer(state, "skill_packaging", "decline")
        self.assertEqual(journey_view(state)["effective_scope"], ["skills", "works"])
        self.assertEqual(journey_view(state)["question"]["answer_key"], "destination")

    def test_scope_change_invalidates_a_pending_destination_question(self):
        state = self.state({"scope": ["profile"]})
        q = journey_view(state)["question"]
        state = self.event(state, "journey_shown", {"item_id": q["id"]})
        self.assertIsNotNone(journey_view(state)["awaiting_answer"])
        state = self.answer(state, "scope", ["rules"])
        view = journey_view(state)
        self.assertIsNone(view["awaiting_answer"])
        self.assertEqual(view["question"]["answer_key"], "destination")
        self.assertNotEqual(view["question"]["id"], q["id"])

    def test_same_curation_gate_enforces_helper_and_namespaced_final_packages(self):
        state = self.state({"scope": ["works"], "skill_packaging": "accept"})
        state = self.event(state, "curation_result", self.shortlist(state))
        result_hash = state["curation"]["main"]["result_hash"]
        state = self.event(state, "curation_shown", {"result_hash": result_hash, "display_evidence": "Shown in fictional reply"})
        state = self.event(state, "curation_decision", {"result_hash": result_hash, "user_evidence": "Keep the work", "decisions": {"idea": "keep"}})
        enforce_curation_selection(state, ["work-1"], ["assets/template.md"])
        with self.assertRaisesRegex(ValidationError, "missing"):
            enforce_curation_selection(state, ["work-1"], [])
        enforce_curation_selection(state, ["part:work-1"], ["assets/part/v1/template.md"],
            record_origins={"part:work-1": "work-1"}, asset_origins={"assets/part/v1/template.md": "template.md"})
        state = self.event(state, "curation_decision", {"result_hash": result_hash, "user_evidence": "Exclude the work instead", "decisions": {"idea": "exclude"}})
        enforce_curation_selection(state, [], [])
        with self.assertRaisesRegex(ValidationError, "rejected"):
            enforce_curation_selection(state, [], ["assets/template.md"])


if __name__ == "__main__":
    unittest.main()
