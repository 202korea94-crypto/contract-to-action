"""
retrieval_experiment.py  (기존 candidate_retrieval.py + bm25_retrieval.py 병합)

목적: 긴 계약서 전체를 LLM에 넣지 않고, Expiration Date 조항이 있을 만한
      구간(후보)만 골라 넣을 수 있는지 실험한다. [LLM 사용 없음, 비용 없음]

왜 합쳤나?
- 두 파일은 키워드·창 크기·대상 계약서·정답 확인 방식이 모두 같고,
  "후보를 어떻게 만들고 어떤 순서로 고르나"만 달랐다.
- 한 파일에서 세 방식을 같은 조건으로 나란히 비교해야 결과를 해석할 수 있다.

비교하는 세 방식 (모두 상위 TOP_K 개만 LLM에 넣는다고 가정)
  A. 개별 창 + 문서 순서 : 키워드마다 앞뒤 600자. 서로 많이 겹침  (구 candidate_retrieval)
  B. 병합 창 + 문서 순서 : 겹치는 창을 하나로 합침               (구 bm25 의 "기존 Top-5")
  C. 병합 창 + BM25 순서 : B의 후보를 BM25 점수로 정렬           (구 bm25 의 "BM25 Top-5")

함께 보는 지표
  - recall   : 상위 후보 안에 CUAD 정답이 통째로 들어 있는가
  - coverage : 상위 후보가 원문의 몇 %를 덮는가 (낮을수록 입력 절감)
  - comparable(C) : 병합 후보가 TOP_K 개 이하면 B와 C는 같은 후보 집합이므로
                    순위 비교 자체가 불가능하다 (이전 실험의 3/3 vs 3/3 이 이 경우).

실행:
  python retrieval_experiment.py
"""

from pathlib import Path
from rank_bm25 import BM25Okapi
import re
import csv

from common import load_cuad, find_contract, get_expiration_qa, normalize_text

folder = Path(__file__).parent
OUTPUT = folder / "retrieval_results.csv"

# 개발용 계약서 (common.DEV_CONTRACTS 의 일부)
TARGETS = [
    "SIBANNAC,INC_",
    "NYLIACVARIABLEANNUITY",
    "CHIPMOSTECHNOLOGIES",
]

KEYWORDS = [
    r"\bterm\b",
    r"\bexpir\w*",
    r"\bterminat\w*",
    r"\brenew\w*",
    r"\bduration\b",
    r"\beffective date\b",
    r"\banniversary\b",
]
PATTERN = re.compile("|".join(KEYWORDS), flags=re.IGNORECASE)

WINDOW_SIZE = 600      # 키워드 앞뒤로 가져올 글자 수
TOP_K = 5              # LLM에 넣는다고 가정할 후보 수

BM25_QUERY = (
    "initial term agreement expiration "
    "terminate automatically renewal duration"
)


# ===== 1. 후보 만들기 =====
def window_candidates(context):
    """A: 키워드마다 앞뒤 WINDOW_SIZE 글자. 같은 구간만 중복 제거."""
    seen = set()
    candidates = []

    for m in PATTERN.finditer(context):
        start = max(0, m.start() - WINDOW_SIZE)
        end = min(len(context), m.end() + WINDOW_SIZE)

        if (start, end) in seen:
            continue
        seen.add((start, end))
        candidates.append({"start": start, "end": end})

    return candidates


def merge_candidates(candidates):
    """B: 겹치는 구간을 하나로 합친다."""
    merged = []

    for c in sorted(candidates, key=lambda x: x["start"]):
        if not merged or c["start"] > merged[-1]["end"]:
            merged.append(dict(c))
        else:
            merged[-1]["end"] = max(merged[-1]["end"], c["end"])

    return merged


def bm25_rank(candidates, context):
    """C: 후보를 BM25 점수 높은 순으로 정렬한다."""
    if not candidates:
        return []

    def tokenize(text):
        return re.findall(r"[a-z0-9]+", text.lower())

    corpus = [tokenize(context[c["start"]:c["end"]]) for c in candidates]
    scores = BM25Okapi(corpus).get_scores(tokenize(BM25_QUERY))

    ranked = [{**c, "score": float(s)} for c, s in zip(candidates, scores)]
    return sorted(ranked, key=lambda x: x["score"], reverse=True)


# ===== 2. 평가 =====
def contains_gold(candidates, context, golds):
    """상위 후보 중 하나라도 정답 문장을 통째로 포함하면 True."""
    texts = [normalize_text(context[c["start"]:c["end"]]).lower() for c in candidates]
    return any(
        normalize_text(g).lower() in t
        for g in golds
        for t in texts
    )


def coverage(candidates, context):
    """후보들이 실제로 덮는 원문 비율 (겹치는 부분은 한 번만 셈)."""
    covered = set()
    for c in candidates:
        covered.update(range(c["start"], c["end"]))
    return len(covered) / len(context)


def main():
    dataset = load_cuad()
    rows = []

    for prefix in TARGETS:
        contract = find_contract(dataset, prefix)
        if contract is None:
            print("계약서를 찾지 못함:", prefix)
            continue

        context, golds = get_expiration_qa(contract)
        if not golds:
            print("정답이 없어 제외:", contract["title"])
            continue

        windows = window_candidates(context)
        merged = merge_candidates(windows)
        ranked = bm25_rank(merged, context)

        methods = {
            "A_window": windows[:TOP_K],
            "B_merged": merged[:TOP_K],
            "C_bm25": ranked[:TOP_K],
        }

        row = {
            "contract": contract["title"],
            "context_chars": len(context),
            "window_count": len(windows),
            "merged_count": len(merged),
            "bm25_comparable": len(merged) > TOP_K,
            "all_candidates_found": contains_gold(windows, context, golds),
        }

        print("\n계약서:", contract["title"])
        print(f"후보 수: 개별 창 {len(windows)}개 / 병합 후 {len(merged)}개")

        for name, top in methods.items():
            found = contains_gold(top, context, golds)
            cov = coverage(top, context)
            row[f"{name}_found"] = found
            row[f"{name}_coverage"] = round(cov, 3)
            print(f"  {name:9s} 정답 포함: {str(found):5s}  원문 커버리지: {cov:.0%}")

        if not row["bm25_comparable"]:
            print(f"  ⚠ 병합 후보가 {TOP_K}개 이하 → B와 C는 같은 후보 (BM25 비교 불가)")

        rows.append(row)

    if not rows:
        raise ValueError("평가할 계약서가 없습니다.")

    # ===== 3. 요약 =====
    n = len(rows)
    print("\n===== 검색 방식 비교 (Top-%d) =====" % TOP_K)
    print("평가 계약서:", n, "(개발용 계약서 — 일반 성능으로 해석하지 말 것)")

    for name in ("A_window", "B_merged", "C_bm25"):
        recall = sum(r[f"{name}_found"] for r in rows) / n
        avg_cov = sum(r[f"{name}_coverage"] for r in rows) / n
        print(f"{name:9s} Recall {recall:.3f}   평균 커버리지 {avg_cov:.0%}")

    comparable = sum(r["bm25_comparable"] for r in rows)
    print(f"BM25 순위 비교 가능: {comparable}/{n}")

    if comparable == 0:
        print("→ BM25 효과는 판단할 수 없습니다. WINDOW_SIZE 를 줄이거나 "
              "고정 길이로 자르는 방식이 필요합니다.")

    with open(OUTPUT, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)

    print("결과 저장:", OUTPUT)


if __name__ == "__main__":
    main()
