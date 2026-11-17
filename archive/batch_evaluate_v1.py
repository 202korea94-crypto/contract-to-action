
from pathlib import Path
from collections import Counter
from dotenv import load_dotenv
from openai import OpenAI
import json
import csv
import re

# 1. 경로 및 API 키 설정
folder = Path(__file__).parent
load_dotenv(folder / ".env")

client = OpenAI()

data_path = folder / "data" / "CUAD_v1.json"

with open(data_path, "r", encoding="utf-8") as f:
    dataset = json.load(f)


# 2. Expiration Date 정답이 있는 계약서 3개 선정
samples = []

for contract in dataset["data"]:
    for paragraph in contract["paragraphs"]:
        context = paragraph["context"]

        if len(context) > 15000:
            continue

        for qa in paragraph["qas"]:
            if "Expiration Date" not in qa["question"]:
                continue

            answers = [
                a["text"]
                for a in qa.get("answers", [])
                if a.get("text", "").strip()
            ]

            if not answers:
                continue

            samples.append({
                "title": contract["title"],
                "context": context,
                "answers": answers
            })
            break

        if len(samples) >= 3:
            break

    if len(samples) >= 3:
        break

if not samples:
    raise ValueError("조건에 맞는 계약서가 없습니다.")


# 3. 정답 비교 함수
def normalize(value):
    value = str(value).lower()
    value = re.sub(r"\s+", " ", value).strip()

    # 문장 앞의 조항 번호 제거 (예: 23. / 6.2.)
    value = re.sub(
        r"^\s*\d+(?:\.\d+)*\.\s+",
        "",
        value
    )

    return value.strip(" \t\n.,;:")


def token_f1(prediction, ground_truth):
    pred_tokens = normalize(prediction).split()
    gold_tokens = normalize(ground_truth).split()

    if not pred_tokens or not gold_tokens:
        return 0.0

    common = Counter(pred_tokens) & Counter(gold_tokens)
    overlap = sum(common.values())

    if overlap == 0:
        return 0.0

    precision = overlap / len(pred_tokens)
    recall = overlap / len(gold_tokens)

    return 2 * precision * recall / (precision + recall)


# 4. 계약서별 LLM 호출
results = []

for i, sample in enumerate(samples, start=1):

    print(f"\n===== 계약서 {i}/{len(samples)} =====")
    print("계약서:", sample["title"])

    response = client.responses.create(
        model="gpt-4.1-mini",
        
instructions="""
당신은 영문 계약서에서 특정 조항의 원문을
정확하게 추출하는 AI입니다.

작업: CUAD의 Expiration Date 조항 추출

목표:
계약 문서 자체의 최초 기간이 만료되거나
종료되는 시점 또는 조건을 나타내는 문장을 찾으세요.

추출 규칙:
1. 반드시 계약서에 실제로 존재하는 문장만 반환하세요.
2. 종료되는 대상이 무엇인지 먼저 구분하세요.
   - Agreement
   - Amendment
   - 개별 거래 또는 부속 계약
3. 문서 전체의 종료 조건과 다른 계약의 종료 조건을
   혼동하지 마세요.
4. 정답에 필요한 최소한의 완전한 문장만 추출하세요.
5. 관련 없는 제목, 주변 문장, 추가 조항은 제외하세요.
6. 날짜가 없어도 계약 종료 조건이 있으면 추출하세요.
7. 원문을 요약하거나 번역하거나 수정하지 마세요.
8. 관련 조항을 찾지 못하면 빈 문자열을 반환하세요.

반드시 아래 JSON 형식으로 답변하세요.

{
  "answer": "추출한 원문 문장",
  "evidence": "추출한 원문 문장"
}
""",

        input=(
            "다음 계약서에서 Expiration Date 관련 조항을 "
            "찾고 JSON으로 반환하세요.\n\n"
            + sample["context"]
        ),
        text={"format": {"type": "json_object"}}
    )

    prediction = json.loads(response.output_text)

    answer = prediction.get("answer") or ""
    evidence = prediction.get("evidence") or ""

    # 5. CUAD 정답과 비교
    correct_answers = sample["answers"]

    exact_match = any(
        normalize(answer) == normalize(gold)
        for gold in correct_answers
    )

    f1_score = max(
        token_f1(answer, gold)
        for gold in correct_answers
    )

    # 6. 근거 원문 존재 여부 검증
    evidence_verified = (
        bool(answer.strip())
        and bool(evidence.strip())
        and normalize(answer) in normalize(sample["context"])
        and normalize(evidence) in normalize(sample["context"])
    )

    # 7. 계약서별 결과 출력
    print("CUAD 정답:", correct_answers)
    print("AI 추출값:", answer)
    print("정확 일치:", exact_match)
    print("Token F1:", round(f1_score, 4))
    print("근거 검증:", evidence_verified)

    # 8. 결과 저장
    results.append({
        "contract": sample["title"],
        "ground_truth": " | ".join(correct_answers),
        "prediction": answer,
        "exact_match": exact_match,
        "evidence_verified": evidence_verified,
        "token_f1": round(f1_score, 4)
    })


# 9. 전체 평가 요약
total = len(results)
correct = sum(r["exact_match"] for r in results)

average_f1 = (
    sum(r["token_f1"] for r in results) / total
)

print("\n===== 최종 평가 =====")
print("평가 계약서 수:", total)
print("정확히 일치한 계약서 수:", correct)
print("Exact Match:", round(correct / total, 3))
print("평균 Token F1:", round(average_f1, 3))


# 10. CSV 파일 저장
output_path = folder / "batch_results.csv"

with open(
    output_path,
    "w",
    newline="",
    encoding="utf-8-sig"
) as f:

    writer = csv.DictWriter(
        f,
        fieldnames=results[0].keys()
    )

    writer.writeheader()
    writer.writerows(results)

print("\nCSV 저장 완료:", output_path)
