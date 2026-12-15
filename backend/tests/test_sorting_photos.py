"""无生物样例的分拣关系回归，验证已授权范围、竞争候选和人员证据。"""
from pathlib import Path
from backend.tests.tempdir import temporary_directory
from unittest import TestCase
import json

from backend.app.services.sorting_photos import associate_photos, unique_match


class SortingPhotosTest(TestCase):
    def test_requires_unique_reliable_match(self):
        self.assertIsNone(unique_match([(.58, "first")]))
        self.assertIsNone(unique_match([(.78, "first"), (.70, "second")]))
        self.assertEqual(unique_match([(.78, "first"), (.61, "second")]), "first")

    def test_match_needs_approved_photo_and_linked_identity(self):
        with temporary_directory() as temp:
            root = Path(temp)
            photo = {"kind": "person_photo", "id": "D0001", "sha256": "photo", "pages": 1}
            identity = {"kind": "license", "id": "D0002", "sha256": "identity", "pages": 1}
            docs = [photo, identity]
            groups = {"C001": {"documents": [identity["id"]]}}

            class FakeMatcher:
                def __init__(self, _):
                    pass

                def feature(self, path, pages):
                    return (path, pages, [.1, .1, .5, .5])

                def score(self, *_):
                    return .88

            def run():
                associate_photos(docs, groups, lambda doc: doc["id"], root, "source", FakeMatcher)

            run()
            self.assertEqual(photo["review_reason"], "photo_not_approved")
            (root / "photo-match-approved.json").write_text(json.dumps([{
                "batch": "source", "approval_ref": "test-only", "photos": ["photo"], "identities": ["identity"],
            }]), encoding="utf-8")
            run()
            self.assertEqual(photo["review_reason"], "photo_no_linked_identity")
            identity["association"] = {"basis": "located_person_relationship", "group": "C001", "proofs": ["D0003"]}
            run()
            self.assertEqual(photo["association"]["proofs"], ["D0002", "D0003"])
            self.assertIn("D0001", groups["C001"]["documents"])
