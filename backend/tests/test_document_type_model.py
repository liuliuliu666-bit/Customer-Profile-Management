"""本地文档模型与护照模型回退链路回归。"""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from backend.app.services import demo, document_type_model, intake_rules


class DocumentTypeModelTest(TestCase):
    def test_feature_vector_is_deterministic_and_normalized(self):
        rows = [SimpleNamespace(text="UNITED STATES OF AMERICA"),
                SimpleNamespace(text="SIGNATURE OF BEARER / SIGNATURE DU TITULAIRE"),
                SimpleNamespace(text="P<USAEXAMPLE<<TESTER")]
        first = document_type_model.feature_vector(rows)
        second = document_type_model.feature_vector(rows)
        self.assertEqual(first.shape, (document_type_model.FEATURE_DIM,))
        self.assertEqual(first.dtype, "float32")
        self.assertTrue((first == second).all())
        self.assertAlmostEqual(float((first * first).sum()) ** .5, 1.0, places=5)

    def test_missing_model_is_noop(self):
        rows = [demo.Region("RANDOM PAGE", 1, 1), demo.Region("UNITED STATES OF AMERICA", 1, 2)]
        with patch.object(document_type_model, "model_directory", return_value=None):
            self.assertIsNone(document_type_model.passport_decision(rows))

    def test_classifier_can_use_local_passport_model_on_unclassified_page(self):
        rows = [demo.Region("RANDOM PAGE", 1, 1), demo.Region("UNITED STATES OF AMERICA", 1, 2),
                demo.Region("DATE OF ISSUE", 1, 3), demo.Region("04 JAN 2024", 1, 4)]
        decision = {"passport": True, "probability": .97, "threshold": .9, "model_version": 1}
        with patch.object(document_type_model, "passport_decision", return_value=decision):
            kind, _, route, _ = intake_rules.classify(rows, "random-image.png")
        self.assertEqual(kind, "passport")
        self.assertEqual(route["rule"], "passport_us")
        self.assertEqual(route["model_passport_probability"], .97)

    def test_model_negative_keeps_rule_fallback(self):
        rows = [demo.Region("RANDOM PAGE", 1, 1)]
        decision = {"passport": False, "probability": .2, "threshold": .9, "model_version": 1}
        with patch.object(document_type_model, "passport_decision", return_value=decision):
            kind, _, _, _ = intake_rules.classify(rows, "random-image.png")
        self.assertEqual(kind, "other")
