"""A chosen place is distinct from a prepared file or an actual delivery."""
import copy
import hashlib
import tempfile
import unittest
from pathlib import Path

from portable_memory.destinations import destination_missing, normalize_destination
from portable_memory.errors import ValidationError
from portable_memory.workflow import verify_user_delivery


class DestinationGateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.file = self.root / "export.zip"
        self.file.write_bytes(b"fictional prepared package")

    def receipt(self, destination, method, **extra):
        row = {"path": str(self.file), "sha256": hashlib.sha256(self.file.read_bytes()).hexdigest(),
               "method": method, "locator": str(self.file), "evidence_ref": "fictional:actual-tool-result",
               "accessible": True, **extra}
        receipt = {"format": "portable-user-delivery", "overview_basis": "fictional-reviewed-overview",
                   "destination": normalize_destination(destination), "files": [row]}
        return {"delivery_template": copy.deepcopy(receipt)}, receipt

    def test_generic_local_label_does_not_answer_the_folder_question(self):
        self.assertEqual(destination_missing({"kind": "folder", "label": "Chosen folder"}), ["path"])
        with self.assertRaisesRegex(ValidationError, "path"):
            normalize_destination({"kind": "computer", "label": "Somewhere on this computer"})
        self.assertEqual(normalize_destination({"kind": "computer", "label": str(self.root)}),
                         {"kind": "computer", "path": str(self.root)})

    def test_cloud_requires_both_service_and_folder(self):
        self.assertEqual(destination_missing({"kind": "cloud", "label": "My cloud"}), ["provider", "folder"])
        self.assertEqual(destination_missing({"kind": "drive", "label": "Google Drive", "provider": "google_drive"}), ["folder"])
        route = {"kind": "cloud", "label": "Chosen folder", "provider": "google_drive", "resource_id": "google_drive::fictional::folder-1"}
        self.assertEqual(normalize_destination(route)["folder"], route["resource_id"])

    def test_chat_needs_no_irrelevant_path_question(self):
        self.assertEqual(normalize_destination({"kind": "upload", "label": "Current chat"}), {"kind": "chat"})
        result, receipt = self.receipt({"kind": "chat"}, "chat_attachment", locator="fictional:attachment-1")
        self.assertEqual(verify_user_delivery(result, receipt)["files"], 1)

    def test_local_preparation_does_not_count_as_chosen_cloud_or_chat_delivery(self):
        destinations = [{"kind": "chat"}, {"kind": "cloud", "provider": "google_drive", "folder": "folder-1"}]
        for destination in destinations:
            with self.subTest(destination=destination):
                result, receipt = self.receipt(destination, "local_file")
                with self.assertRaisesRegex(ValidationError, "method differs"):
                    verify_user_delivery(result, receipt)

    def test_local_delivery_must_be_in_chosen_folder_with_matching_contents(self):
        destination = {"kind": "computer", "path": str(self.root)}
        result, receipt = self.receipt(destination, "local_file")
        self.assertEqual(verify_user_delivery(result, receipt)["files"], 1)
        different = self.root / "different.zip"
        different.write_bytes(b"not the exported package")
        receipt["files"][0]["locator"] = str(different)
        with self.assertRaisesRegex(ValidationError, "differs from the prepared"):
            verify_user_delivery(result, receipt)
        result, receipt = self.receipt({"kind": "computer", "path": str(self.root / "other-folder")}, "local_file")
        with self.assertRaisesRegex(ValidationError, "outside the chosen"):
            verify_user_delivery(result, receipt)

    def test_cloud_receipt_must_bind_service_and_folder(self):
        destination = {"kind": "cloud", "provider": "google_drive", "folder": "folder-1"}
        result, receipt = self.receipt(destination, "cloud_verified", locator="fictional:remote-file-1",
                                       provider="yandex_disk", folder="folder-1")
        with self.assertRaisesRegex(ValidationError, "chosen provider and folder"):
            verify_user_delivery(result, receipt)
        receipt["files"][0]["provider"] = "google_drive"
        receipt["files"][0]["folder"] = "folder-2"
        with self.assertRaisesRegex(ValidationError, "chosen provider and folder"):
            verify_user_delivery(result, receipt)
        receipt["files"][0]["folder"] = "folder-1"
        self.assertEqual(verify_user_delivery(result, receipt)["files"], 1)

    def test_receipt_cannot_switch_destination_after_review(self):
        result, receipt = self.receipt({"kind": "chat"}, "local_file")
        receipt["destination"] = {"kind": "computer", "path": str(self.root)}
        with self.assertRaisesRegex(ValidationError, "differs from the reviewed"):
            verify_user_delivery(result, receipt)

    def test_legacy_report_without_chosen_destination_needs_refresh(self):
        result, receipt = self.receipt({"kind": "chat"}, "chat_attachment")
        del result["delivery_template"]["destination"]
        with self.assertRaisesRegex(ValidationError, "destination details"):
            verify_user_delivery(result, receipt)


if __name__ == "__main__":
    unittest.main()
