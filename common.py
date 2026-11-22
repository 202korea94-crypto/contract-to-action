"""
여러 스크립트가 함께 쓰는 설정·검증·평가 함수 모음.

왜 따로 뺐나?
- 기존에는 normalize / token_f1 이 파일마다 조금씩 달라서
  같은 "근거 검증 통과", 같은 "Token F1"이라도 스크립트별로 의미가 달랐다.
- 기준을 한 곳에서 관리해야 실험 결과끼리 비교할 수 있다.
"""

from pathlib import Path
from collections import Counter
import json
import re
import string

# ===== 공통 설정 =====
FOLDER = Path(__file__).parent
DATA_PATH = FOLDER / "data" / "CUAD_v1.json"
MODEL = "gpt-4.1-mini"

# 프롬프트나 추출 방법을 고치는 데 사용한 "개발용" 계약서.
# 이 계약서로 최종 성능을 재면 본 문제로 시험을 보는 셈이므로
# 평가셋에서 반드시 제외한다.
DEV_CONTRACTS = (
    # batch_evaluate_v1.py 에서 반복 테스트
    "LohaCompanyltd_",
    "VEONEER,INC_",
    "DOMINIADVISORTRUST_",
    # span / anchor / BM25 실험에서 사용
    "SIBANNAC,INC_",
    "NYLIACVARIABLEANNUITY",
    "CHIPMOSTECHNOLOGIES",
)

# 이보다 짧은 근거는 "원문 일치"로 인정하지 않는다.
# 예: "Agreement" 한 단어는 거의 모든 계약서에 있으므로 근거가 될 수 없다.
MIN_EVIDENCE_CHARS = 20

# 계약서 원문에는 둥근 따옴표(’ “)가, LLM 출력에는 곧은 따옴표(' ")가
# 섞여 나오는 경우가 많다. 내용은 같은데 따옴표 모양 때문에
# 검증에 실패하지 않도록 통일한다.
_CHAR_MAP = str.maketrans({
    "‘": "'", "’": "'",
    "“": '"', "”": '"',
    " ": " ",
})


# ===== 1. 근거 검증 (원문에 그대로 있는가?) =====
def normalize_text(value):
    """공백과 따옴표 모양만 통일한다.
    대소문자와 문장부호는 유지한다. '원문을 그대로 복사했는가'를
    보는 목적이므로 기준을 느슨하게 만들면 안 된다."""
    text = str(value or "").translate(_CHAR_MAP)
    return re.sub(r"\s+", " ", text).strip()


def verify_evidence(evidence, source):
    """evidence가 source(계약서 원문)에 그대로 존재하면 True.
    주의: 문자열이 존재한다는 뜻일 뿐, 올바른 조항이라는 뜻은 아니다."""
    ev = normalize_text(evidence)

    if len(ev) < MIN_EVIDENCE_CHARS:
        return False

    return ev in normalize_text(source)


# ===== 2. 점수 계산 (CUAD 정답과 얼마나 같은가?) =====
def normalize_answer(value):
    """점수 계산용 정규화 (SQuAD 평가 방식과 유사).
    - 소문자 변환
    - 맨 앞 조항 번호 제거 (예: "2.1. ", "23. ")
    - 문장부호 제거: "2028." 과 "2028" 을 같은 단어로 보기 위함
    """
    text = normalize_text(value).lower()
    text = re.sub(r"^\d+(?:\.\d+)*\.\s+", "", text)
    text = "".join(
        " " if ch in string.punctuation else ch
        for ch in text
    )
    return " ".join(text.split())


def exact_match(prediction, golds):
    pred = normalize_answer(prediction)
    return bool(pred) and any(
        pred == normalize_answer(g) for g in golds
    )


def token_f1(prediction, gold):
    pred = normalize_answer(prediction).split()
    ref = normalize_answer(gold).split()

    if not pred or not ref:
        return 0.0

    overlap = sum((Counter(pred) & Counter(ref)).values())

    if overlap == 0:
        return 0.0

    precision = overlap / len(pred)
    recall = overlap / len(ref)
    return 2 * precision * recall / (precision + recall)


def best_f1(prediction, golds):
    return max((token_f1(prediction, g) for g in golds), default=0.0)


# ===== 3. CUAD 데이터 =====
def load_cuad():
    if not DATA_PATH.exists():
        raise FileNotFoundError(
            f"{DATA_PATH} 가 없습니다. prepare_cuad.py 를 먼저 실행하세요."
        )
    with open(DATA_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def get_expiration_qa(contract):
    """계약서 1건에서 (원문, Expiration Date 정답 목록)을 꺼낸다.
    정답이 없는 계약서는 golds 가 빈 리스트."""
    for paragraph in contract["paragraphs"]:
        for qa in paragraph["qas"]:
            if "expiration date" not in qa["question"].lower():
                continue
            golds = [
                a["text"]
                for a in qa.get("answers", [])
                if a.get("text", "").strip()
            ]
            return paragraph["context"], golds
    return None, None


# ===== 평가셋 / 개발셋 분리 =====
# 평가셋(test): 최종 성능을 재는 계약서. 프롬프트를 고칠 때 절대 보지 않는다.
# 개발셋(dev) : 프롬프트·방법을 고치면서 효과를 확인하는 계약서.
# 두 집합이 겹치면 "시험 문제를 보고 답을 고친" 셈이 되어 성능이 부풀려진다.
MAX_CHARS = 15000          # 15,000자 이하 계약서만 사용 (CUAD 510건 중 114건)
TEST_PER_GROUP = 15        # 평가셋: 정답 있음 15 + 정답 없음 15
DEV_EXTRA_POSITIVE = 9     # 개발셋: DEV_CONTRACTS 6건(모두 정답 있음) + 정답 있음 9건
DEV_EXTRA_NEGATIVE = 10    #         + 정답 없음 10건  → 총 25건


def split_expiration_sets(dataset):
    """CUAD 순서대로 계약서를 훑어 평가셋과 개발셋을 겹치지 않게 나눈다.
    같은 데이터면 항상 같은 결과가 나오므로(무작위 없음) 재현할 수 있다.

    반환: {"test": [...], "dev": [...], "eligible": 조건 충족 건수}
    각 원소: {"contract", "context", "answers"}
    """
    test_pos, test_neg, dev, extra_pos, extra_neg = [], [], [], [], []
    eligible = 0

    for contract in dataset["data"]:
        title = contract["title"]
        context, golds = get_expiration_qa(contract)

        if context is None or len(context) > MAX_CHARS:
            continue

        eligible += 1
        sample = {"contract": title, "context": context, "answers": golds}

        # 1순위: 이미 개발에 사용한 계약서는 개발셋으로
        if title.startswith(DEV_CONTRACTS):
            dev.append(sample)
        # 2순위: 평가셋을 먼저 채운다 (기존 batch_evaluate 선정 방식과 동일)
        elif golds and len(test_pos) < TEST_PER_GROUP:
            test_pos.append(sample)
        elif not golds and len(test_neg) < TEST_PER_GROUP:
            test_neg.append(sample)
        # 3순위: 남은 계약서로 개발셋 보충
        elif golds and len(extra_pos) < DEV_EXTRA_POSITIVE:
            extra_pos.append(sample)
        elif not golds and len(extra_neg) < DEV_EXTRA_NEGATIVE:
            extra_neg.append(sample)

    # 평가셋은 정답 있음/없음을 번갈아 배치 (일부만 실행해도 양쪽이 섞이도록)
    test = []
    for i in range(TEST_PER_GROUP):
        if i < len(test_pos):
            test.append(test_pos[i])
        if i < len(test_neg):
            test.append(test_neg[i])

    return {"test": test, "dev": dev + extra_pos + extra_neg, "eligible": eligible}


# ===== 자동갱신 평가용: 평가셋 / 개발셋 분리 =====
RENEWAL_MAX_CHARS = 50000   # 자동갱신 정답이 15,000자 이하에서는 18건뿐이라 범위를 넓힘 (337건 대상)

# 층(stratum)별 건수 — 층마다 따로 뽑아야 "통지일수가 있는 계약"이 충분히 들어간다
RENEWAL_STRATA = {
    #  층 이름          (평가셋, 개발셋)
    "notice_days":      (20, 10),   # 자동갱신 + 통지일수가 "N days"로 명확
    "renewal_other":    (10, 5),    # 자동갱신은 있으나 통지일수가 없거나 일 단위가 아님
    "no_renewal":       (20, 10),   # 자동갱신 조항 없음
}

# 두 번째 평가셋 (2026-11-22 추가) — 규칙 v4·v5는 첫 평가셋 검토에서 출발했으므로,
# 그 효과를 '아직 AI에게 보여준 적 없는 계약서'로 다시 확인하기 위해 만든다.
# 평가셋·개발셋을 다 채운 뒤 남은 계약서에서만 뽑으므로 기존 두 세트는 바뀌지 않는다.
# notice_days 층은 남은 계약서가 16건뿐이라 renewal_other 를 14건으로 맞춰 자동갱신 30건을 유지한다.
RENEWAL_TEST2_STRATA = {
    "notice_days":   16,
    "renewal_other": 14,
    "no_renewal":    20,
}


def get_answers(contract, category):
    """CUAD 항목(예: "Renewal Term")의 정답 문장 목록. 없으면 빈 리스트."""
    for paragraph in contract["paragraphs"]:
        for qa in paragraph["qas"]:
            if f'"{category}"' in qa["question"]:
                return [a["text"] for a in qa.get("answers", []) if a.get("text", "").strip()]
    return []


def parse_gold_notice_days(notice_answers):
    """CUAD 'Notice Period To Terminate Renewal' 정답 문장에서 통지일수를 읽는다.
    "N days" 형태의 숫자가 정확히 한 종류일 때만 정수로 돌려주고,
    월 단위·영업일·숫자 여러 개처럼 애매하면 None (= 일수 정답으로 쓰지 않음)."""
    text = " ".join(notice_answers)
    if re.search(r"business\s+days?", text, re.I):
        return None   # 영업일은 달력일 계산 규칙과 다르므로 일수 정답으로 쓰지 않는다
    numbers = {int(n) for n in re.findall(r"\(?(\d+)\)?\s*(?:calendar\s+)?days?\b", text, re.I)}
    return numbers.pop() if len(numbers) == 1 else None


def renewal_gold(contract):
    """계약서 1건의 자동갱신 정답 정보."""
    renewal = get_answers(contract, "Renewal Term")
    notice = get_answers(contract, "Notice Period To Terminate Renewal")
    has_renewal = bool(renewal or notice)
    days = parse_gold_notice_days(notice) if notice else None

    if has_renewal and days is not None:
        stratum = "notice_days"
    elif has_renewal:
        stratum = "renewal_other"
    else:
        stratum = "no_renewal"

    return {
        "has_renewal": has_renewal,
        "notice_days": days,
        "renewal_spans": renewal,
        "notice_spans": notice,
        "stratum": stratum,
    }


def split_renewal_sets(dataset):
    """자동갱신 평가용 평가셋·개발셋. CUAD 순서대로 층별로 평가셋을 먼저 채우고 남는 것을 개발셋으로.
    무작위가 없어 언제 실행해도 같은 결과가 나온다.
    반환: {"test": [...], "dev": [...], "test2": [...], "eligible": n}
    test2 는 앞의 두 세트를 다 채운 뒤 남은 계약서로 채운다 (두 번째 평가셋).
    각 원소: {"contract", "context", "gold"}"""
    test = {k: [] for k in RENEWAL_STRATA}
    dev = {k: [] for k in RENEWAL_STRATA}
    test2 = {k: [] for k in RENEWAL_STRATA}
    eligible = 0

    for contract in dataset["data"]:
        context = contract["paragraphs"][0]["context"]
        if len(context) > RENEWAL_MAX_CHARS:
            continue
        eligible += 1

        gold = renewal_gold(contract)
        k = gold["stratum"]
        n_test, n_dev = RENEWAL_STRATA[k]
        sample = {"contract": contract["title"], "context": context, "gold": gold}

        if len(test[k]) < n_test:
            test[k].append(sample)
        elif len(dev[k]) < n_dev:
            dev[k].append(sample)
        elif len(test2[k]) < RENEWAL_TEST2_STRATA[k]:
            test2[k].append(sample)

    flat = lambda groups: [s for k in RENEWAL_STRATA for s in groups[k]]
    return {"test": flat(test), "dev": flat(dev), "test2": flat(test2), "eligible": eligible}


def find_contract(dataset, prefix):
    for contract in dataset["data"]:
        if contract["title"].startswith(prefix):
            return contract
    return None


# ===== 4. LLM 응답 처리 =====
def parse_json_object(text):
    """LLM 응답을 dict 로 변환한다. JSON 이 아니거나 dict 가 아니면 ValueError.
    json_object 형식을 요청해도 응답이 잘리는 등 예외가 생길 수 있어 확인한다."""
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise ValueError(f"LLM 응답이 JSON 형식이 아닙니다: {e}") from e

    if not isinstance(data, dict):
        raise ValueError("LLM 응답이 JSON 객체(dict)가 아닙니다.")

    return data
