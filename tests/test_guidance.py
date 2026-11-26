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
from portable_memory.guidance import journey_view, render_journey_view, validate_journey_ready
from portable_memory.migration import MigrationStore, apply_migration_event, create_migration, effective_scope, journey_basis
from portable_memory.curation import enforce_curation_selection, selected_curation_items
from tests.journey_fixtures import with_user_choices


def source(oid="web", resource="history", interface="web", verified=True):
    return {"id": oid, "label": resource, "kind": "history",
            "identity": {"namespace": "test", "account_id": "fictional", "workspace_id": "personal", "resource_id": resource} if verified else None,
            "identity_evidence": "Fictional identity confirmed in test" if verified else None,
            "surface": {"agent_id": "agent", "product": "ChatGPT", "interface": interface},
            "selected": True, "input": None}


class GuidedJourneyTests(unittest.TestCase):
    def state(self, answers=None, sources=None):
        return create_migration(with_user_choices({"coordinator": "main", "actors": ["main", "source-agent"],
                                 "known_answers": answers or {}, "sources": sources if sources is not None else [source()]}))

    def event(self, state, kind, data, actor="main"):
        return apply_migration_event(state, {"id": str(uuid.uuid4()), "actor": actor, "type": kind, "data": data}, expected_revision=state["revision"])

    def answer(self, state, key, value):
        return self.event(state, "answer", {"key": key, "value": value,
            "user_text": "Fictional user chooses " + key + ": " + json.dumps(value), "user_evidence": "synthetic:user-answer"})

    def test_unknown_role_blocks_material_choices_even_with_populated_config(self):
        state = create_migration({"coordinator": "main", "sources": [source()],
            "known_answers": {"scope": ["profile"], "destination": {"kind": "chat", "label": "Chat"}}})
        view = journey_view(state)
        self.assertEqual(view["role"], "unknown")
        self.assertEqual(view["question"]["answer_key"], "role_choice")
        self.assertEqual(view["automatic_actions"], [])
        self.assertEqual(view["notices"], [])
        self.assertFalse(view["export_choices_ready"])
        self.assertEqual(view["known_choices"], {})
        self.assertIn("scope", view["unconfirmed_choices"])
        with self.assertRaises(ValidationError):
            validate_journey_ready(state)
        with self.assertRaises(ValidationError):
            self.answer(state, "scope", ["profile"])

    def test_participant_settings_alone_do_not_prove_the_users_role_choice(self):
        state = create_migration({"coordinator": "main", "participants": [{"actor": "main", "role": "main"}],
                                  "sources": [source()]})
        self.assertEqual(journey_view(state)["role"], "unknown")
        with self.assertRaises(ValidationError):
            self.event(state, "role_choice", {"mode": "single_sender"})
        state = self.event(state, "role_choice", {"mode": "single_sender", "user_text": "Only this agent", "evidence": "message:1"})
        self.assertEqual(journey_view(state)["question"]["answer_key"], "scope")

    def test_pending_role_waits_without_offering_material_processing(self):
        state = create_migration({"coordinator": "main", "sources": [source()]})
        q = journey_view(state)["question"]
        state = self.event(state, "journey_shown", {"item_id": q["id"]})
        view = journey_view(state)
        self.assertIsNone(view["question"])
        self.assertEqual(view["next_action"]["action"], "await_answer")
        self.assertEqual(view["awaiting_answer"]["answer_key"], "role_choice")
        self.assertIn("пока не перехожу", render_journey_view(view))

    def test_main_role_requires_the_other_senders_before_materials(self):
        state = create_migration(with_user_choices({"coordinator": "main", "sources": [source()]}, mode="main"))
        self.assertEqual(journey_view(state)["role"], "main")
        self.assertEqual(journey_view(state)["question"]["answer_key"], "participating_agents")
        self.assertFalse(journey_view(state)["export_choices_ready"])
        state = self.event(state, "participants", {"participants": [{"actor": "main", "role": "main"}, {"actor": "Claude work", "role": "contributor"}],
            "user_text": "This agent combines its part with work Claude", "user_evidence": "message:2"})
        self.assertEqual(journey_view(state)["question"]["answer_key"], "scope")

    def test_contributor_can_select_role_then_name_external_main(self):
        state = create_migration(with_user_choices({"coordinator": "main", "sources": [source()]}, mode="contributor"))
        self.assertEqual(journey_view(state)["question"]["answer_key"], "participating_agents")
        state = self.event(state, "participants", {"participants": [{"actor": "ChatGPT personal", "role": "main"}, {"actor": "main", "role": "contributor"}],
            "user_text": "Give your part to personal ChatGPT", "user_evidence": "message:2"})
        self.assertEqual(journey_view(state)["role"], "contributor")
        self.assertEqual(journey_view(state)["export_command"], "contribution-export")

    def test_resume_does_not_reinterpret_old_default_role_as_user_choice(self):
        state = self.state({"scope": ["rules"]})
        state.pop("role_confirmations")
        state.pop("participants")
        view = journey_view(state)
        self.assertEqual(view["question"]["answer_key"], "role_choice")
        self.assertEqual(view["known_choices"]["scope"], ["rules"])
        state = self.event(state, "role_choice", {"mode": "single_sender", "user_text": "Only this agent", "evidence": "message:resume"})
        self.assertEqual(journey_view(state)["question"]["answer_key"], "destination")

    def test_assumed_answers_are_not_consent_and_actual_choices_are_hash_bound(self):
        config = with_user_choices({"coordinator": "main", "sources": [source()], "known_answers": {"scope": ["profile"]}})
        config.pop("known_answers_evidence")
        state = create_migration(config)
        self.assertEqual(journey_view(state)["question"]["answer_key"], "scope")
        with self.assertRaises(ValidationError):
            self.event(state, "answer", {"key": "scope", "value": ["rules"]})
        state = self.answer(state, "scope", ["rules"])
        self.assertEqual(journey_view(state)["question"]["answer_key"], "destination")
        state["answers"]["scope"] = ["profile", "rules", "works", "skills"]
        self.assertEqual(journey_view(state)["question"]["answer_key"], "scope")

    def test_unbound_legacy_answer_needs_original_message_re_recorded_not_invented(self):
        state = self.state({"scope": ["rules"]})
        state["choice_evidence"]["main"]["scope"] = {"source": "user_answer", "evidence": "Original user message: rules only"}
        self.assertEqual(journey_view(state)["question"]["answer_key"], "scope")
        state["choice_evidence"]["main"]["scope"]["source"] = "caller_answer"
        self.assertEqual(journey_view(state)["question"]["answer_key"], "scope")
        state = self.answer(state, "scope", ["rules"])
        self.assertEqual(journey_view(state)["question"]["answer_key"], "destination")

    def test_scope_schema_cannot_be_removed_or_changed_to_expand_profile(self):
        for change in ("remove", "legacy", "remove_binding"):
            with self.subTest(change=change):
                state = self.state({"scope": ["profile"]})
                if change == "remove":
                    state["answers"].pop("scope_version")
                elif change == "legacy":
                    state["answers"]["scope_version"] = 1
                else:
                    state["choice_evidence"]["main"]["scope"].pop("scope_version")
                self.assertEqual(journey_view(state)["question"]["answer_key"], "scope")
                self.assertEqual(journey_view(state)["effective_scope"], [])

    def test_switching_pending_main_to_contributor_displays_changed_roster_question(self):
        state = create_migration(with_user_choices({"coordinator": "main"}, mode="main"))
        previous = journey_view(state)["question"]
        state = self.event(state, "journey_shown", {"item_id": previous["id"]})
        state = self.event(state, "role_choice", {"mode": "contributor", "user_text": "Actually prepare just your part", "evidence": "message:3"})
        current = journey_view(state)["question"]
        self.assertIsNotNone(current)
        self.assertNotEqual(previous["id"], current["id"])
        self.assertEqual(current["title"], "Кому передадим подготовленную часть?")

    def test_no_sources_or_missing_desktop_locations_prevent_ready(self):
        for sources in ([], [source("desktop", interface="desktop")]):
            with self.subTest(sources=sources):
                state = self.state({"scope": ["profile"], "destination": {"kind": "chat", "label": "Chat"}}, sources)
                self.assertFalse(journey_view(state)["export_choices_ready"])
                with self.assertRaises(ValidationError):
                    validate_journey_ready(state)

    def test_unknown_desktop_location_does_not_count_as_completed_inventory(self):
        desktop = source("desktop", interface="desktop")
        state = self.state({"scope": ["profile"], "destination": {"kind": "chat", "label": "Chat"}}, [desktop])
        previous = journey_view(state)["question"]
        state = self.event(state, "journey_shown", {"item_id": previous["id"]})
        desktop["locations"] = [{"kind": "unknown", "label": "Location not yet clarified", "access": "unknown"}]
        state = self.event(state, "register_sources", {"observations": [desktop]})
        view = journey_view(state)
        self.assertFalse(view["export_choices_ready"])
        self.assertFalse(view["source_locations"][0]["inventory_checked"])
        self.assertEqual(view["question"]["answer_key"], "source_locations")
        self.assertNotEqual(view["question"]["id"], previous["id"])
        desktop["locations"] = [{"kind": "account", "label": "Only the account history", "access": "unknown"}]
        with self.assertRaises(ValidationError):
            self.event(state, "source_locations", {"source_id": state["sources"][0]["id"], "locations": desktop["locations"]})
        state = self.event(state, "source_locations", {"source_id": state["sources"][0]["id"],
            "locations": desktop["locations"], "user_text": "Only the account history; no extra folders", "user_evidence": "message:4"})
        self.assertTrue(journey_view(state)["export_choices_ready"])

    def test_destination_choice_requires_actionable_location_and_new_question_id(self):
        state = self.state({"scope": ["profile"]})
        initial = journey_view(state)["question"]
        state = self.event(state, "journey_shown", {"item_id": initial["id"]})
        state = self.answer(state, "destination", {"kind": "cloud", "label": "My drive"})
        view = journey_view(state)
        self.assertEqual(view["question"]["answer_key"], "destination")
        self.assertEqual(set(view["question"]["missing_fields"]), {"provider", "folder"})
        self.assertNotEqual(initial["id"], view["question"]["id"])
        self.assertFalse(view["export_choices_ready"])

    def test_declining_new_skills_is_not_worded_as_declining_work_discovery(self):
        question = journey_view(self.state({"scope": ["works", "skills"]}))["question"]
        decline = next(o for o in question["options"] if o["value"] == "decline")
        self.assertIn("Без подборки", decline["label"])
        self.assertNotIn("без новых навыков", decline["label"])
        self.assertIn("отдельно по каждому кандидату", question["why"])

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
        state = self.event(state, "participants", {"participants": [{"actor": "main", "role": "main"}, {"actor": "source-agent", "role": "contributor"}], "user_text": "Main will combine this and a second sender's export", "user_evidence": "synthetic:roster-message"})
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
        state = create_migration(with_user_choices({"coordinator": "local", "actors": ["local"], "sources": [source()],
                                  "participants": [{"actor": "remote-main", "role": "main"}, {"actor": "local", "role": "contributor"}]}, mode="contributor"))
        view = journey_view(state)
        self.assertEqual(view["role"], "contributor")
        self.assertEqual(view["question"]["answer_key"], "scope")
        self.assertEqual(view["export_command"], "contribution-export")
        self.assertFalse(any("три" in n["message"] for n in view["notices"]))

    def test_contributor_choices_and_shown_questions_are_isolated(self):
        state = create_migration({"coordinator": "main", "actors": ["main", "helper"], "sources": [source()],
                                  "participants": [{"actor": "main", "role": "main"}, {"actor": "helper", "role": "contributor"}]})
        state = self.event(state, "participants", {"participants": state["participants"],
            "user_text": "Main combines; helper prepares its part", "user_evidence": "synthetic:roster"})
        q = journey_view(state, "helper")["question"]
        state = self.event(state, "journey_shown", {"item_id": q["id"]}, actor="helper")
        self.assertIsNone(journey_view(state, "helper")["question"])
        self.assertIsNotNone(journey_view(state, "main")["question"])
        state = self.event(state, "answer", {"key": "scope", "value": ["rules"], "user_text": "Rules only for this sender", "user_evidence": "synthetic:helper-message"}, actor="helper")
        self.assertEqual(journey_view(state, "helper")["effective_scope"], ["rules"])
        self.assertNotIn("scope", state["answers"])

    def test_three_destinations_and_optional_notes_do_not_add_an_interview(self):
        for place in ("chat", "computer", "cloud"):
            for notes in (False, True):
                with self.subTest(place=place, notes=notes):
                    destination = {"kind": place, "label": "Explicit chosen place"}
                    if place == "computer":
                        destination["path"] = str(Path(tempfile.gettempdir()).resolve())
                    elif place == "cloud":
                        destination.update(provider="Google Drive", folder="Fictional transfer")
                    state = self.state({"scope": ["rules"], "destination": destination,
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
