"""
renewal_rules.py — 자동갱신 통지기한 계산과 검증 규칙 [PY 전용, LLM 사용 없음]

역할:
  LLM이 추출한 값(만료일 또는 계약기간, 통지일수, 근거 문장)을 그대로 믿지 않고,
  규칙으로 확인할 수 있는 것은 모두 코드로 다시 확인한 뒤
  "승인 단계로 보내도 되는지"를 판정한다.

판정 결과 (status):
  NOT_APPLICABLE : 자동갱신 조항이 없음 → 통지 업무 대상 아님
                   (단, 원문에 자동갱신 표현이 보이면 BLOCKED 로 올린다 — v4 업무 누락 방지)
  BLOCKED        : 검증 실패 → 승인 불가, 사람이 원문을 직접 확인해야 함
  NEEDS_INPUT    : 근거는 맞지만 담당자 입력이 필요한 값이 있음 → 입력하면 다시 검증한다
                   - 기산일(계약 시작일)이 계약서에 날짜로 없음
                   - 통지기간이 일(day) 단위가 아니거나(주·월) AI가 확정하지 못함 (v5)
                   - 통지기간 근거가 갱신 거절 통지가 아니라 해지권 조항으로 보임 (v6)
  READY          : 검증 통과 → 담당자 승인 대기로 보낼 수 있음

만료일을 정하는 세 가지 경로 (expiration_source)
  1. 계약서 명시   : "until December 31, 2028" 처럼 날짜가 적혀 있음
  2. 계산(계약서)  : "three (3) years from the Effective Date" + 기산일이 계약서에 날짜로 있음
  3. 계산(담당자)  : 기간은 적혀 있으나 기산일이 없어 담당자가 입력함

판단 기준의 가정 (포트폴리오에서 반드시 함께 설명할 것):
  가정 1. 통지기한의 N일은 달력일(calendar day)로 본다.
  가정 2. 통지기한 = 만료일 − N일. 통지 '도달' 기준인지 '발송' 기준인지는 경고로 남긴다.
          주 단위는 7일로, 월 단위는 달력상 같은 날로 거슬러 센다 (그 날이 없으면 그 달 말일).
  가정 3. 기한이 주말이어도 날짜를 옮기지 않는다. 경고만 표시.
  가정 4. 기간 계산 기준 (담당자 결정: 기본 A, B는 참고로 함께 표시)
          A. 응당일의 전날 : 2027-01-01부터 3년 → 2029-12-31
             (민법 제160조와 같은 방식. 응당일이 없으면(1/31 + 1개월) 그 달의 말일)
          B. 응당일 당일   : 2027-01-01부터 3년 → 2030-01-01
"""

from datetime import date, timedelta
import calendar
import re

from common import verify_evidence, normalize_text

RULES_VERSION = "v6"         # 평가 결과에 기록해 어떤 규칙으로 판정했는지 남긴다

MAX_NOTICE_DAYS = 365        # 이보다 큰 통지일수는 추출 오류로 의심
MAX_TERM_YEARS = 50          # 이보다 긴 계약기간은 추출 오류로 의심
TERM_UNITS = ("years", "months", "days")
NOTICE_UNITS = {"days": 365, "weeks": 52, "months": 12}     # 담당자 입력 통지기간 단위와 최대값
NOTICE_UNIT_LABEL = {"days": "일", "weeks": "주", "months": "개월"}
CONVENTIONS = ("A", "B")
DEFAULT_CONVENTION = "A"

# 숫자를 영어 단어로만 쓴 계약서도 많다 ("two years"). 기간 길이 교차 확인에 쓴다.
NUMBER_WORDS = {
    1: "one", 2: "two", 3: "three", 4: "four", 5: "five", 6: "six", 7: "seven",
    8: "eight", 9: "nine", 10: "ten", 11: "eleven", 12: "twelve", 15: "fifteen",
    18: "eighteen", 20: "twenty", 24: "twenty-four", 30: "thirty", 36: "thirty-six",
}

# 업무 누락 방지(v4): AI가 "자동갱신 아님"이라고 해도 원문에 이런 표현이 있으면 사람에게 보낸다.
# 패턴은 평가셋을 제외한 CUAD 계약서(287건)로 만들었다:
#   자동갱신 정답 80건 중 66건 검출, 자동갱신 없는 207건 중 5건 오탐.
# 못 잡는 14건은 대부분 "합의하면 연장할 수 있다" 같은 선택적 갱신(자동갱신 아님)이다.
# 목적은 '정답 맞히기'가 아니라 '놓치지 않기'라서, 조금 넓게 잡고 사람이 거르게 한다.
RENEWAL_HINT_PATTERNS = [
    r"automatic(?:ally)?\s+(?:be\s+)?(?:renew|extend|continu)\w*",       # automatically renew
    r"automatic\s+(?:\w+\s+){0,2}(?:renewals?|extensions?)",              # automatic annual renewals
    r"auto[- ]?renew\w*",                                                # auto-renewal
    r"(?:renew|extend)(?:s|ed)?\s+automatically",                        # renew automatically
    r"(?:renew|extend|continue)\w*\s+(?:\w+\s+){0,6}?for\s+(?:\w+\s+){0,2}"
    r"(?:successive|additional|consecutive|subsequent|further)\b",       # renew ... for successive
    r"(?:year|month)[- ]to[- ](?:year|month)",                           # year-to-year
    r"unless\s+(?:either|one|any)\s+party\s+(?:gives?|provides?|delivers?|sends?|serves?)"
    r"\s+(?:\w+\s+){0,6}?notice",                                        # unless either party gives notice
    r"notice\s+(?:\w+\s+){0,3}(?:not\s+to\s+renew|non-\s?renewal)",       # notice of non-renewal
    r"(?:intent(?:ion)?|elect(?:s|ion)?)\s+not\s+to\s+(?:renew|extend)",   # intention not to renew
]
_RENEWAL_HINT_RX = [re.compile(p, re.IGNORECASE) for p in RENEWAL_HINT_PATTERNS]

# 통지기간 근거 구분(v6): 갱신을 '거절'하는 통지인지 보여주는 표현.
# 통지일수가 적힌 근거 문장에 이런 표현이 하나도 없으면, 그 숫자는 "언제든 90일 통지로 해지할 수 있다" 같은
# 해지권 조항의 통지기간일 수 있다 (두 번째 평가셋 NETGEAR·KUBIENT 사례).
# 표현 목록은 개발셋 25건으로만 만들었다 (Euromedia·ATMOS를 구분하고 나머지는 통과).
NONRENEWAL_CUE = re.compile(
    r"not\s+to\s+(?:renew|extend)|non-?\s?renewal|(?:desire|intention|intent|election|elect)\s+not\s+to"
    r"|(?:prior\s+to|before|preceding|in\s+advance\s+of)\s+(?:the\s+)?(?:\w+\s+){0,3}?"
    r"(?:expiration|expiry|end|renewal|anniversary|conclusion|termination\s+of\s+the\s+(?:then|initial|current))",
    re.IGNORECASE)
HINT_CONTEXT_CHARS = 120     # 걸린 표현 앞뒤로 보여줄 글자 수
MAX_HINTS = 3                # 화면에 보여줄 최대 개수


# ===== 1. 값 변환 =====
def parse_iso_date(value):
    """'YYYY-MM-DD' 문자열 → date. 형식이 틀리면 None."""
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        return None


def parse_notice_days(value):
    """통지일수를 정수로 변환. 1~365 범위가 아니면 None."""
    if isinstance(value, bool):          # True/False 가 1/0 으로 바뀌는 것 방지
        return None
    try:
        days = int(value)
    except (TypeError, ValueError):
        return None
    return days if 1 <= days <= MAX_NOTICE_DAYS else None


def parse_term_length(value):
    """{"value": 3, "unit": "years"} 형태 확인. 틀리면 None.
    v3: 단수형("year")·대문자("Years")는 같은 단위로 본다 (내용이 아닌 표기 차이)."""
    if not isinstance(value, dict):
        return None
    number, unit = value.get("value"), value.get("unit")
    if isinstance(unit, str):
        unit = unit.strip().lower()
        if unit in ("year", "month", "day"):
            unit += "s"
    if isinstance(number, bool) or not isinstance(number, int) or unit not in TERM_UNITS:
        return None
    limit = {"years": MAX_TERM_YEARS, "months": MAX_TERM_YEARS * 12, "days": MAX_TERM_YEARS * 366}[unit]
    return {"value": number, "unit": unit} if 1 <= number <= limit else None


def as_list(evidence):
    """근거는 문장 1개(str) 또는 여러 개(list) 모두 허용한다.
    자동갱신 문장과 통지 문장이 계약서에서 떨어져 있는 경우가 많기 때문."""
    if evidence is None:
        return []
    if isinstance(evidence, str):
        return [evidence] if evidence.strip() else []
    if isinstance(evidence, list):
        return [e for e in evidence if isinstance(e, str) and e.strip()]
    return []


# ===== 2. 근거 문장과 값의 교차 확인 =====
def date_mentioned(target, evidence):
    """날짜가 근거 문장에 실제로 적혀 있는지 확인한다.
    영문 계약서의 대표 표기 몇 가지만 확인한다 (예: December 31, 2028 / 31 December 2028 / 2028-12-31).
    못 찾으면 '틀렸다'가 아니라 '코드로 확인 불가 → 사람 확인'으로 처리한다."""
    text = normalize_text(" ".join(as_list(evidence))).lower()
    # v3: 표기 차이 정리 — 쉼표 제거, 빈칸 표시 밑줄(_Dec. 8_) 제거, 약어 마침표(Dec.) 제거
    text = re.sub(r"[,_]", " ", text)
    text = re.sub(r"\b(jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec)\.", r"\1", text)
    text = re.sub(r"\s+", " ", text)

    month = target.strftime("%B").lower()
    abbr = target.strftime("%b").lower()                       # dec
    day, year = target.day, target.year

    # "12th day of May 2003" / "the 8 day of December, 2005" (계약서 서문에 흔한 표기)
    if re.search(rf"\b{day}(st|nd|rd|th)? day of ({month}|{abbr}) {year}\b", text):
        return True

    candidates = [
        f"{abbr} {day} {year}",                # dec 8 2005
        f"{abbr} {day:02d} {year}",
        "sept " + f"{day} {year}" if target.month == 9 else None,
        f"{month} {day} {year}",               # december 31 2028
        f"{month} {day:02d} {year}",           # december 01 2028
        f"{month} {day}st {year}", f"{month} {day}nd {year}",
        f"{month} {day}rd {year}", f"{month} {day}th {year}",
        f"{day} {month} {year}",               # 31 december 2028
        target.isoformat(),                    # 2028-12-31
        f"{target.month}/{day}/{year}",        # 12/31/2028
    ]
    return any(c and c in text for c in candidates)


# 계약서 자신의 날짜를 가리키는 표현 → 서문의 체결일이 곧 기산일
SELF_DATE_REFERENCES = (
    "date first above written", "date first written above", "date first set forth above",
    "date hereof", "date of this agreement", "date of this document", "date of execution",
)


def start_reference_matches(start_text, start_evidence):
    """v3: AI가 제시한 기산일이 '기산 기준'과 같은 것을 가리키는지 확인한다.
    예: 기산 기준이 "the Effective Date"이면, 기산일 근거 문장에 "Effective Date"가 함께 있어야 한다.
    (개발셋 ATMOS: 기산 기준은 '완공 및 최초 인도일'인데 계약 체결일을 기산일로 가져온 오류를 막기 위함)
    - 기산 기준이 계약서 자신의 날짜("date first above written" 등)면 서문 날짜로 인정한다.
    - 기산 기준 표현이 없으면 확인할 수 없으므로 인정하지 않는다."""
    reference = normalize_text(start_text).lower().strip(' "\'')
    reference = re.sub(r"^the\s+", "", reference)
    if not reference:
        return False
    if any(ref in reference for ref in SELF_DATE_REFERENCES):
        return True
    evidence = normalize_text(" ".join(as_list(start_evidence))).lower().replace('"', "").replace("“", "").replace("”", "")
    return reference in evidence


def number_mentioned(number, evidence):
    """숫자(예: 60)가 근거 문장에 숫자로 적혀 있는지 확인한다.
    'sixty (60) days' 처럼 괄호 숫자가 함께 있는 계약서가 많다."""
    text = normalize_text(" ".join(as_list(evidence)))
    return re.search(rf"(?<!\d){number}(?!\d)", text) is not None


def term_mentioned(term, evidence):
    """계약기간 길이(예: 3 years)가 근거 문장에 숫자나 영어 단어로 적혀 있는지 확인한다.
    단위까지 맞는지 본다 (3 months 를 3 years 로 잘못 읽는 경우 방지)."""
    text = normalize_text(" ".join(as_list(evidence))).lower()
    unit = term["unit"].rstrip("s")                             # year / month / day
    numbers = [str(term["value"])]
    if term["value"] in NUMBER_WORDS:
        numbers.append(NUMBER_WORDS[term["value"]])
    # "three (3) years" 와 "four-year"(하이픈 표기, v6) 둘 다 인정. "twenty-four" 의 four 는 앞의 '-' 때문에 제외.
    pattern = rf"(?<![\w-])({'|'.join(numbers)})(?:-|(?![\w-])[\s()\d-]*){unit}"
    return re.search(pattern, text) is not None


# ===== 3. 날짜 계산 =====
def add_months(start, months):
    """start 에서 months 개월 뒤의 같은 날(응당일).
    그 달에 같은 날이 없으면(예: 1/31 + 1개월) 그 달 말일로 맞추고 clamped=True."""
    month_index = start.month - 1 + months
    year, month = start.year + month_index // 12, month_index % 12 + 1
    last_day = calendar.monthrange(year, month)[1]
    clamped = start.day > last_day
    return date(year, month, min(start.day, last_day)), clamped


def compute_term_end(start, term, convention=DEFAULT_CONVENTION):
    """기산일 + 계약기간 → 만료일 (가정 4).
    A: 응당일의 전날 (응당일이 없으면 그 달 말일)
    B: 응당일 당일"""
    if convention not in CONVENTIONS:
        raise ValueError(f"기간 계산 기준은 {CONVENTIONS} 중 하나여야 합니다.")

    if term["unit"] == "days":
        anniversary, clamped = start + timedelta(days=term["value"]), False
    else:
        months = term["value"] * 12 if term["unit"] == "years" else term["value"]
        anniversary, clamped = add_months(start, months)

    if convention == "B":
        return anniversary
    return anniversary if clamped else anniversary - timedelta(days=1)


def compute_notice_deadline(expiration, notice_days):
    """가정 1·2: 통지기한 = 만료일 − 통지일수 (달력일)."""
    return expiration - timedelta(days=notice_days)


def parse_notice_period(value):
    """담당자가 입력한 통지기간을 {"value": n, "unit": "days|weeks|months"} 로. 형식이 틀리면 None.
    dict 또는 "6 weeks" 같은 문자열을 받는다 (터미널 입력용)."""
    if isinstance(value, str):
        parts = value.strip().lower().split()
        if len(parts) != 2:
            return None
        value = {"value": parts[0], "unit": parts[1]}
    if not isinstance(value, dict):
        return None
    unit = str(value.get("unit", "")).strip().lower()
    if not unit.endswith("s"):
        unit += "s"                       # "week" → "weeks"
    number = value.get("value")
    if isinstance(number, str) and number.strip().isdigit():
        number = int(number)
    if isinstance(number, bool) or not isinstance(number, int):
        return None
    if unit not in NOTICE_UNITS or not 1 <= number <= NOTICE_UNITS[unit]:
        return None
    return {"value": number, "unit": unit}


def notice_label(period):
    """{"value": 6, "unit": "weeks"} → "6주" (화면·업무 제목용)."""
    if not period:
        return "확인 안 됨"
    return f"{period['value']}{NOTICE_UNIT_LABEL[period['unit']]}"


def compute_period_deadline(expiration, period):
    """통지기간 단위별 통지기한. 일·주는 달력일로 빼고, 월은 같은 날짜로 거슬러 센다."""
    if period["unit"] == "days":
        return compute_notice_deadline(expiration, period["value"])
    if period["unit"] == "weeks":
        return compute_notice_deadline(expiration, period["value"] * 7)
    deadline, _ = add_months(expiration, -period["value"])     # 3/31 − 1개월 → 2/28(29)
    return deadline


def find_renewal_hints(source_text, max_hints=MAX_HINTS):
    """원문에서 자동갱신을 암시하는 표현을 찾아 앞뒤 문맥과 함께 돌려준다.
    AI를 다시 부르지 않는 단순 키워드 검사다 (비용 없음, 결과가 항상 같음)."""
    if not source_text:
        return []
    found = []                      # (시작 위치, 문맥)
    for rx in _RENEWAL_HINT_RX:
        for m in rx.finditer(source_text):
            # 이미 찾은 문맥과 겹치면 같은 문장으로 보고 건너뛴다
            if any(abs(m.start() - pos) < HINT_CONTEXT_CHARS for pos, _ in found):
                continue
            start = max(0, m.start() - HINT_CONTEXT_CHARS)
            end = min(len(source_text), m.end() + HINT_CONTEXT_CHARS)
            snippet = " ".join(source_text[start:end].split())   # 줄바꿈·연속 공백 정리
            found.append((m.start(), f"…{snippet}…"))
    found.sort()                    # 원문 순서대로
    return [snippet for _, snippet in found[:max_hints]]


# ===== 4. 종합 판정 =====
def _result(status, errors, warnings, **values):
    base = {
        "status": status,
        "expiration_date": None,
        "expiration_source": None,
        "term_convention": None,
        "notice_days": None,
        "notice_deadline": None,
        "errors": errors,
        "warnings": warnings,
        "renewal_hints": [],      # v4: AI가 '자동갱신 아님'인데 원문에서 찾은 자동갱신 표현
        "notice_period": None,    # v5: 통지기간 {"value", "unit"} — 주·월 단위도 표현
        "notice_source": None,    # v5: "계약서 (AI 추출·검증)" 또는 "담당자 입력"
        "needs": [],              # v5: NEEDS_INPUT 일 때 담당자가 넣어야 할 값 목록
    }
    base.update(values)
    return base


def validate_renewal(extraction, source_text, today=None,
                     start_date_input=None, convention=DEFAULT_CONVENTION,
                     notice_input=None):
    """LLM 추출 결과를 검증하고 판정 결과를 돌려준다.

    extraction 예 (r2 형식, r1 형식의 str 근거도 허용):
      {
        "auto_renewal": true,
        "expiration_date": null,                          # 날짜가 명시된 경우만
        "term_length": {"value": 3, "unit": "years"},     # 기간만 적힌 경우
        "term_start_text": "the Effective Date",          # 기산 기준 원문 표현
        "term_start_date": null,                          # 기산일이 계약서에 날짜로 있을 때만
        "notice_days": 60,
        "expiration_evidence": ["...원문..."],
        "renewal_evidence": ["...원문...", "...원문..."],
        "start_evidence": ["...기산일이 적힌 원문..."]
      }

    start_date_input: 담당자가 입력한 기산일 (date). 계약서에 기산일이 없을 때 사용.
    convention: 기간 계산 기준 "A"(기본) 또는 "B".
    notice_input: 담당자가 입력한 통지기간 {"value": 6, "unit": "weeks"}.
                  AI가 통지일수를 null 로 낸 경우(주·월 단위, 또는 확정 못함)에만 쓴다.
    """
    today = today or date.today()
    errors, warnings = [], []

    auto_renewal = extraction.get("auto_renewal")

    # (1-a) 판단 불가 값은 '해당 없음'으로 넘기지 않는다 (업무 누락 방지, Fail-Safe)
    if not isinstance(auto_renewal, bool):
        return _result("BLOCKED",
                       [f"자동갱신 여부를 판단할 수 없습니다 (값: {auto_renewal!r}). 원문을 확인하세요."], [])

    # (1-b) 자동갱신 조항이 없으면 통지 업무 자체가 필요 없다
    if auto_renewal is False:
        # (1-c) 단, 원문에 자동갱신 표현이 보이면 AI의 '아님'을 믿지 않고 사람에게 보낸다.
        #       NOT_APPLICABLE 은 아무도 다시 보지 않으므로, 여기서 놓치면 업무 누락이 된다.
        hints = find_renewal_hints(source_text)
        if hints:
            return _result("BLOCKED", [
                f"AI는 자동갱신 조항이 없다고 판단했지만, 원문에서 자동갱신을 암시하는 표현 {len(hints)}곳을 찾았습니다. "
                "아래 문맥을 보고 실제 자동갱신 조항인지 확인하세요."], [], renewal_hints=hints)
        return _result("NOT_APPLICABLE", [], [
            "자동갱신 조항이 확인되지 않아 통지 업무를 만들지 않습니다. "
            "조항 누락이 아닌지 원문 확인을 권장합니다."])

    exp_ev = as_list(extraction.get("expiration_evidence"))
    ren_ev = as_list(extraction.get("renewal_evidence"))
    start_ev = as_list(extraction.get("start_evidence"))

    # (2) 근거 문장이 원문에 그대로 있는지 — 문장마다 따로 확인
    def check_evidence(sentences, label, required):
        if required and not sentences:
            errors.append(f"{label} 근거 문장이 없습니다.")
        for i, sentence in enumerate(sentences, 1):
            if not verify_evidence(sentence, source_text):
                errors.append(f"{label} 근거 문장 {i}이(가) 계약서 원문과 일치하지 않습니다.")

    check_evidence(ren_ev, "자동갱신", required=True)
    check_evidence(exp_ev, "만료일·계약기간", required=True)
    check_evidence(start_ev, "기산일", required=False)

    # (3) 통지기간
    needs = []                    # 담당자가 입력해야 할 값
    period, notice_source = None, None
    raw_days = extraction.get("notice_days")

    # (3-0) AI가 숫자를 냈더라도, 그 숫자가 적힌 근거 문장에 '갱신 거절' 표현이 없으면 해지권 조항일 수 있다 (v6)
    basis_unclear = False
    if raw_days is not None:
        days_checked = parse_notice_days(raw_days)
        if days_checked is not None:
            hits = [s for s in ren_ev if number_mentioned(days_checked, [s])]
            basis_unclear = bool(hits) and not any(NONRENEWAL_CUE.search(normalize_text(s)) for s in hits)

    if raw_days is None or basis_unclear:
        # (3-a) AI가 null: 프롬프트상 "주·월 단위이거나 통지기간을 확정 못함"이라는 뜻.
        #       또는 AI 숫자의 근거가 해지권 조항으로 보임(v6).
        #       AI에게 환산·해석을 시키지 않고, 근거 문장을 본 담당자가 단위째 입력한다.
        if notice_input is not None:
            period = parse_notice_period(notice_input)
            if period is None:
                errors.append(f"입력한 통지기간({notice_input!r})의 형식이 올바르지 않습니다 "
                              f"(1~365일, 1~52주, 1~12개월).")
            else:
                notice_source = "담당자 입력"
                if ren_ev and not number_mentioned(period["value"], ren_ev):
                    # 오타 방지용 경고 — 담당자 판단을 막지는 않는다
                    warnings.append(f"입력한 통지기간의 숫자({period['value']})가 자동갱신 근거 문장에 보이지 않습니다. "
                                    "원문의 통지 조항을 다시 확인하세요.")
        else:
            needs.append("notice_period")
            if basis_unclear:
                warnings.append(f"AI가 낸 통지일수({days_checked}일)의 근거 문장에 '갱신 거절' 표현이 없습니다. "
                                "'언제든 통지로 해지할 수 있다'는 해지권 조항일 수 있어 그대로 쓰지 않습니다. "
                                "갱신을 막는 데 쓸 통지기간이 맞으면 담당자가 입력하고, 아니면 반려하세요.")
            else:
                warnings.append("통지기간이 일(day) 단위로 확정되지 않았습니다 (주·월 단위이거나 통지 조항 없음). "
                                "근거 문장을 보고 담당자가 통지기간을 입력해야 합니다. "
                                "통지 조항이 없다면 반려하세요.")
    else:
        # (3-b) AI가 숫자를 냄: 형식 + 근거 문장과 교차 확인 (틀리면 AI 오류로 보고 BLOCKED)
        notice_days = parse_notice_days(raw_days)
        if notice_days is None:
            errors.append(f"통지일수가 1~{MAX_NOTICE_DAYS} 범위의 정수가 아닙니다 (값: {raw_days!r}).")
        elif ren_ev and not number_mentioned(notice_days, ren_ev):
            errors.append(f"통지일수({notice_days}일)가 자동갱신 근거 문장에서 확인되지 않습니다.")
        else:
            period, notice_source = {"value": notice_days, "unit": "days"}, "계약서 (AI 추출·검증)"

    # (4) 만료일 결정 — 세 가지 경로 중 하나
    expiration, source = None, None
    explicit = extraction.get("expiration_date")
    term = parse_term_length(extraction.get("term_length"))

    if explicit is not None:
        # 경로 1: 계약서에 날짜가 명시됨
        expiration = parse_iso_date(explicit)
        if expiration is None:
            errors.append("만료일이 YYYY-MM-DD 형식이 아닙니다.")
        elif exp_ev and not date_mentioned(expiration, exp_ev):
            errors.append(f"만료일({expiration})이 만료일 근거 문장에서 확인되지 않습니다.")
            expiration = None
        else:
            source = "계약서 명시"

    elif term is not None:
        # 경로 2·3: 기간만 적혀 있음 → 기산일 + 기간으로 계산
        if exp_ev and not term_mentioned(term, exp_ev):
            errors.append(f"계약기간({term['value']} {term['unit']})이 근거 문장에서 확인되지 않습니다.")

        start_from_contract = parse_iso_date(extraction.get("term_start_date"))
        if start_from_contract and not (start_ev and date_mentioned(start_from_contract, start_ev)):
            warnings.append(f"AI가 제시한 기산일({start_from_contract})을 근거 문장에서 확인하지 못해 사용하지 않습니다.")
            start_from_contract = None
        elif start_from_contract and not start_reference_matches(extraction.get("term_start_text"), start_ev):
            warnings.append(f"AI가 제시한 기산일({start_from_contract})의 근거 문장이 기산 기준"
                            f"('{extraction.get('term_start_text')}')과 같은 것을 가리키는지 확인할 수 없어 사용하지 않습니다.")
            start_from_contract = None

        if start_date_input is not None:
            start, source = start_date_input, "계산 (기산일 담당자 입력)"
        elif start_from_contract is not None:
            start, source = start_from_contract, "계산 (기산일 계약서 명시)"
        else:
            start = None
            needs.append("term_start_date")
            label = extraction.get("term_start_text") or "계약 시작일"
            warnings.append(f"계약기간은 '{term['value']} {term['unit']}'이지만 기산일('{label}')이 "
                            "계약서에 날짜로 없습니다. 담당자가 기산일을 입력해야 합니다.")

        if start is not None:
            expiration = compute_term_end(start, term, convention)
            other = "B" if convention == "A" else "A"
            other_exp = compute_term_end(start, term, other)
            other_text = f"{other} 기준이면 만료일 {other_exp}"
            if period:
                other_text += f", 통지기한 {compute_period_deadline(other_exp, period)}"
            warnings.append(f"만료일은 기산일 {start} + {term['value']} {term['unit']}를 "
                            f"기준 {convention}({'응당일 전날' if convention == 'A' else '응당일'})로 계산했습니다. "
                            f"({other_text})")
    else:
        errors.append("만료일도 계약기간도 확인되지 않습니다.")

    # (5) 통지기한 계산
    deadline = None
    if expiration and period:
        deadline = compute_period_deadline(expiration, period)
        if deadline < today:
            warnings.append(f"통지기한({deadline})이 이미 지났습니다. "
                            "자동갱신 이후의 현재 계약기간 기준으로 다시 확인하세요.")
        if deadline.weekday() >= 5:
            warnings.append(f"통지기한({deadline})이 주말입니다. 실제 발송 가능일을 확인하세요.")

    warnings.append("통지 '도달' 기준인지 '발송' 기준인지는 계약의 통지 조항을 확인하세요.")

    if errors:
        status = "BLOCKED"
    elif needs:
        status = "NEEDS_INPUT"
    else:
        status = "READY"

    return _result(
        status, errors, warnings,
        expiration_date=expiration.isoformat() if expiration else None,
        expiration_source=source,
        term_convention=convention if source and source.startswith("계산") else None,
        notice_days=period["value"] if period and period["unit"] == "days" else None,
        notice_deadline=deadline.isoformat() if deadline else None,
        notice_period=period,
        notice_source=notice_source,
        needs=needs,
    )
