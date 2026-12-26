"""无生物样例的分拣关系回归，验证已授权范围、竞争候选和人员证据。"""
from pathlib import Path
from backend.tests.tempdir import temporary_directory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
import json

from backend.app.services import sorting_photos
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


class PortraitAssessmentTest(TestCase):
    def test_random_name_with_short_text_can_be_a_portrait(self):
        rows = [SimpleNamespace(text="SAMPLE WATERMARK", page=1, location=1)]
        with patch.object(sorting_photos, "has_person_photo", return_value=True):
            result = sorting_photos.portrait_assessment(
                Path("b49c9fc10d8d1a4370.jpg"), "b49c9fc10d8d1a4370.jpg", rows)
        self.assertTrue(result["is_portrait"])
        self.assertIn("short_background_text", result["basis"])
        self.assertGreaterEqual(result["confidence"], .86)

    def test_dense_text_and_identity_signals_do_not_become_portrait(self):
        with patch.object(sorting_photos, "has_person_photo", return_value=True):
            background = sorting_photos.portrait_assessment(
                Path("random.jpg"), "random.jpg",
                [SimpleNamespace(text=f"LINE {index}", page=1, location=index) for index in range(1, 7)])
            dense = sorting_photos.portrait_assessment(
                Path("random.jpg"), "random.jpg",
                [SimpleNamespace(text=f"LINE {index}", page=1, location=index) for index in range(1, 14)])
            identity = sorting_photos.portrait_assessment(
                Path("photo.jpg"), "photo.jpg",
                [SimpleNamespace(text="SOCIAL SECURITY NUMBER", page=1, location=1)])
        self.assertTrue(background["is_portrait"])
        self.assertFalse(dense["is_portrait"])
        self.assertEqual(dense["reason"], "text_density")
        self.assertFalse(identity["is_portrait"])
        self.assertEqual(identity["reason"], "identity_signals")

    def test_yunet_prefers_higher_confidence_orientation_and_keeps_group_face_count(self):
        import numpy as np
        class FakeDetector:
            def __init__(self):
                self.calls = 0
            def setInputSize(self, _size):
                pass
            def detect(self, _image):
                self.calls += 1
                if self.calls == 1:
                    return None, [[10, 10, 40, 40, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, .78]]
                if self.calls == 2:
                    return None, [[20, 20, 40, 40, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, .95]]
                return None, []
        class FakeFaceDetectorYN:
            @staticmethod
            def create(*_args, **_kwargs):
                return FakeDetector()
        class FakeCV:
            COLOR_RGB2BGR = 0
            FaceDetectorYN = FakeFaceDetectorYN
            @staticmethod
            def cvtColor(image, _code):
                return image
        faces = sorting_photos._yunet_dominant_faces(FakeCV, np.zeros((100, 100, 3), dtype=np.uint8), Path("."))
        self.assertEqual(len(faces), 1)
        self.assertEqual(tuple(faces[0][:2]), (20.0, 20.0))

    def test_yunet_relaxes_only_centered_single_portraits(self):
        import numpy as np
        # 400 × 500 画面，50 × 60 恰为 1.5%。模拟同一朝向的检测结果。
        face = (175, 120, 50, 60, .90)

        def detect(boxes, width=400, height=500):
            results = iter([boxes, [], [], []])
            detector = SimpleNamespace(setInputSize=lambda size: None,
                                       detect=lambda image: (None, next(results)))
            cv = SimpleNamespace(FaceDetectorYN=SimpleNamespace(create=lambda *args: detector),
                                 COLOR_RGB2BGR=0, cvtColor=lambda image, code: image)
            return sorting_photos._yunet_dominant_faces(
                cv, np.zeros((height, width, 3), dtype=np.uint8), Path("."))

        self.assertEqual(detect([face]), [face[:4]])
        self.assertFalse(detect([face], 500, 400))
        for boxes in ([(175, 120, 49, 60, .99)], [(175, 120, 50, 60, .89)],
                      [(20, 120, 50, 60, .98)], [(175, 400, 50, 60, .98)],
                      [face, (320, 120, 50, 60, .98)]):
            with self.subTest(boxes=boxes):
                self.assertFalse(detect(boxes))
        self.assertEqual(len(detect([face, (177, 122, 50, 60, .94)])), 1)
        self.assertEqual(len(detect([(5, 10, 100, 100, .75)], 500, 400)), 1)

    def test_haar_detection_uses_finer_scale_for_small_or_tilted_faces(self):
        calls = []
        class FakeClassifier:
            def detectMultiScale(self, _image, **kwargs):
                calls.append(kwargs)
                return []
        sorting_photos._detect_haar_faces(FakeClassifier(), None)
        self.assertEqual(calls, [{"scaleFactor": 1.05, "minNeighbors": 4, "minSize": (24, 24)}])

    def test_person_photo_detection_uses_imported_cv2_on_haar_fallback(self):
        import numpy as np
        with patch.object(sorting_photos, "image_for_face", return_value=np.zeros((20, 20, 3), dtype=np.uint8)), \
                patch.object(sorting_photos, "_model_directory", return_value=None), \
                patch.object(sorting_photos, "_haar_dominant_faces", return_value=[(1, 1, 4, 4)]):
            self.assertTrue(sorting_photos.has_person_photo(Path("portrait.PNG")))

    def test_overlapping_same_face_boxes_are_merged_before_group_check(self):
        faces = [(10, 10, 100, 100), (18, 12, 102, 104), (320, 200, 100, 100)]
        merged = sorting_photos._merge_overlapping_faces(faces)
        self.assertEqual(len(merged), 2)
        self.assertIn((18, 12, 102, 104), merged)
        self.assertNotIn((10, 10, 100, 100), merged)

    def test_one_eye_verified_face_resolves_haar_false_positive_but_keeps_group(self):
        faces = [(1, 1, 40, 40), (60, 60, 40, 40)]
        self.assertEqual(sorting_photos._prefer_single_eye_verified_face(faces, [0, 2]), [faces[1]])
        self.assertEqual(sorting_photos._prefer_single_eye_verified_face(faces, [2, 0]), [faces[0]])
        self.assertEqual(sorting_photos._prefer_single_eye_verified_face(faces, [2, 2]), faces)
        self.assertEqual(sorting_photos._prefer_single_eye_verified_face(faces, [0, 0]), faces)

    def test_only_one_dominant_face_counts(self):
        import numpy as np
        image = np.zeros((100, 100, 3), dtype=np.uint8)
        self.assertEqual(len(sorting_photos._dominant_faces(
            image, [(10, 10, 40, 40)])), 1)
        self.assertEqual(len(sorting_photos._dominant_faces(
            image, [(10, 10, 40, 40), (55, 55, 40, 40)])), 2)
        self.assertEqual(len(sorting_photos._dominant_faces(
            image, [(10, 10, 10, 10)])), 0)
