"""
test_review_app.py — 승인 화면(review_app.py) 자동 테스트

Streamlit 의 AppTest 로 브라우저 없이 화면을 실행하고, 버튼을 누르고, 결과를 확인한다.
사람이 매번 화면을 클릭해 보지 않아도 "정상·예외·기간형·조건 변경" 흐름이 깨지지 않았는지 알 수 있다.
API를 호출하지 않는 '시연 시나리오'만 사용한다.

실행:
  python -m pytest test_review_app.py -v
"""

from datetime import date
import pytest
from streamlit.testing.v1 import AppTest

import task_store

SCENARIO = {
    "ok": "① 정상 — 만료일이 날짜로 명시된 계약",
    "bad": "② 예외 — AI가 통지일수를 잘못 추출",
    "term": "③ 기간형 — 기산일 입력이 필요한 계약",
    "amended": "④ 조건 변경 — ①의 개정 계약서",
    "missed": "⑤ 누락 방지 — AI가 자동갱신을 놓친 경우",
    "weeks": "⑥ 통지기간 입력 — 주 단위 통지기간",
}


@pytest.fixture
def app(tmp_path, monkeypatch):
    db = tmp_path / "ui_test.db"
    monkeypatch.setenv("CONTRACT_TASKS_DB", str(db))     # 실제 DB와 분리
    at = AppTest.from_file("review_app.py", default_timeout=60)
    at.run()
    at.db = db
    return at


def load(at, key, reviewer="홍원택"):
    at.sidebar.text_input(key="reviewer").input(reviewer)
    at.radio(key="mode").set_value("시연 시나리오 (API 비용 없음)")
    at.selectbox(key="scenario").select(SCENARIO[key])
    at.button(key="load").click()
    at.run()
    assert not at.exception, at.exception


def texts(elements):
    return " ".join(e.value for e in elements)


def open_tasks(at):
    conn = task_store.connect(at.db)
    try:
        return task_store.list_tasks(conn, include_closed=False), task_store.list_tasks(conn)
    finally:
        conn.close()


def test_app_starts_without_error(app):
    assert not app.exception
    assert "자동갱신 통지 업무 승인" in app.title[0].value


def test_ready_scenario_approve_creates_task(app):
    load(app, "ok")
    assert "READY" in texts(app.success)
    assert app.button(key="approve").disabled is False

    app.button(key="approve").click()
    app.run()
    assert "업무 #1" in texts(app.success)
    opened, _ = open_tasks(app)
    assert len(opened) == 1 and opened[0]["due_date"] == "2028-11-01"


def test_approve_disabled_without_reviewer(app):
    load(app, "ok", reviewer="")
    assert app.button(key="approve").disabled is True
    assert "담당자 이름" in texts(app.warning)


def test_blocked_scenario_cannot_be_approved_but_can_be_rejected(app):
    load(app, "bad")
    assert "BLOCKED" in texts(app.error)
    assert app.button(key="approve").disabled is True
    app.button(key="reject").click()
    app.run()
    assert "반려" in texts(app.info)
    opened, _ = open_tasks(app)
    assert opened == []


def test_missed_renewal_is_surfaced_not_skipped(app):
    # AI는 '자동갱신 아님'이지만 원문에 자동갱신 표현 → NOT_APPLICABLE 이 아니라 BLOCKED 로 사람에게
    load(app, "missed")
    assert "BLOCKED" in texts(app.error)
    assert "원문에서 찾은 자동갱신 표현" in texts(app.markdown)
    assert app.button(key="approve").disabled is True
    assert app.button(key="reject").disabled is False


def test_weeks_scenario_needs_notice_then_ready_and_approve(app):
    load(app, "weeks")
    assert "NEEDS_INPUT" in texts(app.info)
    assert app.button(key="approve").disabled is True
    app.number_input(key="notice_value").set_value(6)
    app.selectbox(key="notice_unit").select("weeks")
    app.button(key="apply_notice").click()
    app.run()
    assert not app.exception, app.exception
    assert "READY" in texts(app.success)
    app.button(key="approve").click()
    app.run()
    opened, _ = open_tasks(app)
    assert len(opened) == 1 and opened[0]["due_date"] == "2029-01-17"     # 2029-02-28 − 42일
    assert "6주" in opened[0]["title"]


def test_term_scenario_needs_start_date_then_ready(app):
    load(app, "term")
    assert "NEEDS_INPUT" in texts(app.info)
    assert app.button(key="approve").disabled is True

    app.date_input(key="start_date").set_value(date(2027, 1, 1))
    app.button(key="apply_start").click()
    app.run()
    assert "READY" in texts(app.success)
    assert app.metric[0].value == "2029-12-31"           # 기준 A

    app.button(key="approve").click()
    app.run()
    opened, _ = open_tasks(app)
    assert opened[0]["due_date"] == "2029-10-02"


def test_convention_switch_recalculates(app):
    load(app, "term")
    app.date_input(key="start_date").set_value(date(2027, 1, 1))
    app.button(key="apply_start").click()
    app.run()
    app.sidebar.radio(key="convention").set_value("B")
    app.run()
    assert app.metric[0].value == "2030-01-01"           # 기준 B로 자동 재계산


def test_amendment_shows_change_and_supersedes(app):
    load(app, "ok")
    app.button(key="approve").click()
    app.run()

    load(app, "amended")
    assert "조건 변경 감지" in texts(app.warning)
    app.button(key="approve").click()
    app.run()
    assert "대체" in texts(app.success)

    opened, everything = open_tasks(app)
    assert len(opened) == 1 and opened[0]["due_date"] == "2029-05-01"
    assert {t["status"] for t in everything} == {"OPEN", "SUPERSEDED"}


def test_tasks_and_history_tabs_render(app):
    load(app, "ok")
    app.button(key="approve").click()
    app.run()
    assert not app.exception
    assert len(app.dataframe) >= 2                        # 업무 목록 + 이력 표
