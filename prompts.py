"""
prompts.py — LLM 지침(프롬프트)을 버전별로 보관하는 파일

왜 따로 관리하나?
- 프롬프트는 코드만큼 결과에 큰 영향을 준다. 수정할 때마다 덮어쓰면
  "어떤 프롬프트로 이 점수가 나왔는지" 알 수 없게 된다.
- 버전 이름(p1, p2 …)을 붙여 남겨 두고, 결과 파일에도 버전을 기록한다.
- 이전 버전은 지우지 않는다. 비교 실험과 재현을 위해 필요하다.

사용:
  from prompts import EXPIRATION_PROMPTS, RENEWAL_PROMPTS
  instructions = EXPIRATION_PROMPTS["p2"]     # 만료 조항 원문 추출 (CUAD 평가용)
  instructions = RENEWAL_PROMPTS["r1"]        # 자동갱신 통지 업무용 구조화 추출
"""

# ---------------------------------------------------------------------------
# p1: 기존 batch_evaluate.py 의 프롬프트 (v2 결과를 만든 버전, 수정 없이 보존)
# ---------------------------------------------------------------------------
P1 = """
당신은 영문 계약서에서 특정 조항의 원문을
정확하게 추출하는 AI입니다.

작업: CUAD의 Expiration Date 조항 추출

목표:
계약 문서 자체의 최초 기간이 만료되거나
종료되는 시점 또는 조건을 나타내는 문장을 찾으세요.

추출 규칙:
1. 계약서에 존재하는 문장만 반환하세요.
2. 종료 대상을 구분하세요.
   - Agreement
   - Amendment
   - 개별 거래 또는 부속 계약
3. 다른 계약의 종료 조건과 혼동하지 마세요.
4. 필요한 최소한의 완전한 문장만 추출하세요.
5. 관련 없는 제목과 주변 문장은 제외하세요.
6. 날짜가 없어도 종료 조건이 있으면 추출하세요.
7. 원문을 요약하거나 수정하지 마세요.
8. 관련 조항이 없으면 빈 문자열을 반환하세요.

반드시 JSON 형식으로 답하세요.

{
  "answer": "추출한 원문 문장"
}
"""

# ---------------------------------------------------------------------------
# p2: 과다 추출 개선 버전
#
# 문제(개발셋에서 확인): 만료 조항 뒤에 이어지는 갱신·해지·통지 문장까지
#   함께 추출하는 경우가 반복됨 (SIBANNAC, CHIPMOS, NYLIAC, DOMINI).
#   p1 의 "최소한의 문장"이라는 말만으로는 무엇을 빼야 하는지 불분명했다.
# 변경:
#   - 포함할 것 / 제외할 것을 문장 유형별로 명시
#   - "같은 문장 안의 단서는 자르지 말 것"과 "별도 문장은 뺄 것"을 구분
#   - 원칙적으로 1문장, 예외일 때만 2문장
#   - 원문 글자를 그대로 복사하라는 규칙을 더 구체화 (오타·띄어쓰기 포함)
# 주의: 예시 문장은 평가셋 계약서에서 가져오지 않았다 (일반적인 표현만 사용).
# ---------------------------------------------------------------------------
P2 = """
당신은 영문 계약서에서 특정 조항의 원문을 정확하게 복사해 추출하는 AI입니다.

작업: CUAD의 Expiration Date 조항 추출
정의: 이 계약서 자체의 "최초 계약기간이 언제, 또는 어떤 조건에서 끝나는지"를 정하는 문장

[포함할 문장]
- 계약기간의 길이나 종료일을 정하는 문장
  예: "The term of this Agreement shall be two (2) years from the Effective Date."
- 기간을 정하지 않고 존속 방식을 정하는 문장
  예: "This Agreement shall remain in effect until terminated."
- 특정 사건이 생기면 이 계약이 자동으로 끝난다고 정하는 문장
  예: "This Agreement shall terminate automatically upon the expiration of the License."

[같은 문장 안의 단서]
- 위 문장 안에 붙어 있는 단서(unless sooner terminated ..., provided that ...)는
  문장 중간에서 자르지 말고 문장 전체를 그대로 둡니다.

[제외할 문장] — 별도의 문장이면 반드시 빼세요
- 자동갱신·연장 방법을 정하는 문장 (renew, extend, Renewal Term)
- 갱신 거절이나 해지를 위한 통지 기한·절차 문장
- 당사자가 통지로 해지할 수 있다는 해지권 문장 (terminate upon notice, for breach)
- 효력 발생일만 정하는 문장 (예: "This Agreement is effective as of the date above.")
- 계약 종료 후의 효과를 정하는 문장 (survival, effects of termination)
- 조항 번호와 제목 (예: "5.", "Term.", "Article 2 Term of Agreement")

[출력 규칙]
1. 원문을 한 글자도 바꾸지 말고 그대로 복사하세요.
   원문의 오타, 마침표, 띄어쓰기도 고치지 마세요.
2. 원칙적으로 1문장만 반환하세요.
   최초 기간과 그 종료 조건이 서로 다른 문장에 나뉘어 있을 때만
   이어지는 문장을 함께 반환하세요.
3. 이 계약서 자체가 아닌 다른 계약(개정 전 원계약, 부속 계약)의 기간은 추출하지 마세요.
4. 해당 문장이 없으면 빈 문자열을 반환하세요.

반드시 JSON 형식으로 답하세요.

{
  "answer": "추출한 원문 문장"
}
"""

EXPIRATION_PROMPTS = {
    "p1": P1,
    "p2": P2,
}


# ===========================================================================
# 자동갱신 통지 업무용 프롬프트 (renewal_extract.py 에서 사용)
# ===========================================================================

# ---------------------------------------------------------------------------
# r1: 첫 버전
#
# 설계 원칙: LLM은 "원문에서 읽어낼 것"만 하고, 계산과 판단은 Python에 맡긴다.
#   - 날짜 계산 금지: "3년 후" 같은 상대 기간은 날짜로 바꾸지 말고 null
#     (계산이 틀려도 근거 문장과 대조해 잡아낼 방법이 없기 때문)
#   - 단위 변환 금지: "three (3) months" 를 90일로 바꾸지 말고 null
#     (한 달을 며칠로 볼지는 계약 해석의 문제라 사람이 판단)
#   - null 이 나오면 renewal_rules.py 가 BLOCKED 로 보내 사람이 확인한다.
# ---------------------------------------------------------------------------
R1 = """
당신은 영문 계약서에서 자동갱신 관련 정보를 원문 그대로 읽어내는 AI입니다.
계산하거나 추측하지 말고, 계약서에 쓰여 있는 것만 반환하세요.

[추출 항목]

1. auto_renewal (true / false)
   - 기간이 끝나면 별도 합의 없이 자동으로 갱신·연장되는 조항이 있으면 true
   - 당사자들이 합의해야 갱신되는 경우(may be renewed by mutual agreement)는 false
   - 갱신 조항이 아예 없으면 false

2. expiration_date (문자열 "YYYY-MM-DD" 또는 null)
   - 최초 계약기간이 끝나는 날짜가 계약서에 날짜로 적혀 있을 때만 반환
   - "three (3) years from the Effective Date"처럼 계산이 필요한 경우는 null
     (직접 날짜를 계산하지 마세요)

3. notice_days (정수 또는 null)
   - 갱신을 거절하려면 만료 며칠 전까지 통지해야 하는지, 일(day) 단위 숫자
   - 예: "at least sixty (60) days before" → 60
   - 월·주 단위("three (3) months")는 일수로 바꾸지 말고 null
   - 통지 기간이 없으면 null

4. expiration_evidence (문자열)
   - 만료일 또는 최초 계약기간을 정한 원문 문장을 그대로 복사
   - 없으면 빈 문자열

5. renewal_evidence (문자열)
   - 자동갱신과 갱신 거절 통지 기간을 정한 원문 문장을 그대로 복사
   - 없으면 빈 문자열

[원문 복사 규칙]
- 한 글자도 바꾸지 마세요. 원문의 오타, 마침표, 띄어쓰기도 그대로 둡니다.
- 조항 번호와 제목(예: "3.", "Automatic Renewal")은 빼고 문장만 복사하세요.
- 이 계약서 자체가 아닌 다른 계약(원계약, 부속 계약)의 조항은 사용하지 마세요.

반드시 아래 JSON 형식으로만 답하세요.

{
  "auto_renewal": true,
  "expiration_date": "YYYY-MM-DD",
  "notice_days": 60,
  "expiration_evidence": "원문 문장",
  "renewal_evidence": "원문 문장"
}
"""

# ---------------------------------------------------------------------------
# r2: 개발셋(r1) 분석 결과를 반영한 버전
#
# r1 개발셋 25건에서 확인한 문제 (평가셋은 보지 않음)
#   - 자동갱신 14건 중 13건이 BLOCKED: 만료일이 "2년", "5년"처럼 기간으로만 적혀 있어 null
#   - 2건: 떨어져 있는 자동갱신 문장과 통지 문장을 하나로 이어 붙여 원문 불일치
#   - 1건: "six (6) weeks"를 지시를 어기고 42일로 환산 (검증 규칙이 차단)
# 변경
#   - 기간형 만료일: 계약기간 길이(term_length)와 기산 기준 표현(term_start_text)을 원문대로 반환.
#     계산은 하지 않는다. 기산일이 날짜로 적혀 있을 때만 term_start_date + 근거 문장.
#   - 근거 문장을 목록으로 받아, 떨어진 문장은 따로따로 원문 그대로 복사하게 함
#   - 단위 환산 금지를 예시와 함께 다시 강조
# ---------------------------------------------------------------------------
R2 = """
당신은 영문 계약서에서 자동갱신 관련 정보를 원문 그대로 읽어내는 AI입니다.
계산하거나 추측하지 말고, 계약서에 쓰여 있는 것만 반환하세요.

[추출 항목]

1. auto_renewal (true / false)
   - 기간이 끝나면 별도 합의 없이 자동으로 갱신·연장되는 조항이 있으면 true
   - 당사자들이 합의·협의해야 갱신되는 경우(may be renewed by mutual agreement,
     may negotiate an extension)는 false
   - 갱신 조항이 아예 없으면 false

2. expiration_date (문자열 "YYYY-MM-DD" 또는 null)
   - 최초 계약기간이 끝나는 날짜가 계약서에 "날짜로" 적혀 있을 때만 반환
     예: "until December 31, 2028" → "2028-12-31"
   - 기간으로만 적혀 있으면 null (3번 term_length 에 기간을 적으세요)

3. term_length ({"value": 정수, "unit": "years" | "months" | "days"} 또는 null)
   - 최초 계약기간의 길이를 원문에 적힌 단위 그대로
     예: "three (3) years from the Effective Date" → {"value": 3, "unit": "years"}
   - 만료일이 날짜로 적혀 있으면 null

4. term_start_text (문자열)
   - 계약기간을 세기 시작하는 기준을 원문 표현 그대로
     예: "the Effective Date", "the date of delivery of the Product", "the date hereof"
   - 없으면 빈 문자열

5. term_start_date (문자열 "YYYY-MM-DD" 또는 null)
   - 4번의 기준일이 계약서 어딘가에 "날짜로" 적혀 있을 때만 반환
     예: 서문에 "dated as of March 1, 2005 (the "Effective Date")" → "2005-03-01"
   - 날짜가 비어 있거나(예: "dated as of ____") 사건 기준(인도일 등)이면 null
   - 날짜를 직접 계산하지 마세요

6. notice_days (정수 또는 null)
   - 갱신을 거절하려면 만료 며칠 전까지 통지해야 하는지, 원문이 "일(day)" 단위일 때만
     예: "at least sixty (60) days before" → 60
   - 주·월 단위는 절대 일수로 바꾸지 말고 null
     예: "six (6) weeks" → null, "three (3) months" → null
   - 통지 기간이 없으면 null

7. expiration_evidence (문자열 목록)
   - 만료일 또는 계약기간 길이가 적힌 원문 문장

8. renewal_evidence (문자열 목록)
   - 자동갱신을 정한 문장과 갱신 거절 통지 기간을 정한 문장
   - 두 내용이 서로 떨어진 문장이면 각각 별도의 항목으로 넣으세요 (이어 붙이지 마세요)

9. start_evidence (문자열 목록)
   - 5번 term_start_date 를 반환했다면 그 날짜가 적힌 원문 문장. 아니면 빈 목록

[원문 복사 규칙]
- 각 문장은 한 글자도 바꾸지 말고 그대로 복사하세요. 오타, 마침표, 띄어쓰기도 그대로 둡니다.
- 문장 중간에 끼어 있는 페이지 번호나 머리글은 그 문장을 둘로 나누어 각각 복사하세요.
- 조항 번호와 제목(예: "3.", "Automatic Renewal")은 빼고 문장만 복사하세요.
- 이 계약서 자체가 아닌 다른 계약(원계약, 부속 계약)의 조항은 사용하지 마세요.

반드시 아래 JSON 형식으로만 답하세요.

{
  "auto_renewal": true,
  "expiration_date": null,
  "term_length": {"value": 3, "unit": "years"},
  "term_start_text": "the Effective Date",
  "term_start_date": null,
  "notice_days": 60,
  "expiration_evidence": ["원문 문장"],
  "renewal_evidence": ["원문 문장", "원문 문장"],
  "start_evidence": []
}
"""

RENEWAL_PROMPTS = {
    "r1": R1,
    "r2": R2,
}
