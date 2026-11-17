"""
prepare_cuad.py  (기존 download_caud.py + inspect_caud.py 병합)

목적: CUAD 데이터를 내려받고, 제대로 받아졌는지 바로 확인한다.

왜 합쳤나?
- 두 파일은 항상 "다운로드 → 확인" 순서로 한 번씩만 실행하는 준비 작업이다.
- 파일명의 오타(caud → cuad)도 함께 바로잡았다.

실행:
  python prepare_cuad.py
"""

from pathlib import Path
from urllib.request import urlretrieve
import json

DATA_DIR = Path(__file__).parent / "data"
OUTPUT = DATA_DIR / "CUAD_v1.json"
TEMP = DATA_DIR / "CUAD_v1.json.part"

URL = (
    "https://huggingface.co/datasets/"
    "theatticusproject/cuad/resolve/main/"
    "CUAD_v1/CUAD_v1.json"
)

MAX_CHARS = 15000      # batch_evaluate.py 의 평가 대상 기준과 동일
EXAMPLES_TO_SHOW = 3


def download():
    DATA_DIR.mkdir(exist_ok=True)

    if OUTPUT.exists():
        print("이미 다운로드된 데이터가 있습니다:", OUTPUT)
        return

    # 임시 파일로 받은 뒤 완료되면 이름을 바꾼다.
    # 중간에 끊기면 깨진 파일이 "완료된 파일"로 남는 것을 막기 위함.
    print("CUAD 데이터 다운로드 중... (약 40MB)")
    urlretrieve(URL, TEMP)
    TEMP.replace(OUTPUT)
    print("다운로드 완료:", OUTPUT)


def inspect():
    with open(OUTPUT, "r", encoding="utf-8") as f:
        dataset = json.load(f)

    contracts = dataset["data"]
    with_answer = 0
    short = 0
    examples = []

    for contract in contracts:
        paragraph = contract["paragraphs"][0]
        context = paragraph["context"]

        if len(context) <= MAX_CHARS:
            short += 1

        for qa in paragraph["qas"]:
            if "expiration date" not in qa["question"].lower():
                continue

            answers = [a["text"] for a in qa.get("answers", []) if a["text"].strip()]
            if answers:
                with_answer += 1
                if len(examples) < EXAMPLES_TO_SHOW:
                    examples.append((contract["title"], answers[0], len(answers)))
            break

    # 평가 결과를 해석할 때 필요한 데이터 범위 정보
    print("\n===== CUAD 요약 =====")
    print("계약서 수:", len(contracts))
    print("Expiration Date 정답 있음:", with_answer)
    print("Expiration Date 정답 없음:", len(contracts) - with_answer)
    print(f"{MAX_CHARS:,}자 이하 계약서:", short, f"({short / len(contracts):.0%})")

    print("\n===== 정답 예시 =====")
    for title, answer, count in examples:
        print("\n계약서:", title)
        print("정답:", answer[:200])
        print("정답 수:", count)


if __name__ == "__main__":
    download()
    inspect()
