"""
test_renewal.py — 자동갱신 통지 업무 흐름의 자동 테스트 (pytest)

왜 테스트를 코드로 쓰나?
  규칙을 고칠 때마다 "예전에 되던 것이 여전히 되는지"를 손으로 확인하기 어렵다.
  테스트를 만들어 두면 `pytest` 한 줄로 전부 다시 확인할 수 있다.
  API를 호출하지 않으므로 비용이 들지 않고, 몇 초 안에 끝난다.

실행:
  python -m pytest test_renewal.py -v
"""

from datetime import date
import sqlite3
import pytest

from renewal_rules import validate_renewal, compute_notice_deadline, date_mentioned, number_mentioned
import task_store

# sample.pdf 의 해당 조항과 같은 문장 (PDF 없이도 테스트할 수 있게 직접 넣음)
SOURCE = (
    "2. Initial Term and Expiration\n"
    "The initial term of this Agreement shall commence on January 1, 2027 and continue until "
    "December 31, 2028,\nunless terminated earlier in accordance with Section 4. "
    "The initial expiration date is December 31, 2028.\n"
    "3. Automatic Renewal\n"
    "Upon expiration of the initial term, this Agreement shall automatically renew for successive "
    "one-year periods\nunless either party gives written notice of non-renewal at least sixty (60) "
    "days before the end of the then-current\nterm."
)

EXP_EV = ("The initial term of this Agreement shall commence on January 1, 2027 and continue until "
          "December 31, 2028, unless terminated earlier in accordance with Section 4. "
          "The initial expiration date is December 31, 2028.")
REN_EV = ("Upon expiration of the initial term, this Agreement shall automatically renew for "
          "successive one-year periods unless either party gives written notice of non-renewal at "
          "least sixty (60) days before the end of the then-current term.")

TODAY = date(2026, 11, 19)


def ok_extraction(**changes):
    data = {
        "auto_renewal": True,
        "expiration_date": "2028-12-31",
        "notice_days": 60,
        "expiration_evidence": EXP_EV,
        "renewal_evidence": REN_EV,
    }
    data.update(changes)
    return data


# ===== 1. 규칙 (renewal_rules) =====
def test_deadline_is_expiration_minus_notice_days():
    assert compute_notice_deadline(date(2028, 12, 31), 60) == date(2028, 11, 1)


def test_valid_extraction_is_ready():
    result = validate_renewal(ok_extraction(), SOURCE, today=TODAY)
    assert result["status"] == "READY"
    assert result["notice_deadline"] == "2028-11-01"
    assert result["errors"] == []


def test_evidence_spanning_line_breaks_still_verified():
    # PDF 텍스트는 문장 중간에 줄바꿈이 있다. 공백 정규화로 통과해야 한다.
    assert "\n" in SOURCE
    assert validate_renewal(ok_extraction(), SOURCE, today=TODAY)["status"] == "READY"


def test_no_auto_renewal_is_not_applicable():
    result = validate_renewal(ok_extraction(auto_renewal=False), SOURCE, today=TODAY)
    assert result["status"] == "NOT_APPLICABLE"
    assert result["notice_deadline"] is None


@pytest.mark.parametrize("unclear", [None, "true", "yes", 1])
def test_unclear_auto_renewal_is_blocked_not_skipped(unclear):
    # 판단 불가 값을 '자동갱신 없음'으로 넘기면 통지 업무가 누락된다 → BLOCKED 여야 함
    result = validate_renewal(ok_extraction(auto_renewal=unclear), SOURCE, today=TODAY)
    assert result["status"] == "BLOCKED"


def test_fabricated_evidence_is_blocked():
    fake = REN_EV.replace("sixty (60)", "ninety (90)")
    result = validate_renewal(ok_extraction(renewal_evidence=fake, notice_days=90), SOURCE, today=TODAY)
    assert result["status"] == "BLOCKED"
    assert any("원문과 일치하지 않습니다" in e for e in result["errors"])


def test_value_not_in_evidence_is_blocked():
    # 근거 문장은 원문 그대로인데, 추출한 숫자만 틀린 경우 (60 → 90)
    result = validate_renewal(ok_extraction(notice_days=90), SOURCE, today=TODAY)
    assert result["status"] == "BLOCKED"
    assert any("통지일수(90일)" in e for e in result["errors"])


def test_wrong_expiration_date_is_blocked():
    result = validate_renewal(ok_extraction(expiration_date="2029-12-31"), SOURCE, today=TODAY)
    assert result["status"] == "BLOCKED"


@pytest.mark.parametrize("bad", [None, "", "12/31/2028", "2028-13-01"])
def test_bad_date_format_is_blocked(bad):
    assert validate_renewal(ok_extraction(expiration_date=bad), SOURCE, today=TODAY)["status"] == "BLOCKED"


@pytest.mark.parametrize("bad", [None, 0, -10, 999, "abc", True])
def test_bad_notice_days_is_blocked(bad):
    assert validate_renewal(ok_extraction(notice_days=bad), SOURCE, today=TODAY)["status"] == "BLOCKED"


def test_past_deadline_gives_warning_not_block():
    result = validate_renewal(ok_extraction(), SOURCE, today=date(2028, 11, 15))
    assert result["status"] == "READY"
    assert any("이미 지났습니다" in w for w in result["warnings"])


def test_date_and_number_mention_helpers():
    assert date_mentioned(date(2028, 12, 31), "until December 31, 2028.")
    assert date_mentioned(date(2028, 12, 1), "on 1 December 2028")
    assert not date_mentioned(date(2028, 12, 31), "until December 30, 2028.")
    assert number_mentioned(60, "at least sixty (60) days")
    assert not number_mentioned(6, "at least sixty (60) days")   # 60 안의 6은 인정하지 않음


# ===== 2. 승인·업무 생성 (task_store) =====
@pytest.fixture
def conn(tmp_path):
    c = task_store.connect(tmp_path / "test.db")   # 테스트마다 빈 DB
    yield c
    c.close()


def new_review(conn, extraction=None, sha="sha-sample"):
    extraction = extraction or ok_extraction()
    result = validate_renewal(extraction, SOURCE, today=TODAY)
    return task_store.create_review(conn, "sample.pdf", sha, extraction, result)


def test_approval_creates_one_task(conn):
    rid = new_review(conn)
    assert task_store.list_tasks(conn) == []                 # 승인 전 0건

    out = task_store.decide(conn, rid, "APPROVED", "홍길동")
    tasks = task_store.list_tasks(conn)

    assert out["task_created"] is True
    assert len(tasks) == 1                                   # 승인 후 1건
    assert tasks[0]["due_date"] == "2028-11-01"


def test_rejection_creates_no_task(conn):
    rid = new_review(conn)
    task_store.decide(conn, rid, "REJECTED", "홍길동", "원문 재확인 필요")
    assert task_store.list_tasks(conn) == []


def test_blocked_review_cannot_be_approved(conn):
    rid = new_review(conn, ok_extraction(notice_days=90))
    with pytest.raises(task_store.ApprovalError):
        task_store.decide(conn, rid, "APPROVED", "홍길동")
    assert task_store.list_tasks(conn) == []
    actions = [e["action"] for e in task_store.list_events(conn, rid)]
    assert "APPROVAL_BLOCKED" in actions                     # 차단 시도도 이력에 남음


def test_cannot_decide_twice(conn):
    rid = new_review(conn)
    task_store.decide(conn, rid, "APPROVED", "홍길동")
    with pytest.raises(task_store.ApprovalError):
        task_store.decide(conn, rid, "REJECTED", "김철수")


def test_same_document_approved_twice_creates_one_task(conn):
    # 같은 계약서를 다시 분석·승인해도 업무는 1건만 (중복 실행 방지)
    first = task_store.decide(conn, new_review(conn), "APPROVED", "홍길동")
    second = task_store.decide(conn, new_review(conn), "APPROVED", "홍길동")

    assert first["task_created"] is True
    assert second["task_created"] is False
    assert second["task_id"] == first["task_id"]
    assert len(task_store.list_tasks(conn)) == 1


def test_reviewer_name_required(conn):
    with pytest.raises(task_store.ApprovalError):
        task_store.decide(conn, new_review(conn), "APPROVED", "   ")


# ===== 3. DB 규칙 (코드를 거치지 않고 DB에 직접 써도 막히는지) =====
def test_db_blocks_direct_approval_of_blocked_review(conn):
    rid = new_review(conn, ok_extraction(notice_days=90))      # BLOCKED 검토
    with pytest.raises(sqlite3.IntegrityError, match="READY"):
        conn.execute(
            "INSERT INTO decisions (review_id, decision, reviewer, decided_at) "
            "VALUES (?, 'APPROVED', '우회 시도', '2026-11-20')", (rid,))


def test_db_blocks_second_decision(conn):
    rid = new_review(conn)
    task_store.decide(conn, rid, "REJECTED", "홍길동")
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        conn.execute(
            "INSERT INTO decisions (review_id, decision, reviewer, decided_at) "
            "VALUES (?, 'REJECTED', '우회 시도', '2026-11-20')", (rid,))


def test_db_blocks_task_without_approval(conn):
    rid = new_review(conn)                                     # READY 이지만 아직 승인 전
    with pytest.raises(sqlite3.IntegrityError, match="승인"):
        conn.execute(
            "INSERT INTO tasks (review_id, document_sha256, task_type, title, due_date, created_at) "
            "VALUES (?, 'sha-sample', 'RENEWAL_NOTICE', '우회', '2028-11-01', '2026-11-20')", (rid,))


def test_db_blocks_duplicate_task(conn):
    rid = new_review(conn)
    task_store.decide(conn, rid, "APPROVED", "홍길동")          # 업무 1건 생성됨
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        conn.execute(
            "INSERT INTO tasks (review_id, document_sha256, task_type, title, due_date, created_at) "
            "VALUES (?, 'sha-sample', 'RENEWAL_NOTICE', '중복', '2028-11-01', '2026-11-20')", (rid,))


# ===== 4. AI 추출 (renewal_extract) — 가짜 AI로 API 비용 없이 확인 =====
import json
from renewal_extract import extract_renewal


class FakeClient:
    """OpenAI client 와 같은 모양의 가짜. 정해 둔 답을 그대로 돌려준다."""
    def __init__(self, answer):
        self.answer = answer
        self.responses = self

    def create(self, **kwargs):
        self.last_request = kwargs        # 어떤 지침으로 호출했는지 확인용

        class Usage:
            input_tokens, output_tokens = 1000, 80

        class Response:
            output_text = self.answer if isinstance(self.answer, str) else json.dumps(self.answer)
            usage = Usage()

        return Response()


def test_extract_returns_fields_and_meta():
    fake = FakeClient(ok_extraction())
    result = extract_renewal(SOURCE, "r1", client=fake)

    assert result["notice_days"] == 60
    assert result["_meta"]["prompt"] == "r1"
    assert result["_meta"]["missing_fields"] == []
    assert "자동갱신" in fake.last_request["instructions"]      # r1 지침으로 호출했는지


def test_extract_then_validate_then_approve(conn):
    # 추출 → 검증 → 승인 → 업무 생성까지 한 번에 (AI만 가짜)
    extraction = extract_renewal(SOURCE, "r1", client=FakeClient(ok_extraction()))
    result = validate_renewal(extraction, SOURCE, today=TODAY)
    rid = task_store.create_review(conn, "sample.pdf", "sha-ai", extraction, result)
    out = task_store.decide(conn, rid, "APPROVED", "홍길동")

    assert result["status"] == "READY"
    assert out["task_created"] is True
    saved = json.loads(task_store.get_review(conn, rid)["extraction_json"])
    assert saved["_meta"]["prompt"] == "r1"                     # 어떤 프롬프트 결과인지 DB에 남음


def test_missing_field_from_ai_leads_to_block():
    answer = ok_extraction()
    del answer["auto_renewal"]
    extraction = extract_renewal(SOURCE, "r1", client=FakeClient(answer))

    assert extraction["auto_renewal"] is None
    assert "auto_renewal" in extraction["_meta"]["missing_fields"]
    assert validate_renewal(extraction, SOURCE, today=TODAY)["status"] == "BLOCKED"


def test_ai_computed_date_not_in_text_is_blocked():
    # AI가 계산으로 날짜를 만들어 냈는데 근거 문장에 그 날짜가 없는 경우
    answer = ok_extraction(expiration_date="2029-01-01")
    extraction = extract_renewal(SOURCE, "r1", client=FakeClient(answer))
    assert validate_renewal(extraction, SOURCE, today=TODAY)["status"] == "BLOCKED"


def test_non_json_answer_raises():
    with pytest.raises(ValueError):
        extract_renewal(SOURCE, "r1", client=FakeClient("죄송합니다, 찾을 수 없습니다."))


def test_unknown_prompt_raises():
    with pytest.raises(ValueError):
        extract_renewal(SOURCE, "r999", client=FakeClient(ok_extraction()))


# ===== 5. 자동갱신 평가 채점 규칙 (renewal_evaluate) =====
from common import parse_gold_notice_days
from renewal_evaluate import score


@pytest.mark.parametrize("spans, expected", [
    (["at least sixty (60) days prior to the end of the term"], 60),
    (["ninety (90) days' written notice"], 90),
    (["30 days before expiration"], 30),
    (["three (3) months prior written notice"], None),          # 월 단위 → 일수 정답 아님
    (["ten (10) business days"], None),                         # 영업일 → 제외
    (["30 days ... or 60 days for the Licensee"], None),        # 숫자 두 종류 → 애매
])
def test_parse_gold_notice_days(spans, expected):
    assert parse_gold_notice_days(spans) == expected


def gold_sample(has_renewal=True, days=60):
    return {"gold": {"has_renewal": has_renewal, "notice_days": days,
                     "renewal_spans": [REN_EV], "notice_spans": []}}


def test_score_false_accept_when_ready_but_wrong_days():
    # AI가 원문에 없는 숫자를 냈지만 근거 문장도 그 숫자로 맞춰 꾸며 낸 상황은 BLOCKED 되므로,
    # 여기서는 '검증 통과 + 정답과 다름'을 직접 만들어 채점 로직만 확인한다
    result = {"status": "READY", "notice_days": 60, "errors": []}
    row = score(gold_sample(days=90), ok_extraction(), result)
    assert row["false_accept"] is True
    assert row["notice_correct"] is False


def test_score_missed_task():
    result = {"status": "NOT_APPLICABLE", "notice_days": None, "errors": []}
    row = score(gold_sample(), ok_extraction(auto_renewal=False), result)
    assert row["missed_task"] is True
    assert row["renewal_correct"] is False
    assert row["notice_correct"] is True      # AI가 낸 60일 자체는 맞음 (검증 결과와 별개로 채점)


def test_score_correct_case():
    result = validate_renewal(ok_extraction(), SOURCE, today=TODAY)
    row = score(gold_sample(), ok_extraction(), result)
    assert row["status"] == "READY"
    assert row["false_accept"] is False and row["missed_task"] is False
    assert row["renewal_correct"] is True and row["notice_correct"] is True
