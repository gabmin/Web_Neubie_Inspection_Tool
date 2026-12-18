"""qc 출력 → 섹션별 통과/불합격 요약 (docs/QC_OUTPUT.md의 규칙).

정상 샘플만 보고 만든 규칙이다. 모르는 형식의 줄은 판정하지 않고(ok=None) 그대로 둔다.
"""

import re
from dataclasses import asdict, dataclass, field

from app.inspection.parsers import strip_ansi

_BAR_RE = re.compile(r"^={10,}$")
_TITLE_RE = re.compile(r"^(?P<title>.+?)\s*\.\s*\.\s*$")
_BOOL_RE = re.compile(r"^(?P<label>.*?)\s*:?\s*(?P<value>True|False)$")
_SERVICE_RE = re.compile(
    r"^(?P<board>\S+)\s*:\s*(?P<service>\S+)\s+\[정상상태\]\s*(?P<normal>\S+)\s+\[현재상태\]\s*(?P<current>\S+)"
    r"(?:\s+\[(?P<note>[^\]]+)\])?$"
)
# R3 qc는 자기가 일부러 멈춘 서비스에 "[QC 예외]"를 붙인다 → 상태가 달라도 통과로 본다
_EXEMPT_NOTE = "QC 예외"
# 판정 대상이 아닌 잡음 줄
_NOISE_RE = re.compile(
    r"^(found device-manager\.yaml|\[INFO\]|.*DeprecationWarning|from pkg_resources|Gtk-Message)"
)


@dataclass
class QcItem:
    label: str
    ok: bool | None  # None = 판정 없음 (자유 텍스트)
    detail: str = ""


@dataclass
class QcSection:
    title: str
    items: list[QcItem] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return all(item.ok is not False for item in self.items)


@dataclass
class QcSummary:
    sections: list[QcSection] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return bool(self.sections) and all(s.ok for s in self.sections)

    @property
    def failed_items(self) -> list[tuple[str, QcItem]]:
        return [(s.title, i) for s in self.sections for i in s.items if i.ok is False]

    def to_dict(self) -> dict:
        return {
            "ok": self.ok,
            "sections": [{**asdict(s), "ok": s.ok} for s in self.sections],
        }


def parse_qc_output(lines: list[str], exempt_services=()) -> QcSummary:
    """exempt_services: 상태가 달라도 통과로 보고 "QC 예외"로 표시할 서비스 (config/models.yaml)."""
    exempt = set(exempt_services)
    summary = QcSummary()
    plain = [strip_ansi(line).strip() for line in lines]
    current: QcSection | None = None
    i = 0
    while i < len(plain):
        line = plain[i]
        # 제목은 ===== 줄 사이에 있다
        if _BAR_RE.match(line) and i + 2 < len(plain) and _BAR_RE.match(plain[i + 2]):
            title_line = plain[i + 1]
            m = _TITLE_RE.match(title_line)
            current = QcSection(m.group("title") if m else title_line)
            summary.sections.append(current)
            i += 3
            continue
        i += 1
        if not line or _BAR_RE.match(line) or current is None or _NOISE_RE.match(line):
            continue
        if m := _SERVICE_RE.match(line):
            note = m.group("note")
            if m.group("normal") != m.group("current") and not note and m.group("service") in exempt:
                note = _EXEMPT_NOTE
            ok = m.group("normal") == m.group("current") or note == _EXEMPT_NOTE
            detail = f"정상상태 {m.group('normal')} / 현재상태 {m.group('current')}"
            current.items.append(QcItem(
                f"{m.group('board')} : {m.group('service')}", ok, f"{detail} [{note}]" if note else detail,
            ))
        elif m := _BOOL_RE.match(line):
            current.items.append(QcItem(m.group("label") or current.title, m.group("value") == "True"))
        else:
            current.items.append(QcItem(line, None))
    # 머리글만 있고 결과 줄이 없는 절은 점검이 안 된 것이다 (실제 R3, 2026-12-11: 보드·카메라·인터넷·센서 절이
    # 비어 있었는데 통과로 판정됐다) → 불합격으로 본다
    for sec in summary.sections:
        if not sec.items:
            sec.items.append(QcItem("결과 없음", False, "이 항목의 점검 결과가 나오지 않았습니다"))
    return summary
