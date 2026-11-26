"""Source inventory versus verified packet coverage, using only fictional evidence."""
import copy
import tempfile
import unittest
import uuid
from pathlib import Path

from portable_memory.contributions import create_collection, export_contribution, receive_contribution
from portable_memory.errors import ValidationError
from portable_memory.migration import apply_migration_event, create_migration
from portable_memory.source_coverage import source_coverage_template, validate_source_coverage
from test_common_profile import memory_of, record
from test_contributions import local_review
from test_guidance import source


class SourceCoverageTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.memory = memory_of(record("preference", "A fictional preference."))
        self.packet_sources, review = local_review(self.memory)
        self.packet = self.root / "part.zip"
        export_contribution(self.memory, self.packet, participant_id="main", contribution_id="own", version=1,
                            source_ids=self.packet_sources, review=review)
        self.collection = create_collection("main", [{"actor": "main", "role": "main", "expected_parts": ["own"]}])
        self.collection = receive_contribution(self.collection, self.packet, actor="main")
        self.journey = create_migration({"coordinator": "main", "sources": [source()],
                                        "known_answers": {"scope": ["profile"]}})

    def mapped(self):
        coverage = source_coverage_template(self.journey, self.collection)
        coverage["sources"][0].update(status="received", evidence_ref="fictional:actual-source-read",
            bindings=[{"participant_id": "main", "contribution_id": "own", "source_ids": self.packet_sources,
                       "evidence_ref": "fictional:identity-confirmed-against-supplied-export"}])
        return coverage

    def add_source(self, *, verified=True):
        self.journey = apply_migration_event(self.journey, {"id": str(uuid.uuid4()), "actor": "main", "type": "register_sources",
            "data": {"observations": [source("later", "later-account", verified=verified)]}}, expected_revision=self.journey["revision"])

    def test_unchecked_template_is_not_receipt_or_user_consent(self):
        coverage = source_coverage_template(self.journey, self.collection)
        self.assertEqual(coverage["sources"][0]["status"], "pending")
        self.assertIsNone(coverage["sources"][0]["user_decision"])
        with self.assertRaises(ValidationError):
            validate_source_coverage(self.journey, self.collection, coverage)

    def test_native_context_maps_to_packet_without_fake_collected_job(self):
        self.assertEqual(self.journey["jobs"][0]["status"], "needs_input")
        result = validate_source_coverage(self.journey, self.collection, self.mapped())
        self.assertEqual(result["received_sources"], 1)
        self.assertFalse(result["partial"])

    def test_late_source_invalidates_coverage_even_with_old_complete_collection(self):
        coverage = self.mapped()
        self.add_source()
        with self.assertRaisesRegex(ValidationError, "inventory changed"):
            validate_source_coverage(self.journey, self.collection, coverage)
        newer = source_coverage_template(self.journey, self.collection)
        first = next(r for r in newer["sources"] if r["source_id"] == coverage["sources"][0]["source_id"])
        first.update(coverage["sources"][0])
        with self.assertRaises(ValidationError):
            validate_source_coverage(self.journey, self.collection, newer)

    def test_unavailable_source_requires_explicit_named_partial_choice(self):
        old = self.mapped()
        self.add_source()
        coverage = source_coverage_template(self.journey, self.collection)
        first = next(r for r in coverage["sources"] if r["source_id"] == old["sources"][0]["source_id"])
        first.update(old["sources"][0])
        missing = next(r for r in coverage["sources"] if r is not first)
        missing.update(status="unavailable", evidence_ref="fictional:source-access-failed")
        with self.assertRaisesRegex(ValidationError, "partial-source decision"):
            validate_source_coverage(self.journey, self.collection, coverage)
        missing["user_decision"] = {"user_message": "Proceed without the named later account for now", "evidence_ref": "fictional:actual-user-reply"}
        result = validate_source_coverage(self.journey, self.collection, coverage)
        self.assertTrue(result["partial"])
        self.assertEqual(result["omitted_sources"][0]["source_id"], missing["source_id"])

    def test_unknown_identity_cannot_be_called_received(self):
        self.journey = create_migration({"coordinator": "main", "sources": [source(verified=False)]})
        with self.assertRaisesRegex(ValidationError, "Resolve source identity"):
            validate_source_coverage(self.journey, self.collection, self.mapped())

    def test_unknown_packet_or_packet_source_rejected(self):
        for field, value in (("participant_id", "unreceived-helper"), ("source_ids", ["not-in-packet"])):
            coverage = self.mapped()
            coverage["sources"][0]["bindings"][0][field] = value
            with self.subTest(field=field), self.assertRaises(ValidationError):
                validate_source_coverage(self.journey, self.collection, coverage)

    def test_one_packet_source_cannot_silently_cover_distinct_accounts(self):
        self.add_source()
        coverage = self.mapped()
        coverage["sources"][1].update(status="received", evidence_ref="fictional:second-account",
                                      bindings=copy.deepcopy(coverage["sources"][0]["bindings"]))
        with self.assertRaisesRegex(ValidationError, "two distinct"):
            validate_source_coverage(self.journey, self.collection, coverage)

    def test_changed_actual_packet_is_not_saved_receipt(self):
        coverage = self.mapped()
        self.packet.write_bytes(b"changed after receipt")
        with self.assertRaises(ValidationError):
            validate_source_coverage(self.journey, self.collection, coverage)


if __name__ == "__main__":
    unittest.main()
