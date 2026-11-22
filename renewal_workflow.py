"""
renewal_workflow.py — 자동갱신 통지 업무 생성 흐름

흐름
  [LLM]   계약서 PDF → 자동갱신 정보 추출 (renewal_extract.py)
          또는 --extraction 으로 준비된 JSON 사용 (시연·테스트용, API 비용 없음)
  [PY]    renewal_rules.validate_renewal → READY / NEEDS_INPUT / BLOCKED / NOT_APPLICABLE
  [사람]  NEEDS_INPUT 이면 담당자가 기산일을 입력 → 다시 검증
  [DB]    검토 건 저장 (reviews)
  [사람]  담당자 승인 또는 반려 — BLOCKED 는 승인 불가
  [DB]    승인 시에만 통지 업무 생성 (tasks), 중복 생성 방지, 모든 단계 이력 기록 (events)

실행 예
  python renewal_workflow.py                                          ← AI 추출 (비용 발생)
  python renewal_workflow.py --extraction fixtures/sample_renewal_ok.json
  python renewal_workflow.py --extraction fixtures/sample_renewal_tampered.json
  python renewal_workflow.py --extraction fixtures/sample_renewal_ok.json --decision approve --reviewer 홍길동
  python renewal_workflow.py --extraction fixtures/sample_renewal_term.json --start-date 2027-01-01
  python renewal_workflow.py ... --convention B        ← 기간 계산 기준 B(응당일)로 계산
  python renewal_workflow.py --pdf sample_amended.pdf --extraction fixtures/sample_renewal_amended.json --contract-id sample
                                                        ← 조건 변경: 개정 계약서를 기존 계약(sample)에 연결
"""

from datetime import date
from pathlib import Path
import argparse
import json

from renewal_extract import read_pdf, extract_renewal, save_extraction, DEFAULT_PROMPT
from renewal_rules import validate_renewal, as_list, parse_notice_period, notice_label, CONVENTIONS, DEFAULT_CONVENTION
import task_store

folder = Path(__file__).parent


def show_review(extraction, result):
    meta = extraction.get("_meta", {})
    source = f"AI 추출 ({meta.get('model')}, 프롬프트 {meta.get('prompt')})" if meta else "준비된 JSON"
    print("\n========== 자동갱신 통지 검토 ==========")
    print(f"추출 출처     : {source}")
    print(f"자동갱신       : {extraction.get('auto_renewal')}")
    print(f"만료일 (AI)    : {extraction.get('expiration_date')}")
    term = extraction.get("term_length")
    if term:
        print(f"계약기간 (AI)  : {term.get('value')} {term.get('unit')}  "
              f"기산 기준: {extraction.get('term_start_text') or '-'}  "
              f"기산일: {extraction.get('term_start_date') or '계약서에 없음'}")
    print(f"통지일수 (AI)  : {extraction.get('notice_days')}")
    print(f"통지기간 (확정): {notice_label(result.get('notice_period'))}  ({result.get('notice_source') or '-'})")
    print(f"만료일 (확정)  : {result['expiration_date']}  ← {result.get('expiration_source') or '-'}")
    print(f"통지기한 (계산): {result['notice_deadline']}   ← Python 계산값")
    for label, field in (("만료일·계약기간 근거", "expiration_evidence"),
                         ("자동갱신 근거", "renewal_evidence"),
                         ("기산일 근거", "start_evidence")):
        sentences = as_list(extraction.get(field))
        if sentences:
            print(f"\n[{label}]")
            for i, sentence in enumerate(sentences, 1):
                print(f"  {i}. {sentence}")
    print(f"\n검증 상태: {result['status']}")
    for e in result["errors"]:
        print(f"  ✗ {e}")
    for w in result["warnings"]:
        print(f"  ! {w}")
    # v4 업무 누락 방지: AI가 '자동갱신 아님'이라 했지만 원문에서 찾은 표현
    for i, hint in enumerate(result.get("renewal_hints") or [], 1):
        print(f"  [원문 자동갱신 표현 {i}] {hint}")


def ask_decision(status):
    """담당자 입력. BLOCKED 는 승인 선택지를 아예 보여주지 않는다."""
    if status == "READY":
        prompt = "\n결정을 입력하세요 [a=승인 / r=반려 / q=보류]: "
        choices = {"a": "APPROVED", "r": "REJECTED", "q": None}
    else:
        prompt = "\n검증 실패 건은 승인할 수 없습니다. [r=반려 / q=보류]: "
        choices = {"r": "REJECTED", "q": None}

    while True:
        answer = input(prompt).strip().lower()
        if answer in choices:
            return choices[answer]
        print("  올바른 값을 입력하세요.")


def show_tasks(conn, label):
    tasks = task_store.list_tasks(conn)
    open_count = sum(t["status"] == "OPEN" for t in tasks)
    print(f"\n[{label}] 업무 {len(tasks)}건 (진행 중 {open_count}건)")
    for t in tasks:
        link = f" → #{t['superseded_by']}로 대체" if t["superseded_by"] else ""
        print(f"  #{t['id']} 기한 {t['due_date']} [{t['status']}{link}] {t['title']}")


def show_condition_change(conn, contract_id, result):
    """진행 중인 업무와 새 검토 결과를 비교해 담당자에게 보여준다."""
    change = task_store.compare_with_open_task(conn, contract_id, result)
    if change is None:
        return
    if change["changed"]:
        print("\n⚠ 조건 변경 감지")
        print(f"  진행 중 업무 #{change['task_id']}: 기한 {change['old_due']}")
        print(f"  이번 검토 결과      : 기한 {change['new_due']}")
        print("  → 승인하면 기존 업무는 '대체됨(SUPERSEDED)'으로 바뀌고 새 업무가 생성됩니다.")
        print("  → 반려하면 기존 업무가 그대로 유지됩니다.")
    else:
        print(f"\n참고: 같은 기한의 업무 #{change['task_id']}가 이미 진행 중입니다 (승인해도 새로 만들지 않음).")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--pdf", default=str(folder / "sample.pdf"))
    parser.add_argument("--extraction", help="준비된 추출 결과 JSON (없으면 AI로 추출)")
    parser.add_argument("--prompt", default=DEFAULT_PROMPT, help="AI 추출 프롬프트 버전")
    parser.add_argument("--db", default=str(task_store.DEFAULT_DB))
    parser.add_argument("--decision", choices=["approve", "reject"],
                        help="입력 창 없이 결정할 때 (시연·테스트용)")
    parser.add_argument("--reviewer", default="", help="결정한 담당자 이름")
    parser.add_argument("--comment", default="")
    parser.add_argument("--today", help="기준일 YYYY-MM-DD (기한 경과 시연용, 기본: 오늘)")
    parser.add_argument("--start-date", help="기산일 YYYY-MM-DD (계약서에 날짜가 없을 때 담당자 입력)")
    parser.add_argument("--notice", help='통지기간 담당자 입력, 예: "6 weeks", "3 months", "45 days" '
                                         "(AI가 일 단위로 확정하지 못했을 때)")
    parser.add_argument("--convention", choices=CONVENTIONS, default=DEFAULT_CONVENTION,
                        help="기간 계산 기준: A=응당일 전날(기본), B=응당일")
    parser.add_argument("--contract-id", help="계약 ID (개정 계약서를 기존 계약에 연결할 때). 기본: 파일 이름")
    args = parser.parse_args()

    pdf_path = Path(args.pdf)
    text, sha = read_pdf(pdf_path)

    if args.extraction:
        with open(args.extraction, encoding="utf-8") as f:
            extraction = json.load(f)
    else:
        print("AI로 자동갱신 정보를 추출하는 중...")
        try:
            extraction = extract_renewal(text, args.prompt)
        except Exception as e:
            # 추출에 실패하면 검토 건을 만들지 않고 끝낸다 (불완전한 결과로 승인 단계에 가지 않게)
            print(f"\n[중단] AI 추출 실패: {type(e).__name__}: {e}")
            print("API 키 문제라면 python api_connection_test.py 로 먼저 확인하세요.")
            return
        saved = save_extraction(extraction, pdf_path.name, sha)
        print(f"추출 결과 저장: {saved}")

    today = date.fromisoformat(args.today) if args.today else date.today()
    start_input = date.fromisoformat(args.start_date) if args.start_date else None
    notice_input = args.notice

    def run_validation():
        return validate_renewal(extraction, text, today=today, start_date_input=start_input,
                                convention=args.convention, notice_input=notice_input)

    result = run_validation()
    show_review(extraction, result)

    # 계약서에 없는 값은 담당자에게 입력받아 다시 검증한다 (AI 값은 그대로 두고 사람 입력을 추가)
    reviewer = args.reviewer.strip()
    if result["status"] == "NEEDS_INPUT" and not args.decision:
        changed = False
        if "term_start_date" in result["needs"]:
            answer = input("\n기산일을 입력하세요 (YYYY-MM-DD, 엔터=보류): ").strip()
            if answer:
                try:
                    start_input = date.fromisoformat(answer)
                    changed = True
                except ValueError:
                    print("날짜 형식이 아닙니다.")
        if "notice_period" in result["needs"]:
            answer = input('\n통지기간을 원문 단위 그대로 입력하세요 (예: "6 weeks", "3 months", 엔터=보류): ').strip()
            if answer:
                if parse_notice_period(answer) is None:
                    print("형식이 올바르지 않습니다 (숫자 + days/weeks/months).")
                else:
                    notice_input = answer
                    changed = True
        if changed:
            result = run_validation()
            show_review(extraction, result)

    human_inputs = {}
    if start_input is not None:
        human_inputs["term_start_date"] = start_input.isoformat()
        human_inputs["convention"] = args.convention
    if notice_input:
        human_inputs["notice_period"] = parse_notice_period(notice_input) or notice_input
    if human_inputs:
        # 누가 값을 넣었는지는 감사 추적에서 중요하므로 입력 시점에 이름을 받는다
        while not reviewer:
            reviewer = input("값을 입력한 담당자 이름: ").strip()
        human_inputs["entered_by"] = reviewer
    human_inputs = human_inputs or None

    contract_id = args.contract_id or task_store.default_contract_id(pdf_path.name)
    print(f"\n계약 ID: {contract_id}")

    try:
        conn = task_store.connect(args.db)
    except RuntimeError as e:
        print(f"\n[중단] {e}")
        return
    show_tasks(conn, "결정 전")
    show_condition_change(conn, contract_id, result)

    review_id = task_store.create_review(conn, pdf_path.name, sha, extraction, result,
                                         human_inputs, contract_id=contract_id)
    print(f"\n검토 건 #{review_id} 등록")

    if result["status"] == "NOT_APPLICABLE":
        print("통지 업무 대상이 아니므로 종료합니다.")
        return
    if result["status"] == "NEEDS_INPUT":
        hints = {"term_start_date": "--start-date YYYY-MM-DD", "notice_period": '--notice "6 weeks"'}
        print("입력이 필요한 값이 없어 보류합니다. 다음 옵션으로 다시 실행하세요: "
              + ", ".join(hints[n] for n in result["needs"]))
        return

    # 결정 받기
    if args.decision:
        decision = {"approve": "APPROVED", "reject": "REJECTED"}[args.decision]
    else:
        decision = ask_decision(result["status"])

    if decision is None:
        print("보류: 검토 건은 대기 상태로 남습니다.")
        return

    while not reviewer:
        reviewer = input("담당자 이름: ").strip()

    try:
        outcome = task_store.decide(conn, review_id, decision, reviewer, args.comment)
    except task_store.ApprovalError as e:
        print(f"\n[차단] {e}")
    else:
        if outcome["decision"] == "REJECTED":
            print("\n반려 처리되었습니다. 업무는 생성되지 않으며, 진행 중인 업무가 있다면 그대로 유지됩니다.")
        elif outcome.get("superseded_task_id"):
            print(f"\n승인 완료 → 기존 업무 #{outcome['superseded_task_id']}를 대체하고 "
                  f"새 업무 #{outcome['task_id']} 생성")
        elif outcome["task_created"]:
            print(f"\n승인 완료 → 업무 #{outcome['task_id']} 생성")
        else:
            print(f"\n승인 완료 → 같은 업무(#{outcome['task_id']})가 이미 있어 새로 만들지 않았습니다.")

    show_tasks(conn, "결정 후")

    print(f"\n[이력] 검토 건 #{review_id}")
    for ev in task_store.list_events(conn, review_id):
        print(f"  {ev['at']}  {ev['action']:<24} {ev['detail']}")


if __name__ == "__main__":
    main()
