"""用本地 fake 验证两类 Agent 的调用、证据边界与失败恢复。"""
from pathlib import Path
from threading import Event
from unittest import TestCase

from backend.app.agents.recognition import Candidate, Document, Evidence, Finding, ReviewAgents, VisionRequest


class RecognitionAgentTest(TestCase):
    request = VisionRequest("SYN-1", (Document(1, Path("synthetic.pdf"), 2),), ("company.name",))
    rules = (Candidate("SYN-1", "company.name", "EXAMPLE LLC", (Evidence(1, 1),)),)
    proposed = Candidate("SYN-1", "company.name", "OTHER EXAMPLE LLC", (Evidence(1, 2, (0.1, 0.2, 0.5, 0.4)),))

    def test_both_providers_and_independent_enablement(self):
        def vision(request):
            self.assertEqual(request, self.request)
            return (self.proposed,)

        def validate(request):
            self.assertEqual(request.candidates, self.rules + (self.proposed,))
            return (Finding("company.name", (0, 1), "正文有两个候选", "查看第二页"),)

        result = ReviewAgents(vision, validate).review(self.request, self.rules)
        self.assertEqual((result.vision, result.validation, result.visual_count), ("ok", "ok", 1))
        self.assertEqual(result.findings[0].candidate_indices, (0, 1))
        self.assertEqual(ReviewAgents(vision).review(self.request, self.rules).validation, "disabled")
        validation_only = ReviewAgents(validator=lambda req: () if req.candidates == self.rules else None)
        self.assertEqual(validation_only.review(self.request, self.rules).validation, "ok")
        self.assertEqual(ReviewAgents().review(self.request, self.rules).candidates, self.rules)

    def test_timeout_and_unavailability_are_bounded_for_either_stage(self):
        release = Event()
        self.addCleanup(release.set)

        def blocked(_):
            release.wait(2)
            return ()

        def unavailable(_):
            raise ConnectionError("synthetic provider unavailable")

        for vision, validation, expected in (
            (blocked, unavailable, ("timeout", "unavailable")),
            (unavailable, blocked, ("unavailable", "timeout")),
        ):
            agents = ReviewAgents(vision, validation, vision_timeout=0.01, validation_timeout=0.01)
            result = agents.review(self.request, self.rules)
            self.assertEqual((result.vision, result.validation), expected)
            self.assertEqual(result.candidates, self.rules)
            again = agents.review(self.request, self.rules)
            self.assertEqual((again.vision, again.validation), ("unavailable", "unavailable"))

    def test_cross_case_or_unlocated_candidate_and_invalid_finding_are_rejected(self):
        for candidate in (
            Candidate("SYN-OTHER", "company.name", "OTHER", (Evidence(1, 1),)),
            Candidate("SYN-1", "company.name", "OTHER", (Evidence(2, 1),)),
            Candidate("SYN-1", "company.name", "OTHER", (Evidence(1, 3),)),
            Candidate("SYN-1", "company.name", "OTHER", (Evidence(1, 1, (0.9, 0, 0.1, 1)),)),
        ):
            result = ReviewAgents(lambda _: (candidate,), lambda _: (
                Finding("company.name", (2,), "无来源", "待复核"),
            )).review(self.request, self.rules)
            self.assertEqual((result.vision, result.validation), ("unavailable", "unavailable"))
            self.assertEqual(result.candidates, self.rules)
