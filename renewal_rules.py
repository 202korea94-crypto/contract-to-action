"""
renewal_rules.py — 자동갱신 통지기한 계산과 검증 규칙 [PY 전용, LLM 사용 없음]

역할:
  LLM이 추출한 값(만료일, 통지일수, 근거 문장)을 그대로 믿지 않고,
  규칙으로 확인할 수 있는 것은 모두 코드로 다시 확인한 뒤
  "승인 단계로 보내도 되는지"를 판정한다.

판정 결과 (status):
  NOT_APPLICABLE : 자동갱신 조항이 없음 → 통지 업무 대상 아님
  BLOCKED        : 검증 실패 → 승인 불가, 사람이 원문을 직접 확인해야 함
  READY          : 검증 통과 → 담당자 승인 대기로 보낼 수 있음

판단 기준의 가정 (포트폴리오에서 반드시 함께 설명할 것):
  가정 1. "at least N days before the end of the term" 의 N일은 달력일(calendar day)로 본다.
  가정 2. 통지기한 = 만료일 − N일. 이 날까지 통지가 "도달"해야 하는지 "발송"이면 되는지는
          계약의 통지 조항(notice clause)에 따라 다르므로 코드가 판단하지 않고 경고로 남긴다.
  가정 3. 기한이 주말이어도 날짜를 옮기지 않는다 (영업일 규정은 계약마다 다름). 경고만 표시.
"""

from datetime import date, timedelta
import re

from common import verify_evidence, normalize_text

MAX_NOTICE_DAYS = 365   # 이보다 큰 통지일수는 추출 오류로 의심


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


# ===== 2. 근거 문장과 값의 교차 확인 =====
def date_mentioned(target, evidence):
    """만료일이 근거 문장에 실제로 적혀 있는지 확인한다.
    영문 계약서의 대표 표기 몇 가지만 확인한다 (예: December 31, 2028 / 31 December 2028 / 2028-12-31).
    여기서 못 찾으면 '틀렸다'가 아니라 '코드로 확인 불가 → 사람 확인'으로 처리한다."""
    text = normalize_text(evidence).lower().replace(",", "")
    month = target.strftime("%B").lower()
    day, year = target.day, target.year

    candidates = [
        f"{month} {day} {year}",               # december 31 2028
        f"{month} {day:02d} {year}",           # december 01 2028
        f"{day} {month} {year}",               # 31 december 2028
        target.isoformat(),                    # 2028-12-31
        f"{target.month}/{day}/{year}",        # 12/31/2028
    ]
    return any(c in text for c in candidates)


def number_mentioned(number, evidence):
    """통지일수(예: 60)가 근거 문장에 숫자로 적혀 있는지 확인한다.
    'sixty (60) days' 처럼 괄호 숫자가 함께 있는 계약서가 많다.
    숫자 없이 'sixty days'만 있으면 확인 불가로 처리한다."""
    return re.search(rf"(?<!\d){number}(?!\d)", normalize_text(evidence)) is not None


# ===== 3. 통지기한 계산 =====
def compute_notice_deadline(expiration, notice_days):
    """가정 1·2: 통지기한 = 만료일 − 통지일수 (달력일)."""
    return expiration - timedelta(days=notice_days)


# ===== 4. 종합 판정 =====
def validate_renewal(extraction, source_text, today=None):
    """LLM 추출 결과를 검증하고 판정 결과를 돌려준다.

    extraction 예:
      {
        "auto_renewal": true,
        "expiration_date": "2028-12-31",
        "notice_days": 60,
        "expiration_evidence": "...원문...",
        "renewal_evidence": "...원문..."
      }

    반환:
      {
        "status": "READY" | "BLOCKED" | "NOT_APPLICABLE",
        "expiration_date": "2028-12-31" 또는 None,
        "notice_days": 60 또는 None,
        "notice_deadline": "2028-11-01" 또는 None,
        "errors":   [승인을 막는 문제],
        "warnings": [승인은 가능하지만 담당자가 꼭 볼 사항],
      }
    """
    today = today or date.today()
    errors, warnings = [], []

    auto_renewal = extraction.get("auto_renewal")

    # (1-a) 자동갱신 여부를 판단할 수 없는 값(null, "true" 같은 문자열 등)은
    #       "자동갱신 없음"으로 넘기지 않고 사람 확인으로 보낸다.
    #       조용히 '해당 없음' 처리하면 통지 업무가 누락되기 때문 (Fail-Safe).
    if not isinstance(auto_renewal, bool):
        return {
            "status": "BLOCKED",
            "expiration_date": extraction.get("expiration_date"),
            "notice_days": None,
            "notice_deadline": None,
            "errors": [f"자동갱신 여부를 판단할 수 없습니다 (값: {auto_renewal!r}). 원문을 확인하세요."],
            "warnings": [],
        }

    # (1-b) 자동갱신 조항이 없으면 통지 업무 자체가 필요 없다
    if auto_renewal is False:
        return {
            "status": "NOT_APPLICABLE",
            "expiration_date": extraction.get("expiration_date"),
            "notice_days": None,
            "notice_deadline": None,
            "errors": [],
            "warnings": ["자동갱신 조항이 확인되지 않아 통지 업무를 만들지 않습니다. "
                         "조항 누락이 아닌지 원문 확인을 권장합니다."],
        }

    # (2) 값 형식 확인
    expiration = parse_iso_date(extraction.get("expiration_date"))
    notice_days = parse_notice_days(extraction.get("notice_days"))

    if expiration is None:
        errors.append("만료일이 없거나 YYYY-MM-DD 형식이 아닙니다.")
    if notice_days is None:
        errors.append(f"통지일수가 없거나 1~{MAX_NOTICE_DAYS} 범위의 정수가 아닙니다.")

    # (3) 근거 문장이 원문에 그대로 있는지 (AI가 문장을 바꾸거나 지어내지 않았는지)
    exp_ev = extraction.get("expiration_evidence") or ""
    ren_ev = extraction.get("renewal_evidence") or ""

    if not verify_evidence(exp_ev, source_text):
        errors.append("만료일 근거 문장이 계약서 원문과 일치하지 않습니다.")
    if not verify_evidence(ren_ev, source_text):
        errors.append("자동갱신 근거 문장이 계약서 원문과 일치하지 않습니다.")

    # (4) 추출한 값이 근거 문장에 실제로 적혀 있는지 (값과 근거의 교차 확인)
    if expiration and exp_ev and not date_mentioned(expiration, exp_ev):
        errors.append(f"만료일({expiration})이 만료일 근거 문장에서 확인되지 않습니다.")
    if notice_days and ren_ev and not number_mentioned(notice_days, ren_ev):
        errors.append(f"통지일수({notice_days}일)가 자동갱신 근거 문장에서 확인되지 않습니다.")

    # (5) 통지기한 계산 — 값이 모두 있을 때만
    deadline = None
    if expiration and notice_days:
        deadline = compute_notice_deadline(expiration, notice_days)

        if deadline < today:
            warnings.append(f"통지기한({deadline})이 이미 지났습니다. 갱신 여부를 즉시 확인하세요.")
        if deadline.weekday() >= 5:
            warnings.append(f"통지기한({deadline})이 주말입니다. 실제 발송 가능일을 확인하세요.")

    warnings.append("통지 '도달' 기준인지 '발송' 기준인지는 계약의 통지 조항을 확인하세요.")

    return {
        "status": "BLOCKED" if errors else "READY",
        "expiration_date": expiration.isoformat() if expiration else None,
        "notice_days": notice_days,
        "notice_deadline": deadline.isoformat() if deadline else None,
        "errors": errors,
        "warnings": warnings,
    }
