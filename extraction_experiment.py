"""
extraction_experiment.py  (기존 span_extraction.py + anchor_extraction.py 병합)

목적: LLM이 원문을 바꾸거나 지어내지 못하도록, "LLM은 위치만 고르고
      원문은 Python이 직접 잘라오는" 두 가지 방식을 같은 조건에서 비교한다.

왜 합쳤나?
- 두 파일은 대상 계약서, 데이터 로딩, 채점, 결과 저장이 모두 같고
  "LLM에게 위치를 어떻게 묻는가"만 달랐다.
- 같은 결과 파일에 method 열로 나란히 저장해야 두 방식을 비교할 수 있다.

두 방식
  span   : [PY] 원문을 문장으로 나누고 번호를 붙임
           [LLM] 정답 문장 번호만 선택 (최대 4개, 연속)
           [PY] 번호 검증 후 해당 문장을 원문에서 가져옴
  anchor : [LLM] 조항의 시작 문구·끝 문구만 반환
           [PY] 시작 문구가 유일한지, 끝 문구가 시작 뒤에 있는지 확인 후 잘라옴
           [LLM] 2차 호출로 범위를 한 번 더 좁힘 (anchor_refined 로 따로 기록)

참고 (이전 span 실행 결과, 폴더에 있던 span_results.csv):
  3건 평균 Token F1 약 0.14. 원인 중 하나는 문장 분리 규칙이 줄바꿈·제목을
  나누지 못해 "문장 1개"가 여러 조항을 포함한 것. 문장 분리 개선이 필요하다.

실행 (API 비용 발생):
  python extraction_experiment.py                → 두 방식 모두
  python extraction_experiment.py --method span  → span 만
"""

from pathlib import Path
from dotenv import load_dotenv
from openai import OpenAI
import argparse
import csv
import re

from common import (
    MODEL, load_cuad, find_contract, get_expiration_qa,
    parse_json_object, exact_match, best_f1, normalize_answer,
)

folder = Path(__file__).parent
load_dotenv(folder / ".env")

OUTPUT = folder / "extraction_results.csv"

# 개발용 계약서 (common.DEV_CONTRACTS 의 일부)
TARGETS = [
    "SIBANNAC,INC_",
    "NYLIACVARIABLEANNUITY",
    "CHIPMOSTECHNOLOGIES",
]

MAX_SENTENCES = 4

client = None  # main() 에서 생성


def ask_llm(instructions, text, max_output_tokens=None):
    kwargs = {}
    if max_output_tokens:
        kwargs["max_output_tokens"] = max_output_tokens

    response = client.responses.create(
        model=MODEL,
        instructions=instructions,
        input="다음 계약서를 분석하고 JSON으로 답하세요.\n\n" + text,
        text={"format": {"type": "json_object"}},
        **kwargs
    )
    return parse_json_object(response.output_text)


# =====================================================================
# 방식 1. span — 문장 번호 선택
# =====================================================================
SPAN_INSTRUCTIONS = """
당신은 계약서 조항 추출 AI입니다.

Expiration Date는 계약의 최초 기간이나
만료 조건을 설명하는 조항입니다.

각 문장 앞에는 번호가 있습니다.

규칙:
1. 정답에 해당하는 최소 문장을 선택하세요.
2. 다른 해지·갱신 조항은 제외하세요.
3. 원문을 다시 작성하지 마세요.
4. 필요한 문장 번호만 반환하세요.
5. 최대 4개의 연속된 문장을 선택하세요.
6. 해당 조항이 없으면 빈 배열을 반환하세요.

반드시 다음 JSON 형태로 답하세요.
{"sentence_ids": [0]}
"""


def make_sentences(context):
    """마침표·물음표·느낌표 뒤의 공백을 기준으로 문장 경계를 추정한다."""
    pattern = r'(?<=[.!?])\s+(?=[A-Z"(])'
    boundaries = [0] + [m.end() for m in re.finditer(pattern, context)] + [len(context)]

    sentences = []
    for start, end in zip(boundaries, boundaries[1:]):
        sentence = context[start:end].strip()
        if sentence:
            sentences.append(sentence)
    return sentences


def validate_ids(ids, sentence_count):
    """선택 번호가 규칙에 맞는지 확인. 실패 이유 문자열, 통과하면 None."""
    if not isinstance(ids, list):
        return "리스트가 아님"
    if not ids:
        return None  # 빈 배열 = "해당 조항 없음"
    if len(ids) > MAX_SENTENCES:
        return f"{MAX_SENTENCES}개 초과"
    if not all(type(i) is int and 0 <= i < sentence_count for i in ids):
        return "범위를 벗어난 번호"
    if ids != list(range(ids[0], ids[0] + len(ids))):
        return "연속되지 않은 번호"
    return None


def run_span(context):
    """반환: [(method, 추출문, 상태, 상세)]"""
    sentences = make_sentences(context)
    numbered = "\n".join(f"[{i}] {s}" for i, s in enumerate(sentences))

    data = ask_llm(SPAN_INSTRUCTIONS, numbered, max_output_tokens=250)
    ids = data.get("sentence_ids", [])
    error = validate_ids(ids, len(sentences))

    if error:
        return [("span", "", f"실패 - {error}", str(ids))]

    # LLM은 번호만 골랐고, 원문은 Python이 가져온다
    answer = " ".join(sentences[i] for i in ids)
    return [("span", answer, "성공", str(ids))]


# =====================================================================
# 방식 2. anchor — 시작·끝 문구
# =====================================================================
ANCHOR_INSTRUCTIONS = """
계약서의 Expiration Date 조항을 찾으세요.

문장 전체를 반환하지 말고
정확한 시작 문구와 끝 문구만 반환하세요.

규칙:
1. 원문에 있는 문자열을 그대로 복사하세요.
2. 시작과 끝 문구는 각각 15~60자 정도로 선택하세요.
3. 계약기간 또는 종료 조건의 핵심 구간만 선택하세요.
4. 갱신 및 기타 해지 조항을 불필요하게 포함하지 마세요.
5. 해당 조항이 없다면 빈 문자열을 반환하세요.
6. 반드시 JSON 형식으로 반환하세요.

형식:
{"start": "시작 문구", "end": "끝 문구"}
"""

REFINE_INSTRUCTIONS = """
당신은 계약서 조항 추출 AI입니다.

계약의 최초 기간 또는 종료 조건을
설명하는 최소한의 원문만 선택하세요.

규칙:
1. 불필요한 제목과 조항 번호는 제외하세요.
2. 주변의 갱신·해지 조항은 필요하지 않으면 제외하세요.
3. 단, 최초 계약기간 판단에 필요한 조건은 유지하세요.
4. 원문을 수정하지 마세요.
5. 시작 문구와 끝 문구를 정확히 복사하세요.
6. 반드시 JSON 형식으로 답하세요.

{"start": "시작 문구", "end": "끝 문구"}
"""


def extract_between(text, start, end):
    """시작 문구(유일해야 함)부터, 그 뒤에 처음 나오는 끝 문구까지 잘라온다."""
    if not start or not end:
        return None, "앵커 누락"

    if text.count(start) != 1:
        return None, "시작 문구 검색 실패 또는 중복"

    start_pos = text.find(start)
    end_pos = text.find(end, start_pos)

    if end_pos == -1:
        return None, "끝 문구가 시작 문구 뒤에 없음"

    return text[start_pos:end_pos + len(end)], "성공"


def run_anchor(context):
    rows = []

    # 1차: 원문 전체에서 범위 선택
    first = ask_llm(ANCHOR_INSTRUCTIONS, context)
    extracted, status = extract_between(
        context, str(first.get("start") or ""), str(first.get("end") or "")
    )
    rows.append(("anchor", extracted or "", status, ""))

    # 2차: 1차 구간 안에서 범위를 더 좁힘 (1차 성공 시에만)
    if extracted:
        second = ask_llm(REFINE_INSTRUCTIONS, extracted)
        refined, r_status = extract_between(
            extracted, str(second.get("start") or ""), str(second.get("end") or "")
        )
        rows.append(("anchor_refined", refined or "", r_status, ""))
    else:
        rows.append(("anchor_refined", "", "미실행 (1차 실패)", ""))

    return rows


# =====================================================================
# 실행
# =====================================================================
RUNNERS = {"span": run_span, "anchor": run_anchor}


def main():
    global client

    parser = argparse.ArgumentParser()
    parser.add_argument("--method", choices=["span", "anchor", "all"], default="all")
    args = parser.parse_args()

    methods = list(RUNNERS) if args.method == "all" else [args.method]

    client = OpenAI()
    dataset = load_cuad()
    results = []

    for prefix in TARGETS:
        contract = find_contract(dataset, prefix)
        if contract is None:
            print("계약서를 찾지 못함:", prefix)
            continue

        context, golds = get_expiration_qa(contract)
        print("\n계약서:", contract["title"])

        for method in methods:
            # 한 방식이 실패해도 나머지 방식·계약서는 계속 진행
            try:
                outputs = RUNNERS[method](context)
            except Exception as e:
                outputs = [(method, "", f"오류 - {type(e).__name__}: {e}", "")]

            for name, answer, status, detail in outputs:
                if golds:
                    exact = exact_match(answer, golds)
                    f1 = round(best_f1(answer, golds), 4)
                else:
                    exact = not normalize_answer(answer)
                    f1 = ""

                print(f"  [{name}] {status} / F1 {f1} / {answer[:80]!r}")

                results.append({
                    "contract": contract["title"],
                    "method": name,
                    "status": status,
                    "detail": detail,
                    "ground_truth": " | ".join(golds),
                    "prediction": answer,
                    "exact_match": exact,
                    "token_f1": f1,
                })

    if not results:
        raise ValueError("결과가 없습니다.")

    with open(OUTPUT, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=results[0].keys())
        writer.writeheader()
        writer.writerows(results)

    # 방식별 요약
    print("\n===== 방식별 비교 (개발용 3건 — 일반 성능으로 해석하지 말 것) =====")
    for name in dict.fromkeys(r["method"] for r in results):
        rows = [r for r in results if r["method"] == name]
        scored = [r for r in rows if r["token_f1"] != ""]
        ok = sum(r["status"] == "성공" for r in rows)
        em = sum(r["exact_match"] is True for r in rows)
        avg = sum(r["token_f1"] for r in scored) / len(scored) if scored else 0
        print(f"{name:15s} 성공 {ok}/{len(rows)}  Exact {em}/{len(rows)}  평균 F1 {avg:.3f}")

    print("결과 저장:", OUTPUT)


if __name__ == "__main__":
    main()
