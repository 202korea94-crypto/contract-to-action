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
