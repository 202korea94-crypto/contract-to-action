
from pathlib import Path
from dotenv import load_dotenv
from openai import OpenAI
import csv

from common import (
    MODEL, DEV_CONTRACTS,
    load_cuad, get_expiration_qa, parse_json_object,
    verify_evidence, exact_match, best_f1, normalize_answer,
)

# ===== 1. 기본 설정 =====
folder = Path(__file__).parent
load_dotenv(folder / ".env")

client = OpenAI()

# 처음에는 3으로 테스트하고, 성공하면 30으로 변경
MAX_NEW_CALLS = 30

# 정답 있음 15개 + 정답 없음 15개 목표
TARGET_PER_GROUP = 15

# 주의: 15,000자 이하 계약서는 CUAD 510건 중 114건(약 22%)뿐이다.
# 따라서 이 평가 결과는 "짧은 계약서에서의 성능"으로 해석해야 한다.
MAX_CHARS = 15000

# [수정] 결과 파일 이름을 v3 로 바꿨다.
# 평가셋(개발용 계약서 제외)과 채점 기준(common.py)이 달라졌기 때문에
# 기존 batch_results_v2.csv 의 결과를 이어 쓰면 서로 다른 기준이 섞인다.
output_path = folder / "batch_results_v3.csv"

# ===== 2. 데이터 읽기 =====
dataset = load_cuad()

positive = []
negative = []
eligible = 0

for contract in dataset["data"]:
    title = contract["title"]

    # [수정] 개발용 계약서 6건을 모두 제외한다.
    # 기존에는 v1 의 3건만 제외해서, span/anchor/BM25 실험에 쓴
    # SIBANNAC·NYLIAC·CHIPMOS 3건이 평가셋에 그대로 들어갔다.
    if title.startswith(DEV_CONTRACTS):
        continue

    context, golds = get_expiration_qa(contract)

    if context is None or len(context) > MAX_CHARS:
        continue

    eligible += 1

    sample = {
        "contract": title,
        "context": context,
        "answers": golds
    }

    if golds and len(positive) < TARGET_PER_GROUP:
        positive.append(sample)
    elif not golds and len(negative) < TARGET_PER_GROUP:
        negative.append(sample)

    # 목표 수를 채워도 멈추지 않고 끝까지 돌며 조건 충족 건수(eligible)를 센다.
    # 평가 결과를 "전체 중 어느 범위에서 뽑았는지"와 함께 보고하기 위함.

# 번갈아 배치해 초기 테스트에도 양쪽 포함
samples = []

for i in range(TARGET_PER_GROUP):
    if i < len(positive):
        samples.append(positive[i])
    if i < len(negative):
        samples.append(negative[i])

print("제외한 개발용 계약서:", len(DEV_CONTRACTS))
print("선정된 정답 있음:", len(positive))
print("선정된 정답 없음:", len(negative))

if not samples:
    raise ValueError("평가할 계약서를 찾지 못했습니다.")


# ===== 3. 이전 결과 불러오기 =====
results = {}

if output_path.exists():
    with open(
        output_path,
        "r",
        encoding="utf-8-sig",
        newline=""
    ) as f:
        for row in csv.DictReader(f):
            results[row["contract"]] = row

print("기존 완료된 계약서:", len(results))


# ===== 4. LLM 분석 =====
# [수정] 기존 프롬프트는 answer 와 evidence 에 같은 문장을 두 번 받았다.
# 이 작업에서는 추출한 문장 자체가 근거이므로 answer 하나로 충분하고,
# 출력 토큰도 줄어든다.
INSTRUCTIONS = """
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

fieldnames = [
    "contract",
    "has_answer",
    "ground_truth",
    "prediction",
    "exact_match",
    "token_f1",
    "negative_correct",
    "evidence_verified",
    "input_tokens",
    "output_tokens"
]


def save_results():
    with open(
        output_path,
        "w",
        newline="",
        encoding="utf-8-sig"
    ) as f:
        writer = csv.DictWriter(
            f,
            fieldnames=fieldnames
        )
        writer.writeheader()
        writer.writerows(results.values())


new_calls = 0
failed = []

for sample in samples:
    title = sample["contract"]

    # 이미 분석한 계약서면 건너뛰기
    if title in results:
        continue

    if new_calls >= MAX_NEW_CALLS:
        break

    new_calls += 1
    print("\n분석 중:", title)

    try:
        response = client.responses.create(
            model=MODEL,
            instructions=INSTRUCTIONS,
            input=(
                "다음 계약서에서 Expiration Date "
                "관련 조항을 찾아 JSON으로 반환하세요.\n\n"
                + sample["context"]
            ),
            text={
                "format": {
                    "type": "json_object"
                }
            }
        )

        prediction = parse_json_object(response.output_text)
        answer = str(prediction.get("answer") or "")
        golds = sample["answers"]
        has_prediction = bool(normalize_answer(answer))

        # 정답 있는 계약서
        if golds:
            exact = exact_match(answer, golds)
            f1 = round(best_f1(answer, golds), 4)
            negative_correct = ""

        # 정답 없는 계약서: 아무것도 추출하지 않아야 정답
        else:
            exact = ""
            f1 = ""
            negative_correct = not has_prediction

        # [수정] 근거 검증은 "무언가를 추출했을 때"만 의미가 있다.
        # 기존에는 정답 없는 계약서에서 빈 답(=정답)을 내도 False 로 기록되어
        # 근거 검증 통과율이 실제보다 낮게 보였다. 추출이 없으면 빈칸으로 둔다.
        evidence_verified = (
            verify_evidence(answer, sample["context"])
            if has_prediction else ""
        )

        usage = response.usage
        input_tokens = usage.input_tokens if usage else 0
        output_tokens = usage.output_tokens if usage else 0

        results[title] = {
            "contract": title,
            "has_answer": bool(golds),
            "ground_truth": " | ".join(golds),
            "prediction": answer,
            "exact_match": exact,
            "token_f1": f1,
            "negative_correct": negative_correct,
            "evidence_verified": evidence_verified,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens
        }

        # 계약서 1건 완료할 때마다 저장
        save_results()

        print("정답 존재:", bool(golds))
        print("AI 추출:", answer[:150])
        print("Token F1:", f1)
        print("입력 토큰:", input_tokens)
        print("출력 토큰:", output_tokens)

    except Exception as e:
        failed.append(title)
        print("오류 발생:", type(e).__name__, str(e))
        print("이 계약서는 다음 실행 때 재시도합니다.")


# ===== 5. 평가 결과 요약 =====
def is_true(value):
    return str(value).lower() == "true"


evaluated = [
    results[s["contract"]]
    for s in samples
    if s["contract"] in results
]

positive_rows = [r for r in evaluated if is_true(r["has_answer"])]
negative_rows = [r for r in evaluated if not is_true(r["has_answer"])]

print("\n===== 최종 평가 =====")
print("완료:", len(evaluated), "/", len(samples))
print(f"평가 대상 범위: {MAX_CHARS:,}자 이하 계약서 (조건 충족 {eligible}건 중 앞에서부터 선정)")

if failed:
    print("이번 실행 실패:", len(failed), "건 → 다시 실행하면 재시도")

if positive_rows:
    avg_f1 = sum(
        float(r["token_f1"]) for r in positive_rows
    ) / len(positive_rows)

    exact_count = sum(is_true(r["exact_match"]) for r in positive_rows)

    # 정답이 있는데 아무것도 추출하지 않은 경우 (누락)
    missed = sum(
        not normalize_answer(r["prediction"]) for r in positive_rows
    )

    print("\n[정답 있는 계약서]", len(positive_rows), "건")
    print("Exact Match:", round(exact_count / len(positive_rows), 3))
    print("평균 Token F1:", round(avg_f1, 3))
    print("누락(추출 없음):", missed, "건")

if negative_rows:
    negative_correct_count = sum(
        is_true(r["negative_correct"]) for r in negative_rows
    )

    print("\n[정답 없는 계약서]", len(negative_rows), "건")
    print("정답 없음 판정 정확도:", round(
        negative_correct_count / len(negative_rows), 3
    ))
    print("오탐(없는데 추출):", len(negative_rows) - negative_correct_count, "건")

# [수정] 근거 검증률은 무언가를 추출한 경우만 분모로 삼는다.
checked = [r for r in evaluated if str(r["evidence_verified"]) != ""]
if checked:
    verified_count = sum(is_true(r["evidence_verified"]) for r in checked)
    print(
        "\n근거 원문 일치율 (추출한 건 기준):",
        f"{verified_count}/{len(checked)}"
    )

total_input = sum(int(r["input_tokens"]) for r in evaluated)
total_output = sum(int(r["output_tokens"]) for r in evaluated)

print("\n총 입력 토큰:", total_input)
print("총 출력 토큰:", total_output)
print("CSV 파일:", output_path)
