"""
renewal_evaluate.py — 자동갱신 추출 + 검증 규칙의 성능 측정 (CUAD 정답 사용)

무엇을 재나?
  AI 정확도만 재지 않는다. 이 시스템에서 중요한 질문은 두 가지다.
    ① AI가 틀렸을 때 검증 규칙이 그것을 잡아내는가?   → "검증 통과 오류"
    ② 자동갱신이 있는데 시스템이 '해당 없음'으로 넘겨 업무가 누락되는가? → "업무 누락"

CUAD 정답과의 대응 (가정: 정확히 같은 개념은 아님)
  자동갱신 여부 ← "Renewal Term" 또는 "Notice Period To Terminate Renewal" 정답이 있으면 true
                  주의: CUAD Renewal Term 에는 일방 연장권(통지로 연장)도 포함된다.
                        이 경우 AI가 false 라고 해도 틀렸다고 단정할 수 없어 사람 검토가 필요하다.
  통지일수      ← "Notice Period To Terminate Renewal" 정답 문장의 "N days" 숫자
                  (월 단위·영업일·숫자 여러 개는 일수 정답에서 제외)

실행 (API 비용 발생, 계약서가 길어 건당 입력 토큰이 많음):
  python renewal_evaluate.py --set dev --prompt r2     ← 먼저 개발셋 25건
  python renewal_evaluate.py --set test                ← 프롬프트 확정 후 평가셋 50건 (1회만)
  python renewal_evaluate.py --set test2               ← 두 번째 평가셋 50건 (규칙 v4·v5 재확인용, 1회만)
  python renewal_evaluate.py --set dev --max-calls 3   ← 처음엔 3건만 시험
  python renewal_evaluate.py --set dev --prompt r2 --revalidate
      ← API 호출 없이, 저장된 AI 답변을 현재 검증 규칙으로 다시 판정 (규칙만 바꿨을 때)
  중간에 멈춰도 다시 실행하면 이어서 진행한다.
"""

from datetime import date
from pathlib import Path
import argparse
import csv
import json

from openai import AuthenticationError

from common import load_cuad, split_renewal_sets, best_f1
from prompts import RENEWAL_PROMPTS
from renewal_extract import extract_renewal
from renewal_rules import validate_renewal, parse_notice_days, as_list, RULES_VERSION

folder = Path(__file__).parent

# 검증 결과를 날짜와 무관하게 재현하기 위해 기준일을 고정한다 (기한 경과 경고만 바뀜, 판정에는 영향 없음)
EVAL_TODAY = date(2026, 11, 20)

FIELDNAMES = [
    "contract", "stratum", "gold_renewal", "gold_notice_days",
    "pred_renewal", "pred_notice_days", "pred_expiration_date",
    "pred_term_length", "pred_term_start_text", "pred_term_start_date",
    "rules_version", "status", "needs", "expiration_source", "errors",
    "renewal_correct", "notice_correct", "evidence_f1",
    "false_accept", "missed_task", "hint_flagged",
    "expiration_evidence", "renewal_evidence", "start_evidence",
    "input_tokens", "output_tokens",
]


def score(sample, extraction, result):
    """한 계약서의 채점. 빈 문자열("")은 '해당 없음(채점 대상 아님)'."""
    gold = sample["gold"]
    pred_renewal = extraction.get("auto_renewal")
    pred_days = extraction.get("notice_days")
    status = result["status"]

    # 자동갱신 판정: AI가 true/false 를 명확히 냈을 때만 맞고 틀림을 따진다
    renewal_correct = (pred_renewal == gold["has_renewal"]) if isinstance(pred_renewal, bool) else False

    # 통지일수: 정답이 "N days"로 명확한 계약만 채점
    # (검증 결과가 아니라 AI가 낸 값 자체를 채점한다. '해당 없음' 처리된 건도 AI 정확도는 따로 봐야 하므로)
    notice_correct = ""
    if gold["notice_days"] is not None:
        notice_correct = parse_notice_days(pred_days) == gold["notice_days"]

    # 근거 문장이 CUAD 정답 문장과 얼마나 겹치는가 (자동갱신이 있는 계약만)
    evidence_f1 = ""
    spans = gold["notice_spans"] + gold["renewal_spans"]
    renewal_ev = " ".join(as_list(extraction.get("renewal_evidence")))
    if gold["has_renewal"] and renewal_ev:
        evidence_f1 = round(best_f1(renewal_ev, spans), 3)

    # ① 검증 통과 오류: 승인 대기로 넘어갔는데(READY) 실제로는 틀린 경우
    false_accept = False
    if status == "READY":
        if not gold["has_renewal"]:
            false_accept = True                       # 자동갱신이 없는데 업무가 만들어질 뻔
        elif gold["notice_days"] is not None and result["notice_days"] != gold["notice_days"]:
            false_accept = True                       # 통지일수가 틀린 채 기한이 계산됨

    # ② 업무 누락: 자동갱신이 있는데 '해당 없음'으로 처리되어 사람도 안 보게 되는 경우
    missed_task = gold["has_renewal"] and status == "NOT_APPLICABLE"

    # ③ 누락 방지 장치(v4)가 작동한 건: AI는 '아님'인데 원문 표현 때문에 사람에게 올라감
    hint_flagged = bool(result.get("renewal_hints"))

    return {
        "pred_renewal": pred_renewal,
        "pred_notice_days": pred_days,
        "pred_expiration_date": extraction.get("expiration_date"),
        "pred_term_length": json.dumps(extraction.get("term_length"), ensure_ascii=False)
                            if extraction.get("term_length") else "",
        "pred_term_start_text": extraction.get("term_start_text") or "",
        "pred_term_start_date": extraction.get("term_start_date") or "",
        "rules_version": RULES_VERSION,
        "status": status,
        "needs": " ".join(result.get("needs") or []),   # v5: NEEDS_INPUT 일 때 필요한 입력
        "expiration_source": result.get("expiration_source") or "",
        "errors": " / ".join(result["errors"]),
        "renewal_correct": renewal_correct,
        "notice_correct": notice_correct,
        "evidence_f1": evidence_f1,
        "false_accept": false_accept,
        "missed_task": missed_task,
        "hint_flagged": hint_flagged,
        # AI가 낸 근거 문장을 그대로 저장 → 원문 불일치 원인을 나중에 직접 확인할 수 있게
        "expiration_evidence": json.dumps(as_list(extraction.get("expiration_evidence")), ensure_ascii=False),
        "renewal_evidence": json.dumps(as_list(extraction.get("renewal_evidence")), ensure_ascii=False),
        "start_evidence": json.dumps(as_list(extraction.get("start_evidence")), ensure_ascii=False),
    }


def is_true(v):
    return str(v).strip().lower() == "true"


def extraction_from_row(row):
    """저장된 CSV 한 줄 → AI 추출 결과 dict (재판정용). AI가 낸 값을 그대로 복원한다."""
    def bool_or_raw(v):
        return {"True": True, "False": False, "": None}.get(v, v)

    def int_or_none(v):
        try:
            return int(v)
        except (TypeError, ValueError):
            return None

    def json_or(v, default):
        try:
            return json.loads(v) if v else default
        except json.JSONDecodeError:
            return default

    return {
        "auto_renewal": bool_or_raw(row["pred_renewal"]),
        "expiration_date": row["pred_expiration_date"] or None,
        "term_length": json_or(row.get("pred_term_length"), None),
        "term_start_text": row.get("pred_term_start_text", ""),
        "term_start_date": row.get("pred_term_start_date") or None,
        "notice_days": int_or_none(row["pred_notice_days"]),
        "expiration_evidence": json_or(row.get("expiration_evidence"), []),
        "renewal_evidence": json_or(row.get("renewal_evidence"), []),
        "start_evidence": json_or(row.get("start_evidence"), []),
    }


def revalidate(samples, source_csv, output):
    """API 호출 없이 재판정. 검증 규칙을 고친 뒤 효과를 비용 없이 확인할 때 쓴다."""
    if not source_csv.exists():
        raise FileNotFoundError(f"{source_csv.name} 이 없습니다. 먼저 평가를 실행하세요.")

    with open(source_csv, encoding="utf-8-sig", newline="") as f:
        saved = {r["contract"]: r for r in csv.DictReader(f)}

    if "renewal_evidence" not in next(iter(saved.values()), {}):
        raise ValueError("이 CSV에는 AI 근거 문장이 저장되어 있지 않아 재판정할 수 없습니다 (r1 결과 등).")

    rows = []
    for sample in samples:
        old = saved.get(sample["contract"])
        if old is None:
            continue
        extraction = extraction_from_row(old)
        result = validate_renewal(extraction, sample["context"], today=EVAL_TODAY)
        rows.append({
            "contract": sample["contract"],
            "stratum": sample["gold"]["stratum"],
            "gold_renewal": sample["gold"]["has_renewal"],
            "gold_notice_days": sample["gold"]["notice_days"] if sample["gold"]["notice_days"] is not None else "",
            **score(sample, extraction, result),
            "input_tokens": old.get("input_tokens", 0),
            "output_tokens": old.get("output_tokens", 0),
        })

    with open(output, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDNAMES)
        w.writeheader()
        w.writerows(rows)

    changed = sum(saved[r["contract"]]["status"] != r["status"] for r in rows)
    print(f"재판정: {len(rows)}건, 판정이 바뀐 건 {changed}건 (규칙 {RULES_VERSION})")
    return rows


def summarize(rows, set_name, prompt):
    n = len(rows)
    print(f"\n===== 자동갱신 평가 ({set_name}, 프롬프트 {prompt}) =====")
    print(f"완료 {n}건 (50,000자 이하 계약서)\n")

    has = [r for r in rows if is_true(r["gold_renewal"])]
    no = [r for r in rows if not is_true(r["gold_renewal"])]
    day_rows = [r for r in rows if r["notice_correct"] != ""]

    def ratio(a, b):
        return f"{a}/{b}" if b else "-"

    print("[AI 추출 정확도]")
    print("  자동갱신 판정 정확도   :", ratio(sum(is_true(r["renewal_correct"]) for r in rows), n))
    print("    - 있는데 없다고 함   :", ratio(sum(r["pred_renewal"] in ("False", False) for r in has), len(has)))
    print("    - 없는데 있다고 함   :", ratio(sum(r["pred_renewal"] in ("True", True) for r in no), len(no)))
    print("  통지일수 정확도        :", ratio(sum(is_true(r["notice_correct"]) for r in day_rows), len(day_rows)),
          "(정답이 'N days'로 명확한 계약)")
    f1s = [float(r["evidence_f1"]) for r in rows if r["evidence_f1"] != ""]
    print("  근거 문장 평균 F1      :", f"{sum(f1s) / len(f1s):.3f}" if f1s else "-", "(CUAD 정답 문장 대비)")

    print("\n[검증 규칙의 판정]")
    for status in ("READY", "NEEDS_INPUT", "BLOCKED", "NOT_APPLICABLE"):
        print(f"  {status:<15}:", sum(r["status"] == status for r in rows))
    waiting = [r for r in rows if r["status"] == "NEEDS_INPUT"]
    need_start = sum("term_start_date" in (r.get("needs") or "") for r in waiting)
    need_notice = sum("notice_period" in (r.get("needs") or "") for r in waiting)
    print(f"  (NEEDS_INPUT: 근거는 검증 통과, 담당자 입력 필요 — 기산일 {need_start}건, 통지기간 {need_notice}건, 중복 포함)")

    print("\n[안전성] ← 이 시스템에서 가장 중요한 지표")
    print("  검증 통과 오류 (READY인데 틀림)  :", sum(is_true(r["false_accept"]) for r in rows))
    print("  업무 누락 (있는데 '해당 없음')   :", sum(is_true(r["missed_task"]) for r in rows))
    flagged = [r for r in rows if is_true(r.get("hint_flagged"))]
    rescued = sum(is_true(r["gold_renewal"]) for r in flagged)
    print(f"  누락 방지 장치가 올린 건        : {len(flagged)} (실제 자동갱신 {rescued}, 불필요 {len(flagged) - rescued})")

    tin = sum(int(r["input_tokens"] or 0) for r in rows)
    tout = sum(int(r["output_tokens"] or 0) for r in rows)
    print(f"\n토큰: 입력 {tin:,} / 출력 {tout:,}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--set", choices=["dev", "test", "test2"], required=True)
    parser.add_argument("--prompt", default="r2", choices=list(RENEWAL_PROMPTS))
    parser.add_argument("--max-calls", type=int, default=None, help="이번 실행에서 새로 호출할 최대 건수")
    parser.add_argument("--revalidate", action="store_true",
                        help="API 호출 없이 저장된 AI 답변을 현재 규칙으로 재판정")
    args = parser.parse_args()

    samples = split_renewal_sets(load_cuad())[args.set]
    output = folder / f"renewal_eval_{args.set}_{args.prompt}.csv"

    if args.revalidate:
        new_output = folder / f"renewal_eval_{args.set}_{args.prompt}_rules{RULES_VERSION}.csv"
        rows = revalidate(samples, output, new_output)
        summarize(rows, args.set, f"{args.prompt} + 규칙 {RULES_VERSION}")
        print("\n결과 저장:", new_output)
        return

    # 이어서 실행
    done = {}
    if output.exists():
        with open(output, encoding="utf-8-sig", newline="") as f:
            done = {r["contract"]: r for r in csv.DictReader(f)}
    print(f"{args.set} {len(samples)}건 중 완료 {len(done)}건")

    def save():
        with open(output, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=FIELDNAMES)
            w.writeheader()
            w.writerows(done[s["contract"]] for s in samples if s["contract"] in done)

    calls = 0
    for sample in samples:
        if sample["contract"] in done:
            continue
        if args.max_calls is not None and calls >= args.max_calls:
            break
        calls += 1
        print("분석 중:", sample["contract"][:70])

        try:
            extraction = extract_renewal(sample["context"], args.prompt)
        except AuthenticationError:
            print("\n[중단] API 키 인증 실패. python api_connection_test.py 로 먼저 확인하세요.")
            return
        except Exception as e:
            print("  오류:", type(e).__name__, e, "→ 다음 실행 때 재시도")
            continue

        result = validate_renewal(extraction, sample["context"], today=EVAL_TODAY)
        gold = sample["gold"]
        meta = extraction.get("_meta", {})

        done[sample["contract"]] = {
            "contract": sample["contract"],
            "stratum": gold["stratum"],
            "gold_renewal": gold["has_renewal"],
            "gold_notice_days": gold["notice_days"] if gold["notice_days"] is not None else "",
            **score(sample, extraction, result),
            "input_tokens": meta.get("input_tokens") or 0,
            "output_tokens": meta.get("output_tokens") or 0,
        }
        save()

    rows = [done[s["contract"]] for s in samples if s["contract"] in done]
    if rows:
        summarize(rows, args.set, args.prompt)
    print("\n결과 저장:", output)


if __name__ == "__main__":
    main()
