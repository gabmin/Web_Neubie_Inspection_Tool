"""결과 PDF (CLAUDE.md 5.3, 5.5). 기존 툴의 "스크린샷 찍기"를 대신한다.

내용: 점검 정보·판정 요약 → 단계별 결과 → QC 불합격 항목 → 녹화 결과 → 카메라 대표 프레임
→ QC 항목별 결과 → QC 원본 출력(색상 유지). 중요한 것을 앞에 둔다.
한글 폰트는 app/results/fonts의 Noto Sans KR 부분집합(OFL)을 쓴다. 서버에 따로 폰트를 깔 필요가 없다.
"""

from datetime import datetime
from pathlib import Path

from fpdf import FPDF
from fpdf.enums import XPos, YPos

from app.inspection.flow import LOGGER_ERROR, Run, RunStatus, StepStatus
from app.core.models_config import RobotModel
from app.inspection.parsers import ansi_segments

FONT_DIR = Path(__file__).resolve().parent / "fonts"
FONT = "NotoKR"

OK = (21, 122, 61)
FAIL = (198, 40, 40)
WARN = (138, 90, 0)
MUTED = (107, 114, 128)
TEXT = (29, 35, 48)
LINE = (227, 230, 235)
ANSI_RGB = {
    "blue": (36, 87, 214), "red": FAIL, "green": OK, "yellow": WARN,
    "magenta": (150, 60, 150), "cyan": (0, 120, 160), "white": TEXT, "black": MUTED,
}
STEP_LABEL = {
    StepStatus.PENDING: "대기", StepStatus.RUNNING: "진행 중", StepStatus.DONE: "완료",
    StepStatus.FAILED: "실패", StepStatus.SKIPPED: "건너뜀",
}


def report_filename(run: Run, include_ip: bool = True) -> str:
    """사내 웹: QC결과_<기종>_<IP>_<시각>.pdf. 앞단(front)용은 IP 대신 시리얼 (사용자 결정, 2026-12-18)."""
    stamp = datetime.fromisoformat(run.created_at).strftime("%Y%m%d-%H%M")
    who = run.robot_ip if include_ip else (run.serial or "robot")
    return f"QC결과_{run.model_label}_{who}_{stamp}.pdf"


class _Pdf(FPDF):
    def __init__(self, title: str):
        super().__init__(orientation="P", unit="mm", format="A4")
        self._title = title
        self.add_font(FONT, "", str(FONT_DIR / "NotoSansKR-Regular-subset.otf"))
        self.add_font(FONT, "B", str(FONT_DIR / "NotoSansKR-Bold-subset.otf"))
        self.set_margins(15, 15, 15)
        self.set_auto_page_break(auto=True, margin=15)
        self.set_title(title)
        self.set_creator("VD프렌즈 로봇 점검")

    def footer(self):
        self.set_y(-10)
        self.set_font(FONT, "", 8)
        self.set_text_color(*MUTED)
        self.cell(0, 5, f"{self._title}  ·  {self.page_no()}/{{nb}}", align="C")

    # ── 도우미 ──
    def h1(self, text: str):
        self.set_font(FONT, "B", 18)
        self.set_text_color(*TEXT)
        self.cell(0, 10, text, new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    def h2(self, text: str, keep_with: float = 25):
        """제목. 바로 뒤 내용(keep_with mm)이 같은 페이지에 들어가지 않으면 다음 페이지로 넘긴다."""
        if self.get_y() + 12 + keep_with > self.h - self.b_margin:
            self.add_page()
        self.ln(3)
        self.set_font(FONT, "B", 13)
        self.set_text_color(*TEXT)
        self.cell(0, 8, text, new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        self.set_draw_color(*LINE)
        self.line(self.l_margin, self.get_y(), self.w - self.r_margin, self.get_y())
        self.ln(2)

    def para(self, text: str, color=TEXT, size=10, bold=False, h=5.5):
        self.set_font(FONT, "B" if bold else "", size)
        self.set_text_color(*color)
        self.multi_cell(0, h, text, align="L", new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    def banner(self, text: str, color, fill):
        self.set_font(FONT, "B", 11)
        self.set_text_color(*color)
        self.set_fill_color(*fill)
        self.multi_cell(0, 7, text, fill=True, padding=(2, 3), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        self.ln(2)

    def simple_table(self, headers: list[str], rows: list[tuple[list[str], tuple | None]], widths: list[float]):
        self.set_draw_color(*LINE)
        self.set_fill_color(255, 255, 255)  # 앞의 배너 배경색이 표에 번지지 않게
        with self.table(col_widths=widths, text_align="LEFT", line_height=5.5,
                        first_row_as_headings=True, borders_layout="HORIZONTAL_LINES",
                        padding=1.2) as t:
            self.set_font(FONT, "B", 9)
            self.set_text_color(*MUTED)
            head = t.row()
            for h in headers:
                head.cell(h)
            for cells, color in rows:
                self.set_font(FONT, "B" if color == FAIL else "", 9)
                self.set_text_color(*(color or TEXT))
                r = t.row()
                for c in cells:
                    r.cell(c)
        self.ln(2)


def _verdict(run: Run, qc_failed: int, no_video: int) -> tuple[str, tuple, tuple]:
    if run.status == RunStatus.CANCELLED:
        return "점검을 중지했습니다", WARN, (255, 244, 220)
    if run.status != RunStatus.DONE:
        return "점검 실패", FAIL, (253, 236, 234)
    if not run.qc_summary or qc_failed or no_video:
        return "점검 완료 — 확인할 것이 있습니다", WARN, (255, 244, 220)
    return "점검 완료 — 모든 항목 정상", OK, (230, 244, 234)


def build_report(run: Run, model: RobotModel, run_dir: Path, include_ip: bool = True) -> bytes:
    """결과 PDF. include_ip=False(앞단 front용)면 로봇 IP를 어디에도 넣지 않는다."""
    qc = run.qc_summary or {}
    sections = qc.get("sections", [])
    failed_items = [(s["title"], i) for s in sections for i in s["items"] if i["ok"] is False]
    no_video = [cam for cam in model.cameras if run.camera_counts and run.camera_counts.get(cam.name, 0) == 0]

    ip_text = f" {run.robot_ip}" if include_ip else (f" {run.serial}" if run.serial else "")
    pdf = _Pdf(f"로봇 QC 점검 결과 {run.model_label}{ip_text}")
    pdf.alias_nb_pages()
    pdf.add_page()

    # ── 머리말 ──
    pdf.h1("로봇 QC 점검 결과")
    finished = run.finished_at[11:19] if run.finished_at else "-"
    pdf.para(
        (f"시리얼 {run.serial}   ·   " if run.serial else "")
        + f"기종 {run.model_label}   ·   "
        + (f"로봇 IP {run.robot_ip}   ·   " if include_ip else "")
        + f"{run.created_at[:10]} {run.created_at[11:19]} 시작, {finished} 종료",
        color=MUTED, size=10,
    )
    pdf.ln(3)
    if run.logger_warning:
        where = f"로봇 IP {run.robot_ip}" if include_ip else f"시리얼 {run.serial}"
        pdf.banner(f"데이터 로거가 꺼져 있을 수 있습니다. 뉴빌리티 담당자에게 바로 알려주세요. ({where})",
                   FAIL, (253, 236, 234))
    text, color, fill = _verdict(run, len(failed_items), len(no_video))
    details = []
    if failed_items:
        details.append(f"QC 불합격 항목 {len(failed_items)}개")
    if not run.qc_summary:
        details.append("QC 결과를 받지 못함")
    if no_video:
        details.append(f"영상이 없는 카메라 {len(no_video)}대")
    if run.error and run.error != LOGGER_ERROR:
        details.append(run.error)
    pdf.banner(text + ("\n" + " · ".join(details) if details else ""), color, fill)

    # ── 단계 ──
    pdf.h2("진행 단계")
    pdf.simple_table(
        ["단계", "결과", "내용"],
        [([s.title, STEP_LABEL[s.status], s.message],
          FAIL if s.status == StepStatus.FAILED else (MUTED if s.status == StepStatus.SKIPPED else None))
         for s in run.steps],
        [55, 20, 105],
    )

    # ── QC ──
    pdf.h2("QC 점검")
    if not sections:
        pdf.para("QC 결과가 없습니다.", color=MUTED)
    else:
        if failed_items:
            pdf.para(f"불합격 항목 {len(failed_items)}개", color=FAIL, bold=True)
            pdf.simple_table(["구분", "항목", "내용"],
                      [([title, i["label"], i["detail"] or "False"], FAIL) for title, i in failed_items],
                      [50, 80, 50])
        else:
            pdf.para("전체 통과", color=OK, bold=True)
            pdf.ln(1)
        pdf.para("항목별 전체 결과는 뒤쪽 'QC 항목별 결과'에 있습니다.", color=MUTED, size=9)

    # ── 녹화 ──
    pdf.h2("데이터 녹화")
    if run.calib_counts:
        pdf.simple_table(["토픽", "메시지 수"],
                  [([t, str(c) if c else "0 (녹화 안 됨)"], FAIL if c == 0 else None)
                   for t, c in run.calib_counts.items()],
                  [130, 50])
    else:
        pdf.para("녹화하지 않았습니다.", color=MUTED)

    # ── 카메라 ──
    cell_w = (pdf.w - pdf.l_margin - pdf.r_margin - 3 * 3) / _camera_cols(model)
    pdf.h2("카메라 영상 (대표 프레임)", keep_with=2 * (cell_w * 3 / 4 + 7) + 3)
    if not run.camera_counts:
        pdf.para("카메라 영상을 녹화하지 않았습니다.", color=MUTED)
    else:
        _camera_grid(pdf, run, model, run_dir)

    # ── QC 항목별 ──
    if sections:
        pdf.h2("QC 항목별 결과")
        for sec in sections:
            ok = all(i["ok"] is not False for i in sec["items"])
            pdf.para(f"{'통과' if ok else '불합격'}  {sec['title']}", color=OK if ok else FAIL, size=10, bold=True, h=6)
            for item in sec["items"]:
                mark = {True: "통과", False: "불합격", None: "정보"}[item["ok"]]
                if item["ok"] and (item["detail"] or "").endswith("[QC 예외]"):
                    mark = "QC 예외"
                line = f"    {mark}   {item['label']}" + (f"  ({item['detail']})" if item["detail"] else "")
                pdf.para(line, color=FAIL if item["ok"] is False else (MUTED if item["ok"] is None else TEXT),
                         size=8.5, h=4.6)

    # ── QC 원본 ──
    if run.qc_lines:
        pdf.add_page()
        pdf.h2("QC 원본 출력")
        _qc_raw(pdf, run.qc_lines)

    return bytes(pdf.output())


def _camera_cols(model: RobotModel) -> int:
    """카메라를 2줄로 나눠 놓는다 (8대 → 4칸, 6대 → 3칸)."""
    return max(1, (len(model.cameras) + 1) // 2)


def _camera_grid(pdf: _Pdf, run: Run, model: RobotModel, run_dir: Path) -> None:
    cols, gap = _camera_cols(model), 3
    cell_w = (pdf.w - pdf.l_margin - pdf.r_margin - gap * (cols - 1)) / cols
    img_h = cell_w * 3 / 4
    cell_h = img_h + 7
    top = pdf.get_y()
    for idx, cam in enumerate(model.cameras):
        row, col = divmod(idx, cols)
        x = pdf.l_margin + col * (cell_w + gap)
        y = top + row * (cell_h + gap)
        thumb = run.thumbnails.get(cam.name)
        has_video = run.camera_counts.get(cam.name, 0) > 0
        if thumb and has_video:
            pdf.image(str(run_dir / "thumbs" / thumb), x=x, y=y, w=cell_w, h=img_h, keep_aspect_ratio=True)
        else:
            pdf.set_fill_color(253, 236, 234)
            pdf.rect(x, y, cell_w, img_h, style="F")
            pdf.set_xy(x, y + img_h / 2 - 3)
            pdf.set_font(FONT, "B", 10)
            pdf.set_text_color(*(FAIL if not has_video else MUTED))
            pdf.cell(cell_w, 6, "영상 없음" if not has_video else "프레임 없음", align="C")
        pdf.set_xy(x, y + img_h + 1)
        pdf.set_font(FONT, "B" if not has_video else "", 8.5)
        pdf.set_text_color(*(FAIL if not has_video else TEXT))
        pdf.cell(cell_w, 5, cam.label, align="C")
    pdf.set_xy(pdf.l_margin, top + 2 * (cell_h + gap))


def _qc_raw(pdf: _Pdf, lines: list[str]) -> None:
    pdf.set_font(FONT, "", 7.5)
    for line in lines:
        segments = ansi_segments(line) or [("", None)]
        # 색상 구간별로 이어 쓴다. 너무 긴 줄은 다음 줄로 넘긴다
        for text, color in segments:
            pdf.set_text_color(*ANSI_RGB.get(color, TEXT))
            pdf.write(3.8, text)
        pdf.ln(3.8)
