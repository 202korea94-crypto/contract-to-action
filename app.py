
from pathlib import Path
import subprocess
import sys
import json
import streamlit as st
import streamlit.components.v1 as components

# ===== 1. 기본 설정 =====
folder = Path(__file__).parent

# [수정] 업로드 파일을 sample.pdf 로 덮어쓰지 않고 uploads/ 폴더에 따로 저장한다.
# 기존 방식은 업로드할 때마다 원래 sample.pdf 가 사라져서
# main.py / evaluate.py 의 샘플 평가가 깨졌다.
UPLOAD_DIR = folder / "uploads"
UPLOAD_PATH = UPLOAD_DIR / "uploaded.pdf"
RESULT_PATH = folder / "multi_clause_result.json"
REPORT_PATH = folder / "contract_report.html"

# [수정] 하위 스크립트가 멈춰도 앱이 무한 대기하지 않도록 제한 시간을 둔다.
TIMEOUT_SECONDS = 300

st.set_page_config(
    page_title="Contract AI Reviewer",
    page_icon="📄",
    layout="wide"
)

st.title("📄 Contract AI Reviewer")
st.caption("AI 기반 계약서 핵심 조항 검토 자동화")

st.info(
    "교육용 프로그램입니다. "
    "AI 분석 결과는 전문가 검토가 필요합니다."
)


def run_script(args):
    """하위 Python 스크립트를 실행하고 결과를 돌려준다."""
    return subprocess.run(
        [sys.executable, *args],
        cwd=folder,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=TIMEOUT_SECONDS
    )


# ===== 2. 파일 업로드 =====
uploaded_file = st.file_uploader(
    "분석할 계약서 PDF를 업로드하세요.",
    type=["pdf"]
)

if uploaded_file is not None:

    if uploaded_file.size > 10 * 1024 * 1024:
        st.error("10MB 이하의 PDF를 업로드하세요.")
        st.stop()

    file_bytes = uploaded_file.getvalue()

    if not file_bytes.startswith(b"%PDF-"):
        st.error("올바른 PDF 파일인지 확인하세요.")
        st.stop()

    st.success(
        f"파일 선택 완료: {uploaded_file.name}"
    )

    st.write(
        f"파일 크기: "
        f"{uploaded_file.size / 1024:.1f} KB"
    )

    # ===== 3. 분석 실행 =====
    if st.button(
        "🚀 AI 계약서 분석 실행",
        type="primary"
    ):

        # 이전 분석 결과가 남지 않도록 초기화
        st.session_state.pop("analysis_result", None)
        st.session_state.pop("report_html", None)

        try:
            UPLOAD_DIR.mkdir(exist_ok=True)
            UPLOAD_PATH.write_bytes(file_bytes)

            with st.spinner(
                "계약서의 7개 핵심 조항을 분석 중입니다..."
            ):
                # [수정] 분석할 PDF 경로를 인자로 넘긴다.
                analysis = run_script([
                    str(folder / "multi_clause.py"),
                    "--pdf", str(UPLOAD_PATH),
                    "--output", str(RESULT_PATH)
                ])

            if analysis.returncode != 0:
                st.error("계약서 분석 중 오류가 발생했습니다.")
                st.code(analysis.stderr)
                st.stop()

            # ===== 4. HTML 보고서 생성 =====
            # [수정] 보고서에 실제 업로드 파일명이 표시되도록 전달한다.
            report = run_script([
                str(folder / "report_generator.py"),
                "--input", str(RESULT_PATH),
                "--output", str(REPORT_PATH),
                "--doc-name", uploaded_file.name
            ])

            if report.returncode != 0:
                st.error("보고서 생성 중 오류가 발생했습니다.")
                st.code(report.stderr)
                st.stop()

            with open(
                RESULT_PATH,
                "r",
                encoding="utf-8"
            ) as f:
                result = json.load(f)

            report_html = REPORT_PATH.read_text(
                encoding="utf-8"
            )

            st.session_state["analysis_result"] = result
            st.session_state["report_html"] = report_html

            st.success("AI 분석 및 보고서 생성 완료!")

        except subprocess.TimeoutExpired:
            st.error(
                f"분석이 {TIMEOUT_SECONDS}초 안에 끝나지 않았습니다. "
                "잠시 후 다시 시도하세요."
            )

        except Exception as e:
            st.error(f"실행 오류: {e}")


# ===== 5. 분석 결과 표시 =====
if "analysis_result" in st.session_state:

    results = st.session_state["analysis_result"]

    st.divider()
    st.subheader("📊 계약서 분석 결과")

    total = len(results)

    verified = sum(
        item.get("status") == "원문 일치"
        for item in results.values()
    )

    # [수정] "원문 확인 필요"도 따로 센다.
    # 기존에는 원문 일치/미검출만 표시해서, LLM이 원문에 없는 문장을
    # 낸 경우(가장 주의해야 할 경우)가 화면 요약에서 보이지 않았다.
    needs_check = sum(
        item.get("status") == "원문 확인 필요"
        for item in results.values()
    )

    missing = sum(
        item.get("status") == "미검출"
        for item in results.values()
    )

    col1, col2, col3, col4 = st.columns(4)

    col1.metric("전체 분석 항목", total)
    col2.metric("원문 일치", verified)
    col3.metric("원문 확인 필요", needs_check)
    col4.metric("미검출", missing)

    st.caption(
        "원문 일치는 근거 문장이 계약서에 그대로 존재한다는 뜻이며, "
        "조항 해석의 법률·회계적 정확성을 의미하지 않습니다."
    )

    st.subheader("🔍 조항별 검토 내용")

    for key, item in results.items():

        name = item.get("name_ko", key)
        status = item.get("status", "확인 필요")

        with st.expander(
            f"{name} — {status}"
        ):

            st.markdown("**한국어 요약**")
            st.write(item.get("summary_ko", ""))

            st.markdown("**계약서 원문 근거**")
            st.text(
                item.get("evidence", "")
                or "원문 근거 없음"
            )

            st.markdown("**추가 검토 사항**")
            st.write(
                item.get("review_point", "")
            )

    # ===== 6. 보고서 표시 =====
    st.divider()
    st.subheader("📑 계약서 검토 보고서")

    html_content = st.session_state["report_html"]

    components.html(
        html_content,
        height=800,
        scrolling=True
    )

    st.download_button(
        label="📥 HTML 보고서 다운로드",
        data=html_content,
        file_name="contract_report.html",
        mime="text/html"
    )
