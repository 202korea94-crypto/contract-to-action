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


# 자동갱신 조항이 정말 없는 계약서 (기간 만료로 끝남)
SOURCE_NO_RENEWAL = (
    "2. Term\n"
    "This Agreement shall commence on January 1, 2027 and expire on December 31, 2028. "
    "Any extension of this Agreement requires a written amendment signed by both parties."
)


def test_no_auto_renewal_is_not_applicable():
    result = validate_renewal(ok_extraction(auto_renewal=False), SOURCE_NO_RENEWAL, today=TODAY)
    assert result["status"] == "NOT_APPLICABLE"
    assert result["notice_deadline"] is None
    assert result["renewal_hints"] == []


# ----- 업무 누락 방지 (규칙 v4) -----
def test_ai_says_no_renewal_but_text_has_it_is_blocked():
    # AI가 '자동갱신 아님'이라고 해도 원문에 "automatically renew"가 있으면 사람에게 올린다
    result = validate_renewal(ok_extraction(auto_renewal=False), SOURCE, today=TODAY)
    assert result["status"] == "BLOCKED"
    assert result["renewal_hints"]
    assert any("automatically renew" in h for h in result["renewal_hints"])


@pytest.mark.parametrize("sentence", [
    "This Agreement shall automatically renew for successive one-year terms.",
    "The term is two years with automatic annual renewals thereafter.",
    "The license renews automatically each year.",
    "Thereafter this Agreement shall continue from year to year.",
    "The term shall be extended for additional one (1) year periods unless either party "
    "gives written notice of termination ninety days before expiry.",
    "Either party may give notice of its intention not to renew at least 60 days prior.",
    "unless notice of non- renewal is sent one year before the natural expiry date",
])
def test_renewal_hint_patterns_detect(sentence):
    from renewal_rules import find_renewal_hints
    assert find_renewal_hints(sentence)


@pytest.mark.parametrize("sentence", [
    "Any additional terms in a purchase order shall be void.",                 # 'additional terms' 만으로는 아님
    "The insurer shall notify the University prior to cancellation or non-renewal of coverage.",
    "The Parties may negotiate an extension six months before expiration.",  # 선택적 연장
    "Payments are processed through the Evergreen Gateway.",
])
def test_renewal_hint_patterns_ignore_unrelated(sentence):
    from renewal_rules import find_renewal_hints
    assert find_renewal_hints(sentence) == []


def test_renewal_hints_are_limited_and_in_text_order():
    from renewal_rules import find_renewal_hints, MAX_HINTS
    text = " filler " * 50 + (" This Agreement shall automatically renew. " + " filler " * 50) * 5
    hints = find_renewal_hints(text)
    assert 1 <= len(hints) <= MAX_HINTS
    assert all("automatically renew" in h for h in hints)
    assert find_renewal_hints("") == [] and find_renewal_hints(None) == []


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


@pytest.mark.parametrize("bad", [0, -10, 999, "abc", True, ""])
def test_bad_notice_days_is_blocked(bad):
    # AI가 숫자(처럼 보이는 값)를 냈는데 틀린 경우 → AI 오류로 보고 BLOCKED
    # (None 은 v5부터 '담당자 입력 필요' → 아래 통지기간 입력 테스트 참고)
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


def test_db_blocks_second_open_task_for_same_contract(conn):
    rid = new_review(conn)
    task_store.decide(conn, rid, "APPROVED", "홍길동")          # 계약 sample 에 OPEN 업무 1건
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        conn.execute(
            "INSERT INTO tasks (review_id, contract_id, document_sha256, task_type, title, due_date, created_at) "
            "VALUES (?, 'sample', 'sha-other', 'RENEWAL_NOTICE', '우회', '2030-01-01', '2026-11-20')", (rid,))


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


# ===== 6. 규칙 v2: 기간형 만료일, 기간 계산 기준 A/B, 떨어진 근거 문장 =====
from renewal_rules import compute_term_end, term_mentioned

# 실제 CUAD 계약서처럼 "기간만" 적혀 있고, 통지 문장이 따로 떨어진 계약
SOURCE_TERM = (
    "This Agreement is dated as of January 1, 2027 (the \"Effective Date\").\n"
    "8.1 Term. The initial term of this Agreement shall be three (3) years from the Effective Date "
    "and shall automatically renew for successive one (1) year periods.\n"
    "8.2 Non-renewal. Either party may elect not to renew by giving written notice at least\n"
    "ninety (90) days prior to the end of the then-current term.\n"
)
TERM_EV = ("The initial term of this Agreement shall be three (3) years from the Effective Date "
           "and shall automatically renew for successive one (1) year periods.")
NOTICE_EV = ("Either party may elect not to renew by giving written notice at least ninety (90) days "
             "prior to the end of the then-current term.")
START_EV = 'This Agreement is dated as of January 1, 2027 (the "Effective Date").'


def term_extraction(**changes):
    data = {
        "auto_renewal": True,
        "expiration_date": None,
        "term_length": {"value": 3, "unit": "years"},
        "term_start_text": "the Effective Date",
        "term_start_date": None,
        "notice_days": 90,
        "expiration_evidence": [TERM_EV],
        "renewal_evidence": [TERM_EV, NOTICE_EV],        # 떨어진 두 문장
        "start_evidence": [],
    }
    data.update(changes)
    return data


@pytest.mark.parametrize("start, term, conv, expected", [
    (date(2027, 1, 1), {"value": 3, "unit": "years"}, "A", date(2029, 12, 31)),
    (date(2027, 1, 1), {"value": 3, "unit": "years"}, "B", date(2030, 1, 1)),
    (date(2027, 3, 15), {"value": 6, "unit": "months"}, "A", date(2027, 9, 14)),
    (date(2027, 1, 31), {"value": 1, "unit": "months"}, "A", date(2027, 2, 28)),   # 응당일 없음 → 말일
    (date(2027, 1, 31), {"value": 1, "unit": "months"}, "B", date(2027, 2, 28)),
    (date(2028, 2, 29), {"value": 1, "unit": "years"}, "A", date(2029, 2, 28)),    # 윤년 2/29 → 말일
    (date(2027, 1, 1), {"value": 90, "unit": "days"}, "A", date(2027, 3, 31)),
])
def test_compute_term_end(start, term, conv, expected):
    assert compute_term_end(start, term, conv) == expected


def test_term_mentioned_digits_words_and_unit():
    assert term_mentioned({"value": 3, "unit": "years"}, "three (3) years from the date")
    assert term_mentioned({"value": 2, "unit": "years"}, "a term of two years")
    assert term_mentioned({"value": 5, "unit": "years"}, "the five (5) year term")
    assert not term_mentioned({"value": 3, "unit": "months"}, "three (3) years")     # 단위 다름
    assert not term_mentioned({"value": 1, "unit": "years"}, "ten (10) years")       # 10 안의 1 아님


def test_relative_term_without_start_needs_input():
    result = validate_renewal(term_extraction(), SOURCE_TERM, today=TODAY)
    assert result["status"] == "NEEDS_INPUT"
    assert result["expiration_date"] is None
    assert any("기산일" in w for w in result["warnings"])


def test_relative_term_with_human_start_date_is_ready():
    result = validate_renewal(term_extraction(), SOURCE_TERM, today=TODAY,
                              start_date_input=date(2027, 1, 1))
    assert result["status"] == "READY"
    assert result["expiration_date"] == "2029-12-31"           # 기준 A
    assert result["notice_deadline"] == "2029-10-02"           # 2029-12-31 − 90일
    assert result["expiration_source"] == "계산 (기산일 담당자 입력)"
    assert result["term_convention"] == "A"
    assert any("B 기준이면 만료일 2030-01-01" in w for w in result["warnings"])   # B 참고 표시


def test_convention_b_option():
    result = validate_renewal(term_extraction(), SOURCE_TERM, today=TODAY,
                              start_date_input=date(2027, 1, 1), convention="B")
    assert result["expiration_date"] == "2030-01-01"
    assert any("A 기준이면 만료일 2029-12-31" in w for w in result["warnings"])


def test_start_date_from_contract_is_ready():
    result = validate_renewal(
        term_extraction(term_start_date="2027-01-01", start_evidence=[START_EV]),
        SOURCE_TERM, today=TODAY)
    assert result["status"] == "READY"
    assert result["expiration_source"] == "계산 (기산일 계약서 명시)"


def test_start_date_not_in_its_evidence_is_ignored():
    # AI가 기산일을 지어냈다면 쓰지 않고 담당자 입력을 요구한다
    result = validate_renewal(
        term_extraction(term_start_date="2026-06-01", start_evidence=[START_EV]),
        SOURCE_TERM, today=TODAY)
    assert result["status"] == "NEEDS_INPUT"


def test_wrong_term_length_is_blocked():
    result = validate_renewal(term_extraction(term_length={"value": 5, "unit": "years"}),
                              SOURCE_TERM, today=TODAY, start_date_input=date(2027, 1, 1))
    assert result["status"] == "BLOCKED"


def test_one_fabricated_sentence_among_many_is_blocked():
    fake = NOTICE_EV.replace("ninety (90)", "sixty (60)")
    result = validate_renewal(term_extraction(renewal_evidence=[TERM_EV, fake], notice_days=60),
                              SOURCE_TERM, today=TODAY, start_date_input=date(2027, 1, 1))
    assert result["status"] == "BLOCKED"
    assert any("근거 문장 2" in e for e in result["errors"])


def test_unit_conversion_by_ai_is_blocked():
    # 원문 "six (6) weeks" 를 AI가 42일로 바꾼 실제 사례 (개발셋 SLOVAK)
    src = "The contract renews automatically unless notice is given at least six (6) weeks prior to the renewal date. " \
          "It is valid until December 31, 2028."
    ext = {"auto_renewal": True, "expiration_date": "2028-12-31", "notice_days": 42,
           "expiration_evidence": "It is valid until December 31, 2028.",
           "renewal_evidence": "The contract renews automatically unless notice is given at least six (6) weeks prior to the renewal date."}
    result = validate_renewal(ext, src, today=TODAY)
    assert result["status"] == "BLOCKED"
    assert any("42일" in e for e in result["errors"])


def test_needs_input_cannot_be_approved(conn):
    result = validate_renewal(term_extraction(), SOURCE_TERM, today=TODAY)
    rid = task_store.create_review(conn, "term.pdf", "sha-term", term_extraction(), result)
    with pytest.raises(task_store.ApprovalError):
        task_store.decide(conn, rid, "APPROVED", "홍길동")


# ===== 7. 규칙 v3: 개발셋 r2 검토에서 나온 실제 사례 =====
from renewal_rules import start_reference_matches, parse_term_length


@pytest.mark.parametrize("target, sentence", [
    (date(2005, 12, 8), 'shall be effective as of _Dec. 8, 2005  (hereinafter  "Effective  Date")'),   # LEGACYTECH
    (date(2003, 5, 12), "This Agreement is made on this 12th day of May 2003 by and between"),        # BOLIVAR
    (date(2017, 9, 5), "dated as of Sept. 5, 2017"),
    (date(2010, 3, 18), 'entered into as of March 18, 2010 (the "Effective Date")'),                  # AURA (원래도 통과)
])
def test_date_mentioned_v3_formats(target, sentence):
    assert date_mentioned(target, sentence)


def test_date_mentioned_still_rejects_wrong_day():
    assert not date_mentioned(date(2003, 5, 13), "made on this 12th day of May 2003")
    assert not date_mentioned(date(2005, 12, 8), "effective as of Dec. 18, 2005")


@pytest.mark.parametrize("unit", ["year", "Years", " YEAR "])
def test_term_unit_singular_and_case(unit):
    assert parse_term_length({"value": 1, "unit": unit}) == {"value": 1, "unit": "years"}


@pytest.mark.parametrize("start_text, evidence, expected", [
    ("the Effective Date", 'entered into as of March 18, 2010 (the "Effective Date")', True),
    ("the date first above written", "MAINTENANCE AGREEMENT, dated as of July 23, 2003", True),
    # ATMOS: 기산 기준은 '완공·인도일'인데 근거는 계약 체결일 문장 → 같은 것이라 볼 수 없음
    ("the date of physical completion of and initial deliveries on",
     'THIS AGREEMENT ("Agreement"), entered into on May 20, 1992, is between', False),
    ("the date signed", "is made and entered into this 17th day of May, 2017", False),
    ("", "dated as of July 23, 2003", False),
])
def test_start_reference_matches(start_text, evidence, expected):
    assert start_reference_matches(start_text, [evidence]) is expected


def test_atmos_like_case_goes_to_needs_input_not_ready():
    src = ('THIS AGREEMENT ("Agreement"), entered into on May 20, 1992, is between A and B.\n'
           "This Agreement shall be effective as of the date of physical completion of and initial deliveries on "
           "the Pipeline and shall continue for a primary term of ten (10) years and shall automatically renew "
           "month to month unless terminated upon sixty (60) days written notice.")
    ext = {
        "auto_renewal": True, "expiration_date": None,
        "term_length": {"value": 10, "unit": "years"},
        "term_start_text": "the date of physical completion of and initial deliveries on",
        "term_start_date": "1992-05-20",
        "notice_days": 60,
        "expiration_evidence": [src.split("\n")[1]],
        "renewal_evidence": [src.split("\n")[1]],
        "start_evidence": [src.split("\n")[0]],
    }
    result = validate_renewal(ext, src, today=TODAY)
    assert result["status"] == "NEEDS_INPUT"           # v2에서는 READY 였음 (잘못된 기산일 사용)
    assert any("기산 기준" in w for w in result["warnings"])



# ===== 8. 조건 변경 시나리오 (계약 ID, 기존 업무 대체) =====
SOURCE_AMENDED = SOURCE.replace("December 31, 2028", "June 30, 2029")
EXP_EV_AMENDED = EXP_EV.replace("December 31, 2028", "June 30, 2029")


def approved_review(conn, extraction, source, document, sha, contract_id=None):
    result = validate_renewal(extraction, source, today=TODAY)
    rid = task_store.create_review(conn, document, sha, extraction, result, contract_id=contract_id)
    return rid, task_store.decide(conn, rid, "APPROVED", "홍길동")


def amended_extraction():
    return ok_extraction(expiration_date="2029-06-30", expiration_evidence=EXP_EV_AMENDED)


def test_amendment_supersedes_open_task_after_approval(conn):
    _, first = approved_review(conn, ok_extraction(), SOURCE, "sample.pdf", "sha-v1")
    rid2, second = approved_review(conn, amended_extraction(), SOURCE_AMENDED,
                                   "sample_amended.pdf", "sha-v2", contract_id="sample")

    tasks = {t["id"]: t for t in task_store.list_tasks(conn)}
    assert second["superseded_task_id"] == first["task_id"]
    assert tasks[first["task_id"]]["status"] == "SUPERSEDED"
    assert tasks[first["task_id"]]["superseded_by"] == second["task_id"]     # 대체 관계 기록
    assert tasks[second["task_id"]]["status"] == "OPEN"
    assert tasks[second["task_id"]]["due_date"] == "2029-05-01"              # 2029-06-30 − 60일
    assert len(task_store.list_tasks(conn, include_closed=False)) == 1       # 진행 중은 1건만
    actions = [e["action"] for e in task_store.list_events(conn, rid2)]
    assert "CONDITION_CHANGE_DETECTED" in actions and "TASK_SUPERSEDED" in actions


def test_rejecting_amendment_keeps_existing_task(conn):
    # 시스템이 혼자 기존 의무를 없애지 않는다: 반려하면 기존 업무 유지
    _, first = approved_review(conn, ok_extraction(), SOURCE, "sample.pdf", "sha-v1")
    result = validate_renewal(amended_extraction(), SOURCE_AMENDED, today=TODAY)
    rid2 = task_store.create_review(conn, "sample_amended.pdf", "sha-v2", amended_extraction(),
                                    result, contract_id="sample")
    task_store.decide(conn, rid2, "REJECTED", "홍길동", "개정 계약 미체결")

    open_tasks = task_store.list_tasks(conn, include_closed=False)
    assert [t["id"] for t in open_tasks] == [first["task_id"]]
    assert open_tasks[0]["status"] == "OPEN"


def test_change_detected_before_decision(conn):
    approved_review(conn, ok_extraction(), SOURCE, "sample.pdf", "sha-v1")
    result = validate_renewal(amended_extraction(), SOURCE_AMENDED, today=TODAY)
    rid2 = task_store.create_review(conn, "sample_amended.pdf", "sha-v2", amended_extraction(),
                                    result, contract_id="sample")
    saved = json.loads(task_store.get_review(conn, rid2)["validation_json"])
    assert saved["condition_change"]["changed"] is True
    assert saved["condition_change"]["old_due"] == "2028-11-01"
    assert saved["condition_change"]["new_due"] == "2029-05-01"


def test_different_contracts_do_not_interfere(conn):
    approved_review(conn, ok_extraction(), SOURCE, "sample.pdf", "sha-v1")
    _, other = approved_review(conn, amended_extraction(), SOURCE_AMENDED, "other.pdf", "sha-x")
    assert other["superseded_task_id"] is None                # 계약 ID가 다르면 대체하지 않음
    assert len(task_store.list_tasks(conn, include_closed=False)) == 2


def test_convention_change_replaces_instead_of_duplicating(conn):
    # 지난 한계: A로 승인 후 B로 다시 승인하면 업무가 2개 생겼음 → 이제 대체
    ext = term_extraction()
    for conv in ("A", "B"):
        result = validate_renewal(ext, SOURCE_TERM, today=TODAY, start_date_input=date(2027, 1, 1), convention=conv)
        rid = task_store.create_review(conn, "term.pdf", "sha-term", ext, result)
        task_store.decide(conn, rid, "APPROVED", "홍길동")
    open_tasks = task_store.list_tasks(conn, include_closed=False)
    assert len(open_tasks) == 1 and open_tasks[0]["due_date"] == "2029-10-03"   # B 기준


def test_db_blocks_reopening_superseded_task(conn):
    _, first = approved_review(conn, ok_extraction(), SOURCE, "sample.pdf", "sha-v1")
    approved_review(conn, amended_extraction(), SOURCE_AMENDED, "sample_amended.pdf", "sha-v2", contract_id="sample")
    with pytest.raises(sqlite3.IntegrityError, match="SUPERSEDED"):
        conn.execute("UPDATE tasks SET status = 'OPEN' WHERE id = ?", (first["task_id"],))


def test_old_schema_db_is_refused(tmp_path):
    old = tmp_path / "old.db"
    c = sqlite3.connect(old)
    c.execute("CREATE TABLE tasks (id INTEGER PRIMARY KEY)")      # 예전 구조, user_version 0
    c.commit(); c.close()
    with pytest.raises(RuntimeError, match="DB 구조가 바뀌었습니다"):
        task_store.connect(old)


# ===== 9. 규칙 v5: 통지기간 담당자 입력 =====
# 원문이 주·월 단위인 계약 (가상 문장)
SOURCE_WEEKS = (
    "The term of this Agreement shall end on December 31, 2028. "
    "This Agreement shall automatically renew for successive one-year terms unless either party "
    "gives written notice of non-renewal at least six (6) weeks before the end of the then-current term."
)
WEEKS_EXP_EV = "The term of this Agreement shall end on December 31, 2028."
WEEKS_REN_EV = ("This Agreement shall automatically renew for successive one-year terms unless either party "
                "gives written notice of non-renewal at least six (6) weeks before the end of the then-current term.")


def weeks_extraction(**changes):
    data = {"auto_renewal": True, "expiration_date": "2028-12-31", "notice_days": None,
            "expiration_evidence": [WEEKS_EXP_EV], "renewal_evidence": [WEEKS_REN_EV]}
    data.update(changes)
    return data


def test_null_notice_needs_input_not_blocked():
    # AI가 프롬프트대로 주 단위를 환산하지 않고 null → 예전엔 BLOCKED, 이제 담당자 입력 대기
    result = validate_renewal(weeks_extraction(), SOURCE_WEEKS, today=TODAY)
    assert result["status"] == "NEEDS_INPUT"
    assert result["needs"] == ["notice_period"]
    assert result["notice_deadline"] is None


def test_notice_input_in_weeks_makes_ready():
    result = validate_renewal(weeks_extraction(), SOURCE_WEEKS, today=TODAY,
                              notice_input={"value": 6, "unit": "weeks"})
    assert result["status"] == "READY"
    assert result["notice_deadline"] == "2028-11-19"           # 2028-12-31 − 42일
    assert result["notice_period"] == {"value": 6, "unit": "weeks"}
    assert result["notice_source"] == "담당자 입력"
    assert result["notice_days"] is None                      # 일 단위가 아니므로 비움


@pytest.mark.parametrize("expiration, months, expected", [
    ("2028-12-31", 3, "2028-09-30"),     # 9월에는 31일이 없음 → 말일
    ("2029-05-31", 3, "2029-02-28"),     # 2월 말일
    ("2028-06-30", 1, "2028-05-30"),
])
def test_notice_input_in_months_counts_calendar_months(expiration, months, expected):
    from renewal_rules import compute_period_deadline
    assert compute_period_deadline(date.fromisoformat(expiration),
                                   {"value": months, "unit": "months"}).isoformat() == expected


@pytest.mark.parametrize("bad", [{"value": 0, "unit": "days"}, {"value": 13, "unit": "months"},
                                 {"value": 6, "unit": "fortnights"}, "six weeks", {"value": True, "unit": "days"}])
def test_bad_notice_input_is_blocked(bad):
    result = validate_renewal(weeks_extraction(), SOURCE_WEEKS, today=TODAY, notice_input=bad)
    assert result["status"] == "BLOCKED"


def test_notice_input_number_not_in_evidence_warns():
    # 오타 방지: 원문은 6주인데 8주를 넣으면 경고 (판단은 담당자에게 맡김)
    result = validate_renewal(weeks_extraction(), SOURCE_WEEKS, today=TODAY,
                              notice_input={"value": 8, "unit": "weeks"})
    assert result["status"] == "READY"
    assert any("숫자(8)" in w for w in result["warnings"])


def test_notice_input_cannot_override_wrong_ai_number():
    # AI가 42일로 환산한 경우(근거에 42 없음)는 AI 오류로 남긴다 — 사람 입력으로 덮어 통과시키지 않음
    result = validate_renewal(weeks_extraction(notice_days=42), SOURCE_WEEKS, today=TODAY,
                              notice_input={"value": 6, "unit": "weeks"})
    assert result["status"] == "BLOCKED"


def test_start_date_and_notice_both_needed():
    ext = term_extraction(notice_days=None)
    result = validate_renewal(ext, SOURCE_TERM, today=TODAY)
    assert result["status"] == "NEEDS_INPUT"
    assert set(result["needs"]) == {"term_start_date", "notice_period"}
    result = validate_renewal(ext, SOURCE_TERM, today=TODAY, start_date_input=date(2027, 1, 1),
                              notice_input={"value": 90, "unit": "days"})
    assert result["status"] == "READY"
    assert result["notice_deadline"] == "2029-10-02"


@pytest.mark.parametrize("text, expected", [
    ("6 weeks", {"value": 6, "unit": "weeks"}),
    ("3 Month", {"value": 3, "unit": "months"}),
    ({"value": "45", "unit": "days"}, {"value": 45, "unit": "days"}),
    ("6", None), ("", None), (None, None),
])
def test_parse_notice_period(text, expected):
    from renewal_rules import parse_notice_period
    assert parse_notice_period(text) == expected


def test_task_title_shows_weeks_and_human_input(conn):
    ext = weeks_extraction()
    result = validate_renewal(ext, SOURCE_WEEKS, today=TODAY, notice_input={"value": 6, "unit": "weeks"})
    rid = task_store.create_review(conn, "weeks.pdf", "sha-weeks", ext, result,
                                   {"notice_period": {"value": 6, "unit": "weeks"}, "entered_by": "홍길동"})
    task_store.decide(conn, rid, "APPROVED", "홍길동")
    task = task_store.list_tasks(conn)[0]
    assert task["due_date"] == "2028-11-19"
    assert "통지 6주 전" in task["title"] and "담당자 입력" in task["title"]
    actions = [e["action"] for e in task_store.list_events(conn, rid)]
    assert "HUMAN_INPUT" in actions


# ===== 10. 데이터 분리 (CUAD 데이터가 있을 때만) =====
from pathlib import Path as _Path
from common import DATA_PATH


@pytest.mark.skipif(not _Path(DATA_PATH).exists(), reason="CUAD 데이터 없음 (prepare_cuad.py 실행 필요)")
def test_renewal_sets_do_not_overlap_and_keep_sizes():
    # 평가셋·개발셋·두 번째 평가셋이 겹치면 측정 결과를 믿을 수 없다
    from common import load_cuad, split_renewal_sets
    sets = split_renewal_sets(load_cuad())
    names = {k: {s["contract"] for s in sets[k]} for k in ("test", "dev", "test2")}
    assert (len(names["test"]), len(names["dev"]), len(names["test2"])) == (50, 25, 50)
    assert not names["test"] & names["dev"]
    assert not names["test"] & names["test2"]
    assert not names["dev"] & names["test2"]


# ===== 11. 규칙 v6: 통지기간 근거 구분, 하이픈 기간 표기 =====
SOURCE_TERMINATION_RIGHT = (
    "This Agreement will be in effect until December 31, 2028 and will automatically renew for successive "
    "one (1) year periods. This Agreement may be canceled at any time without cause, by either party upon "
    "ninety (90) days written notice to the other party."
)
TR_EXP_EV = "This Agreement will be in effect until December 31, 2028 and will automatically renew for successive one (1) year periods."
TR_NOTICE_EV = ("This Agreement may be canceled at any time without cause, by either party upon "
                "ninety (90) days written notice to the other party.")


def termination_right_extraction(**changes):
    data = {"auto_renewal": True, "expiration_date": "2028-12-31", "notice_days": 90,
            "expiration_evidence": [TR_EXP_EV], "renewal_evidence": [TR_EXP_EV, TR_NOTICE_EV]}
    data.update(changes)
    return data


def test_termination_right_notice_is_not_used_automatically():
    # 두 번째 평가셋 NETGEAR 형태: 90일은 '언제든 해지' 통지기간 → READY 로 보내지 않고 담당자 확인
    result = validate_renewal(termination_right_extraction(), SOURCE_TERMINATION_RIGHT, today=TODAY)
    assert result["status"] == "NEEDS_INPUT"
    assert result["needs"] == ["notice_period"]
    assert any("해지권" in w for w in result["warnings"])
    assert result["notice_deadline"] is None


def test_termination_right_confirmed_by_reviewer_becomes_ready():
    result = validate_renewal(termination_right_extraction(), SOURCE_TERMINATION_RIGHT, today=TODAY,
                              notice_input={"value": 90, "unit": "days"})
    assert result["status"] == "READY"
    assert result["notice_source"] == "담당자 입력"
    assert result["notice_deadline"] == "2028-10-02"


@pytest.mark.parametrize("sentence", [
    "unless either party gives written notice of non-renewal at least sixty (60) days before the end of the term.",
    "Either party may give notice of its intention not to renew at least sixty (60) days in advance.",
    "upon written notice of termination no later than sixty (60) days prior to the expiration of the relevant Term",
    "provided either party does not provide sixty (60) days notice of termination prior to the renewal date",
])
def test_nonrenewal_cue_recognized(sentence):
    from renewal_rules import NONRENEWAL_CUE
    assert NONRENEWAL_CUE.search(sentence)


@pytest.mark.parametrize("sentence", [
    "This Agreement may be canceled at any time without cause upon ninety (90) days written notice.",
    "Either Party may terminate this Agreement for any reason following the Initial Term upon ninety (90) days written notice.",
])
def test_termination_right_has_no_nonrenewal_cue(sentence):
    from renewal_rules import NONRENEWAL_CUE
    assert not NONRENEWAL_CUE.search(sentence)


def test_hyphenated_term_is_recognized():
    from renewal_rules import term_mentioned
    assert term_mentioned({"value": 4, "unit": "years"}, ["shall continue until the four-year anniversary"])
    assert term_mentioned({"value": 12, "unit": "months"}, ["for an initial 12-month period"])
    assert not term_mentioned({"value": 4, "unit": "years"}, ["for twenty-four years"])
