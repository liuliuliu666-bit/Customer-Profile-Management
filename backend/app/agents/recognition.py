"""识别 Worker 的两个可选 Agent 端口：视觉候选与候选校验。

调用方只传当前档案已授权的材料。适配器输出结构化建议，无档案写权限。
两个端口各有超时和并发边界，默认无适配器，不加载模型或外部服务。
"""
from concurrent.futures import Future, TimeoutError
from dataclasses import dataclass
from pathlib import Path
from threading import Lock, Thread
from typing import Callable, Generic, Literal, Protocol, TypeVar


@dataclass(frozen=True)
class Document:
    id: int
    original: Path
    pages: int
    max_text_line: int = 0
    page_number: int | None = None
    page_image: bytes | None = None  # 云适配器只接受已校验的脱敏裁图
    page_region: tuple[float, float, float, float] | None = None


@dataclass(frozen=True)
class Evidence:
    document_id: int
    page: int
    bbox: tuple[float, float, float, float] | None = None
    line: int | None = None


@dataclass(frozen=True)
class Candidate:
    case_no: str
    field_key: str
    value: str
    evidence: tuple[Evidence, ...]
    role: str = "subject"


@dataclass(frozen=True)
class VisionRequest:
    case_no: str
    documents: tuple[Document, ...]
    field_keys: tuple[str, ...]
    context: tuple[str, ...] = ()


@dataclass(frozen=True)
class ValidationRequest:
    case_no: str
    candidates: tuple[Candidate, ...]  # 先是规则候选，再是视觉候选


@dataclass(frozen=True)
class Finding:
    field_key: str
    candidate_indices: tuple[int, ...]
    basis: str
    recommendation: str


class VisionProvider(Protocol):
    def __call__(self, request: VisionRequest) -> tuple[Candidate, ...]: ...


class ValidationProvider(Protocol):
    def __call__(self, request: ValidationRequest) -> tuple[Finding, ...]: ...


Status = Literal["disabled", "ok", "timeout", "unavailable"]
Input = TypeVar("Input")
Output = TypeVar("Output")


class Stage(Generic[Input, Output]):
    """限制单个适配器最多一个在途调用，防止超时的任务持续堆积线程。

    超时后立即回到 OCR 流程。Python 无法中断任意阻塞线程，因此适配器
    仍应设置自己的网络截止时间。迟到的结果不会回写档案。
    """

    def __init__(self, provider: Callable[[Input], Output] | None, timeout: float):
        self.provider = provider
        self.timeout = timeout
        self.lock = Lock()
        self.pending: Future[Output] | None = None

    def call(self, request: Input) -> tuple[Status, Output | None]:
        if self.provider is None:
            return "disabled", None
        with self.lock:
            if self.pending and not self.pending.done():
                return "unavailable", None
            future = self.pending = Future()
            try:
                Thread(target=self._invoke, args=(self.provider, request, future), daemon=True).start()
            except RuntimeError:
                future.cancel()
                return "unavailable", None
        try:
            return "ok", future.result(timeout=self.timeout)
        except TimeoutError:
            return "timeout", None
        except Exception:
            # 异常中可能含原文、路径、凭据或厂商回包，只返回可公开状态。
            return "unavailable", None

    @staticmethod
    def _invoke(provider, request, future):
        try:
            result = provider(request)
        except Exception as exc:
            future.set_exception(exc)
        else:
            future.set_result(result)


@dataclass(frozen=True)
class Review:
    vision: Status
    validation: Status
    candidates: tuple[Candidate, ...]
    visual_count: int
    findings: tuple[Finding, ...]


class ReviewAgents:
    def __init__(self, vision: VisionProvider | None = None, validator: ValidationProvider | None = None,
                 *, vision_timeout: float = 2, validation_timeout: float = 2):
        self.vision = Stage(vision, vision_timeout)
        self.validator = Stage(validator, validation_timeout)

    def review(self, request: VisionRequest, rules: tuple[Candidate, ...]) -> Review:
        vision_status, suggested = self.vision.call(request)
        if vision_status == "ok" and not self.valid_candidates(request, suggested):
            vision_status, suggested = "unavailable", None
        candidates = rules + (suggested or ())
        validation_status, findings = self.validator.call(ValidationRequest(request.case_no, candidates))
        if validation_status == "ok" and not self.valid_findings(candidates, findings):
            validation_status, findings = "unavailable", None
        return Review(vision_status, validation_status, candidates, len(suggested or ()), findings or ())

    @staticmethod
    def valid_candidates(request, candidates):
        docs = {doc.id: doc for doc in request.documents}
        return isinstance(candidates, tuple) and len(candidates) <= 100 and all(
            isinstance(candidate, Candidate) and candidate.case_no == request.case_no and
            candidate.field_key in request.field_keys and isinstance(candidate.value, str) and
            0 < len(candidate.value.strip()) <= 300 and isinstance(candidate.evidence, tuple) and
            0 < len(candidate.evidence) <= 16 and
            all(ReviewAgents.valid_evidence(docs, item) for item in candidate.evidence)
            for candidate in candidates
        )

    @staticmethod
    def valid_evidence(docs, item):
        if not isinstance(item, Evidence) or type(item.document_id) is not int or type(item.page) is not int:
            return False
        doc = docs.get(item.document_id)
        if not doc or not 1 <= item.page <= doc.pages:
            return False
        if item.line is not None:
            return (type(item.line) is int and 1 <= item.line <= doc.max_text_line and
                    item.page == 1 and item.bbox is None)
        if item.bbox is None:
            return not doc.max_text_line
        if doc.max_text_line or not isinstance(item.bbox, tuple) or len(item.bbox) != 4:
            return False
        left, top, right, bottom = item.bbox
        return (all(type(n) in (float, int) for n in item.bbox) and
                0 <= left < right <= 1 and 0 <= top < bottom <= 1)

    @staticmethod
    def valid_findings(candidates, findings):
        return isinstance(findings, tuple) and len(findings) <= 100 and all(
            isinstance(finding, Finding) and isinstance(finding.candidate_indices, tuple) and
            0 < len(finding.candidate_indices) <= 20 and
            all(type(i) is int and 0 <= i < len(candidates) and candidates[i].field_key == finding.field_key
                for i in finding.candidate_indices) and
            all(isinstance(value, str) and 0 < len(value.strip()) <= 500
                for value in (finding.basis, finding.recommendation))
            for finding in findings
        )
