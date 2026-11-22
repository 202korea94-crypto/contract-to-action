"""
review_app.py — 자동갱신 통지 업무 승인 화면 (Streamlit)

실행:
  streamlit run review_app.py

화면 구성
  사이드바   : 담당자 이름(필수), 기간 계산 기준(A/B)
  ① 검토     : 계약서 선택 → 추출·검증 → 근거 확인 → (필요 시 기산일 입력) → 승인/반려
  ② 업무 목록 : 생성된 통지 업무 (진행 중 / 대체됨)
  ③ 이력     : 모든 상태 변화 기록 (감사 추적)

역할 분리 (이 화면은 '보여주고 입력받는' 일만 한다)
  [LLM] renewal_extract.py  — 계약서에서 값과 근거 추출
  [PY]  renewal_rules.py    — 검증, 기한 계산, 판정
  [DB]  task_store.py       — 승인 통제 규칙, 업무 생성·대체, 이력
  화면에서 규칙을 다시 구현하지 않는다. 예를 들어 '승인' 버튼을 숨기더라도
  최종 판단은 task_store.decide()와 DB 트리거가 한다 (화면 실수로 규칙이 깨지지 않게).
"""

from datetime import date
from pathlib import Path
import json
import os

import streamlit as st

from renewal_extract import read_pdf, extract_renewal, save_extraction, DEFAULT_PROMPT
from renewal_rules import validate_renewal, as_list, notice_label, CONVENTIONS, DEFAULT_CONVENTION, NOTICE_UNITS, NOTICE_UNIT_LABEL
from prompts import RENEWAL_PROMPTS
import task_store

folder = Path(__file__).parent
UPLOAD_DIR = folder / "uploads"
# 테스트에서는 환경변수로 별도 DB를 쓴다 (실제 기록과 섞이지 않게)
DB_PATH = Path(os.environ.get("CONTRACT_TASKS_DB", task_store.DEFAULT_DB))
MAX_UPLOAD_MB = 10

# API 비용 없이 시연할 수 있는 시나리오: (계약서 PDF, 준비된 추출 결과, 계약 ID)
SCENARIOS = {
    "① 정상 — 만료일이 날짜로 명시된 계약": ("sample.pdf", "fixtures/sample_renewal_ok.json", "sample"),
    "② 예외 — AI가 통지일수를 잘못 추출": ("sample.pdf", "fixtures/sample_renewal_tampered.json", "sample"),
    "③ 기간형 — 기산일 입력이 필요한 계약": ("sample_term.pdf", "fixtures/sample_renewal_term.json", "sample_term"),
    "④ 조건 변경 — ①의 개정 계약서": ("sample_amended.pdf", "fixtures/sample_renewal_amended.json", "sample"),
    "⑤ 누락 방지 — AI가 자동갱신을 놓친 경우": ("sample.pdf", "fixtures/sample_renewal_missed.json", "sample"),
    "⑥ 통지기간 입력 — 주 단위 통지기간": ("sample_weeks.pdf", "fixtures/sample_renewal_weeks.json", "sample_weeks"),
}

STATUS_VIEW = {
    "READY": ("success", "검증 통과 — 승인할 수 있습니다."),
    "NEEDS_INPUT": ("info", "값은 검증을 통과했지만 기산일이 계약서에 없습니다. 기산일을 입력하세요."),
    "BLOCKED": ("error", "검증 실패 — 승인할 수 없습니다. 원문을 확인하고 반려하세요."),
    "NOT_APPLICABLE": ("warning", "자동갱신 조항이 확인되지 않아 통지 업무 대상이 아닙니다."),
}


# ===== 공통 =====
def open_db():
    try:
        return task_store.connect(DB_PATH)
    except RuntimeError as e:
        st.error(str(e))
        st.stop()


def revalidate(review, start_date=None, notice=None):
    """기산일·통지기간·기준이 바뀌면 같은 AI 추출값으로 다시 검증한다 (API 재호출 없음)."""
    convention = st.session_state.get("convention", DEFAULT_CONVENTION)
    review["start_date"] = start_date
    review["notice"] = notice
    review["convention"] = convention
    review["result"] = validate_renewal(
        review["extraction"], review["text"], today=date.today(),
        start_date_input=start_date, convention=convention, notice_input=notice,
    )


def load_scenario(name):
    pdf, fixture, contract_id = SCENARIOS[name]
    text, sha = read_pdf(folder / pdf)
    with open(folder / fixture, encoding="utf-8") as f:
        extraction = json.load(f)
    return {"document": pdf, "sha": sha, "text": text, "extraction": extraction,
            "contract_id": contract_id, "source": f"준비된 추출 결과 ({fixture})"}


def analyze_upload(uploaded, contract_id, prompt_name):
    data = uploaded.getvalue()
    if len(data) > MAX_UPLOAD_MB * 1024 * 1024:
        raise ValueError(f"{MAX_UPLOAD_MB}MB 이하의 PDF를 올려주세요.")
    if not data.startswith(b"%PDF-"):
        raise ValueError("PDF 파일이 아닙니다.")

    UPLOAD_DIR.mkdir(exist_ok=True)
    path = UPLOAD_DIR / Path(uploaded.name).name
    path.write_bytes(data)

    text, sha = read_pdf(path)
    extraction = extract_renewal(text, prompt_name)                 # [LLM] API 호출
    save_extraction(extraction, path.name, sha)
    return {"document": path.name, "sha": sha, "text": text, "extraction": extraction,
            "contract_id": contract_id or task_store.default_contract_id(path.name),
            "source": f"AI 추출 ({extraction['_meta']['model']}, 프롬프트 {prompt_name})"}


# ===== 화면 조각 =====
def show_values(review):
    ext, res = review["extraction"], review["result"]
    c1, c2, c3 = st.columns(3)
    c1.metric("만료일", res["expiration_date"] or "확정 안 됨")
    c2.metric("통지기간", notice_label(res.get("notice_period")))
    c3.metric("통지기한 (Python 계산)", res["notice_deadline"] or "-")

    rows = [
        ("자동갱신 (AI)", ext.get("auto_renewal")),
        ("만료일 (AI)", ext.get("expiration_date")),
        ("계약기간 (AI)", json.dumps(ext.get("term_length"), ensure_ascii=False) if ext.get("term_length") else None),
        ("기산 기준 (AI)", ext.get("term_start_text")),
        ("기산일 (AI)", ext.get("term_start_date")),
        ("통지일수 (AI)", ext.get("notice_days")),
        ("만료일 확정 경로", res.get("expiration_source")),
        ("통지기간 출처", res.get("notice_source")),
        ("기간 계산 기준", res.get("term_convention")),
    ]
    st.dataframe([{"항목": k, "값": "-" if v in (None, "") else str(v)} for k, v in rows],
                 hide_index=True, use_container_width=True)


def show_evidence(ext):
    for label, field in (("만료일·계약기간 근거", "expiration_evidence"),
                         ("자동갱신·통지 근거", "renewal_evidence"),
                         ("기산일 근거", "start_evidence")):
        sentences = as_list(ext.get(field))
        if sentences:
            with st.expander(f"{label} ({len(sentences)}문장)", expanded=True):
                for s in sentences:
                    st.markdown(f"> {s}")


def show_condition_change(conn, review):
    change = task_store.compare_with_open_task(conn, review["contract_id"], review["result"])
    if change is None:
        return
    if change["changed"]:
        st.warning(
            f"**조건 변경 감지** — 계약 `{review['contract_id']}`에 진행 중인 업무 #{change['task_id']}가 있습니다.\n\n"
            f"- 진행 중 업무 기한: **{change['old_due']}**\n"
            f"- 이번 검토 결과 기한: **{change['new_due']}**\n\n"
            "승인하면 기존 업무는 '대체됨'으로 바뀌고 새 업무가 생깁니다. 반려하면 기존 업무가 유지됩니다."
        )
    else:
        st.info(f"같은 기한의 업무 #{change['task_id']}가 이미 진행 중입니다. 승인해도 새로 만들지 않습니다.")


def decide(conn, review, decision, reviewer, comment):
    """검토 등록과 결정을 함께 처리한다. 통제 규칙은 task_store 가 판단한다."""
    # 담당자가 넣은 값은 AI 추출값과 따로, 입력자 이름과 함께 저장한다 (감사 추적)
    human_inputs = {}
    if review.get("start_date"):
        human_inputs["term_start_date"] = review["start_date"].isoformat()
        human_inputs["convention"] = st.session_state.get("convention", DEFAULT_CONVENTION)
    if review.get("notice"):
        human_inputs["notice_period"] = review["notice"]
    if human_inputs:
        human_inputs["entered_by"] = reviewer
    human_inputs = human_inputs or None

    review_id = task_store.create_review(
        conn, review["document"], review["sha"], review["extraction"], review["result"],
        human_inputs, contract_id=review["contract_id"])

    try:
        out = task_store.decide(conn, review_id, decision, reviewer, comment)
    except task_store.ApprovalError as e:
        return "error", f"[차단] {e}"

    if decision == "REJECTED":
        return "info", f"검토 #{review_id} 반려 — 업무를 만들지 않았습니다. 진행 중인 업무가 있다면 유지됩니다."
    if out.get("superseded_task_id"):
        return "success", (f"검토 #{review_id} 승인 — 기존 업무 #{out['superseded_task_id']}를 대체하고 "
                           f"새 업무 #{out['task_id']}를 만들었습니다.")
    if out["task_created"]:
        return "success", f"검토 #{review_id} 승인 — 업무 #{out['task_id']}를 만들었습니다."
    return "info", f"검토 #{review_id} 승인 — 같은 업무 #{out['task_id']}가 이미 있어 새로 만들지 않았습니다."


# ===== 탭 1: 검토 =====
def review_tab(conn, reviewer):
    mode = st.radio("계약서 선택 방식", ["시연 시나리오 (API 비용 없음)", "계약서 업로드 + AI 추출"],
                    horizontal=True, key="mode")

    if mode.startswith("시연"):
        name = st.selectbox("시나리오", list(SCENARIOS), key="scenario")
        if st.button("불러와서 검증", type="primary", key="load"):
            review = load_scenario(name)
            revalidate(review)
            st.session_state["review"] = review
    else:
        uploaded = st.file_uploader("계약서 PDF", type=["pdf"], key="upload")
        contract_id = st.text_input("계약 ID (개정 계약서는 기존 계약 ID 입력, 비우면 파일 이름)", key="contract_id")
        prompt_name = st.selectbox("추출 프롬프트", list(RENEWAL_PROMPTS),
                                   index=list(RENEWAL_PROMPTS).index(DEFAULT_PROMPT), key="prompt")
        st.caption("AI 추출은 OpenAI API를 호출하므로 비용이 발생합니다.")
        if st.button("AI로 추출하고 검증", type="primary", key="analyze", disabled=uploaded is None):
            try:
                with st.spinner("AI가 계약서를 읽는 중..."):
                    review = analyze_upload(uploaded, contract_id.strip(), prompt_name)
            except Exception as e:
                st.error(f"추출 실패: {type(e).__name__}: {e} — 검토 건을 만들지 않았습니다.")
            else:
                revalidate(review)
                st.session_state["review"] = review

    review = st.session_state.get("review")
    if review is None:
        st.info("계약서를 선택해 검증을 시작하세요.")
        return

    # 사이드바에서 기간 계산 기준을 바꾸면 같은 추출값으로 다시 계산 (API 재호출 없음)
    if review.get("convention") != st.session_state.get("convention", DEFAULT_CONVENTION):
        revalidate(review, review.get("start_date"), review.get("notice"))

    st.divider()
    st.subheader(f"검토: {review['document']}  ·  계약 ID `{review['contract_id']}`")
    st.caption(f"추출 출처: {review['source']}")

    res = review["result"]
    kind, message = STATUS_VIEW[res["status"]]
    getattr(st, kind)(f"**{res['status']}** — {message}")
    for e in res["errors"]:
        st.markdown(f"- ✗ {e}")
    for w in res["warnings"]:
        st.markdown(f"- ! {w}")
    # v4 업무 누락 방지: AI가 '자동갱신 아님'이라 했지만 원문에서 찾은 표현
    hints = res.get("renewal_hints") or []
    if hints:
        st.markdown("#### 원문에서 찾은 자동갱신 표현 (AI 판단과 다름)")
        for i, hint in enumerate(hints, 1):
            st.markdown(f"{i}. {hint}")

    show_values(review)
    show_evidence(review["extraction"])

    # 담당자 보완 입력 — 필요한 값만 보여준다 (기산일, 통지기간)
    needs = res.get("needs") or []
    if "term_start_date" in needs or review.get("start_date"):
        st.markdown("#### 기산일 입력")
        start = st.date_input("계약서에 날짜가 없는 기산일", value=review.get("start_date") or date.today(),
                              key="start_date")
        if st.button("기산일 반영해 다시 검증", key="apply_start"):
            revalidate(review, start, review.get("notice"))
            st.rerun()

    if "notice_period" in needs or review.get("notice"):
        st.markdown("#### 통지기간 입력")
        st.caption("자동갱신·통지 근거 문장을 보고 원문 단위 그대로 입력하세요. 일수로 바꾸지 않아도 됩니다.")
        old = review.get("notice") or {"value": 60, "unit": "days"}
        units = list(NOTICE_UNITS)
        n1, n2 = st.columns(2)
        value = n1.number_input("숫자", min_value=1, max_value=365, step=1, value=old["value"], key="notice_value")
        unit = n2.selectbox("단위", units, index=units.index(old["unit"]),
                            format_func=lambda u: NOTICE_UNIT_LABEL[u], key="notice_unit")
        if st.button("통지기간 반영해 다시 검증", key="apply_notice"):
            revalidate(review, review.get("start_date"), {"value": int(value), "unit": unit})
            st.rerun()

    show_condition_change(conn, review)

    # 결정
    st.markdown("#### 담당자 결정")
    if not reviewer:
        st.warning("사이드바에 담당자 이름을 입력해야 결정할 수 있습니다.")
    comment = st.text_area("의견 (선택)", key="comment")
    c1, c2, _ = st.columns([1, 1, 3])
    can_approve = bool(reviewer) and res["status"] == "READY"
    can_reject = bool(reviewer) and res["status"] != "NOT_APPLICABLE"

    for clicked, decision in ((c1.button("승인", type="primary", disabled=not can_approve, key="approve"), "APPROVED"),
                              (c2.button("반려", disabled=not can_reject, key="reject"), "REJECTED")):
        if clicked:
            st.session_state["flash"] = decide(conn, review, decision, reviewer, comment)
            st.session_state.pop("review", None)
            st.rerun()


# ===== 탭 2·3: 업무 목록, 이력 =====
def tasks_tab(conn):
    only_open = st.checkbox("진행 중인 업무만 보기", value=False, key="only_open")
    tasks = task_store.list_tasks(conn, include_closed=not only_open)
    if not tasks:
        st.info("아직 생성된 업무가 없습니다.")
        return
    st.dataframe([{
        "업무": f"#{t['id']}", "계약 ID": t["contract_id"], "통지기한": t["due_date"],
        "상태": t["status"] + (f" → #{t['superseded_by']}" if t["superseded_by"] else ""),
        "내용": t["title"], "생성": t["created_at"],
    } for t in tasks], hide_index=True, use_container_width=True)


def events_tab(conn):
    events = task_store.list_events(conn)
    if not events:
        st.info("아직 기록이 없습니다.")
        return
    st.dataframe([{"시각": e["at"], "검토": e["review_id"], "동작": e["action"], "내용": e["detail"]}
                  for e in reversed(events)], hide_index=True, use_container_width=True)


# ===== 메인 =====
def main():
    st.set_page_config(page_title="자동갱신 통지 업무 승인", page_icon="📋", layout="wide")
    st.title("📋 자동갱신 통지 업무 승인")
    st.caption("AI가 추출하고 → Python이 검증하고 → 담당자가 승인한 경우에만 업무가 생성됩니다. (교육용 프로토타입)")

    with st.sidebar:
        reviewer = st.text_input("담당자 이름 (필수)", key="reviewer").strip()
        st.radio("기간 계산 기준", CONVENTIONS, index=CONVENTIONS.index(DEFAULT_CONVENTION), key="convention",
                 format_func=lambda c: "A — 응당일의 전날 (기본)" if c == "A" else "B — 응당일",
                 help="'2027-01-01부터 3년' → A: 2029-12-31, B: 2030-01-01")
        st.caption(f"DB: {DB_PATH.name}")

    conn = open_db()
    try:
        flash = st.session_state.pop("flash", None)
        if flash:
            getattr(st, flash[0])(flash[1])

        tab1, tab2, tab3 = st.tabs(["① 검토", "② 업무 목록", "③ 이력"])
        with tab1:
            review_tab(conn, reviewer)
        with tab2:
            tasks_tab(conn)
        with tab3:
            events_tab(conn)
    finally:
        # Streamlit 은 클릭할 때마다 스크립트를 처음부터 다시 실행한다.
        # 실행마다 연 DB 연결을 닫지 않으면 연결이 계속 쌓인다.
        conn.close()


main()
