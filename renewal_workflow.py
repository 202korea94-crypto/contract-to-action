"""
renewal_workflow.py — 자동갱신 통지 업무 생성 흐름

흐름
  [LLM]   계약서 PDF → 자동갱신 정보 추출 (renewal_extract.py)
          또는 --extraction 으로 준비된 JSON 사용 (시연·테스트용, API 비용 없음)
  [PY]    renewal_rules.validate_renewal → READY / BLOCKED / NOT_APPLICABLE
  [DB]    검토 건 저장 (reviews)
  [사람]  담당자 승인 또는 반려 — BLOCKED 는 승인 불가
  [DB]    승인 시에만 통지 업무 생성 (tasks), 중복 생성 방지, 모든 단계 이력 기록 (events)

실행 예
  python renewal_workflow.py                                          ← AI 추출 (비용 발생)
  python renewal_workflow.py --extraction fixtures/sample_renewal_ok.json
  python renewal_workflow.py --extraction fixtures/sample_renewal_tampered.json
  python renewal_workflow.py --extraction fixtures/sample_renewal_ok.json --decision approve --reviewer 홍길동
"""

from datetime import date
from pathlib import Path
import argparse
import json

from renewal_extract import read_pdf, extract_renewal, save_extraction, DEFAULT_PROMPT
from renewal_rules import validate_renewal
import task_store

folder = Path(__file__).parent


def show_review(extraction, result):
    meta = extraction.get("_meta", {})
    source = f"AI 추출 ({meta.get('model')}, 프롬프트 {meta.get('prompt')})" if meta else "준비된 JSON"
    print("\n========== 자동갱신 통지 검토 ==========")
    print(f"추출 출처     : {source}")
    print(f"자동갱신       : {extraction.get('auto_renewal')}")
    print(f"만료일 (AI)    : {extraction.get('expiration_date')}")
    print(f"통지일수 (AI)  : {extraction.get('notice_days')}")
    print(f"통지기한 (계산): {result['notice_deadline']}   ← Python 계산값")
    print(f"\n[만료일 근거]\n  {extraction.get('expiration_evidence')}")
    print(f"[자동갱신 근거]\n  {extraction.get('renewal_evidence')}")
    print(f"\n검증 상태: {result['status']}")
    for e in result["errors"]:
        print(f"  ✗ {e}")
    for w in result["warnings"]:
        print(f"  ! {w}")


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
    print(f"\n[{label}] 업무 {len(tasks)}건")
    for t in tasks:
        print(f"  #{t['id']} 기한 {t['due_date']} [{t['status']}] {t['title']}")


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
            print("API 키 문제라면 python API_connet_test.py 로 먼저 확인하세요.")
            return
        saved = save_extraction(extraction, pdf_path.name, sha)
        print(f"추출 결과 저장: {saved}")

    today = date.fromisoformat(args.today) if args.today else date.today()
    result = validate_renewal(extraction, text, today=today)
    show_review(extraction, result)

    conn = task_store.connect(args.db)
    show_tasks(conn, "결정 전")

    review_id = task_store.create_review(conn, pdf_path.name, sha, extraction, result)
    print(f"\n검토 건 #{review_id} 등록")

    if result["status"] == "NOT_APPLICABLE":
        print("통지 업무 대상이 아니므로 종료합니다.")
        return

    # 결정 받기
    if args.decision:
        decision = {"approve": "APPROVED", "reject": "REJECTED"}[args.decision]
    else:
        decision = ask_decision(result["status"])

    if decision is None:
        print("보류: 검토 건은 대기 상태로 남습니다.")
        return

    reviewer = args.reviewer or input("담당자 이름: ").strip()

    try:
        outcome = task_store.decide(conn, review_id, decision, reviewer, args.comment)
    except task_store.ApprovalError as e:
        print(f"\n[차단] {e}")
    else:
        if outcome["decision"] == "REJECTED":
            print("\n반려 처리되었습니다. 업무는 생성되지 않습니다.")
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
