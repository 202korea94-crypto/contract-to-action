"""
task_store.py — 검토·승인·업무 상태를 저장하는 SQLite 저장소 [PY 전용]

왜 데이터베이스(SQLite)인가?
  - JSON 파일은 "누가 언제 승인했고, 그래서 어떤 업무가 생겼는지"를 안전하게 남기기 어렵다.
  - SQLite는 파일 하나(contract_tasks.db)로 동작하는 DB라 설치가 필요 없고,
    "같은 업무 두 번 생성 금지" 같은 규칙을 DB가 직접 지켜준다.

테이블 4개
  reviews   : AI 추출 + Python 검증 결과 1건 (검토 대상)
  decisions : 담당자의 승인/반려 기록 (review 1건당 최대 1번)
  tasks     : 승인 후 생성된 후속 업무 (OPEN → SUPERSEDED / DONE)
  events    : 모든 상태 변화의 이력 (감사 추적, audit trail)

계약 ID (contract_id)
  같은 계약의 개정본은 파일이 달라도 같은 계약으로 봐야 한다.
  그래서 파일 지문(SHA-256)과 별도로 계약 ID로 묶는다. 기본값은 파일 이름(확장자 제외).

통제 규칙 (코드와 DB가 이중으로 강제)
                                                          코드(decide)        DB
  1. 검증 통과(READY)한 검토만 승인할 수 있다              if 검사             트리거 only_ready_can_be_approved
  2. 한 검토에 결정은 한 번만 할 수 있다                    if 검사             UNIQUE(review_id)
  3. 승인된 경우에만 업무가 생성된다                        if 분기             트리거 task_requires_approval
  4. 한 계약에 진행 중(OPEN)인 통지 업무는 1건만            기존 업무 확인      부분 UNIQUE 인덱스 one_open_task_per_contract
  5. 대체(SUPERSEDED)된 업무는 다시 열 수 없다              —                   트리거 superseded_is_final

조건 변경 처리 (Fail-Safe)
  - 새 검토의 기한이 진행 중 업무와 다르면 "조건 변경"으로 표시해 담당자에게 보여준다.
  - 담당자가 승인한 경우에만 기존 업무를 SUPERSEDED 로 바꾸고 새 업무를 만든다.
  - 반려하면 기존 업무는 그대로 유지된다. 시스템이 혼자 기존 의무를 없애지 않는다.
  - 대체된 업무는 지우지 않고 superseded_by 로 어떤 업무로 대체됐는지 남긴다.
"""

from datetime import datetime
from pathlib import Path
import json
import sqlite3

DEFAULT_DB = Path(__file__).parent / "contract_tasks.db"
SCHEMA_VERSION = 2

SCHEMA = """
CREATE TABLE IF NOT EXISTS reviews (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    contract_id      TEXT NOT NULL,      -- 같은 계약의 개정본을 묶는 ID
    document         TEXT NOT NULL,
    document_sha256  TEXT NOT NULL,
    extraction_json  TEXT NOT NULL,      -- AI가 추출한 원본 값 (수정 없이 보관)
    validation_json  TEXT NOT NULL,      -- Python 검증 결과 (담당자 입력값·조건 변경 정보 포함)
    status           TEXT NOT NULL,      -- READY / NEEDS_INPUT / BLOCKED / NOT_APPLICABLE / APPROVED / REJECTED
    created_at       TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS decisions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    review_id   INTEGER NOT NULL UNIQUE REFERENCES reviews(id),   -- UNIQUE: 결정은 1번만
    decision    TEXT NOT NULL CHECK (decision IN ('APPROVED', 'REJECTED')),
    reviewer    TEXT NOT NULL,
    comment     TEXT,
    decided_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tasks (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    review_id        INTEGER NOT NULL REFERENCES reviews(id),
    contract_id      TEXT NOT NULL,
    document_sha256  TEXT NOT NULL,
    task_type        TEXT NOT NULL,
    title            TEXT NOT NULL,
    due_date         TEXT NOT NULL,
    status           TEXT NOT NULL DEFAULT 'OPEN' CHECK (status IN ('OPEN', 'SUPERSEDED', 'DONE')),
    superseded_by    INTEGER REFERENCES tasks(id),     -- 대체한 새 업무 번호
    created_at       TEXT NOT NULL,
    closed_at        TEXT
);

-- 통제 규칙 4: 한 계약·업무 종류에 OPEN 업무는 1건만 (부분 인덱스: status='OPEN' 인 행에만 적용)
CREATE UNIQUE INDEX IF NOT EXISTS one_open_task_per_contract
ON tasks (contract_id, task_type) WHERE status = 'OPEN';

-- 트리거(trigger): 특정 INSERT/UPDATE가 일어나기 직전에 DB가 스스로 실행하는 검사.
-- decide() 함수를 거치지 않고 DB에 직접 쓰는 코드가 생겨도 통제 규칙이 지켜지게 하는 마지막 방어선.

-- 통제 규칙 1: 검증 통과(READY)한 검토만 승인 기록을 남길 수 있다
CREATE TRIGGER IF NOT EXISTS only_ready_can_be_approved
BEFORE INSERT ON decisions
WHEN NEW.decision = 'APPROVED'
     AND (SELECT status FROM reviews WHERE id = NEW.review_id) IS NOT 'READY'
BEGIN
    SELECT RAISE(ABORT, 'DB 규칙: 검증 통과(READY)한 검토만 승인할 수 있습니다');
END;

-- 통제 규칙 3: 승인(APPROVED)된 검토에만 업무를 만들 수 있다
CREATE TRIGGER IF NOT EXISTS task_requires_approval
BEFORE INSERT ON tasks
WHEN (SELECT status FROM reviews WHERE id = NEW.review_id) IS NOT 'APPROVED'
BEGIN
    SELECT RAISE(ABORT, 'DB 규칙: 승인된 검토에만 업무를 만들 수 있습니다');
END;

-- 통제 규칙 5: 대체된 업무는 다시 열거나 바꿀 수 없다 (이력 보존)
CREATE TRIGGER IF NOT EXISTS superseded_is_final
BEFORE UPDATE OF status ON tasks
WHEN OLD.status = 'SUPERSEDED'
BEGIN
    SELECT RAISE(ABORT, 'DB 규칙: 대체(SUPERSEDED)된 업무는 다시 열 수 없습니다');
END;

CREATE TABLE IF NOT EXISTS events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    review_id  INTEGER,
    action     TEXT NOT NULL,
    detail     TEXT,
    at         TEXT NOT NULL
);
"""

TASK_RENEWAL_NOTICE = "RENEWAL_NOTICE"


class ApprovalError(Exception):
    """통제 규칙 위반 (예: 검증 실패 건 승인 시도, 중복 결정)."""


def _now():
    return datetime.now().isoformat(timespec="seconds")


def default_contract_id(document):
    """계약 ID 기본값: 파일 이름에서 확장자를 뺀 것 (예: sample.pdf → sample)."""
    return Path(document).stem


def connect(db_path=DEFAULT_DB):
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row          # 결과를 이름으로 꺼낼 수 있게 (row["status"])
    conn.execute("PRAGMA foreign_keys = ON")
    _check_schema(conn)
    conn.executescript(SCHEMA)
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    return conn


def _check_schema(conn):
    """예전 구조의 DB를 열면 조용히 섞어 쓰지 않고 멈춘다.
    (시연 데이터이므로 자동 변환 대신 새로 만들도록 안내 — 구조가 섞이면 통제 규칙을 보장할 수 없음)"""
    has_tables = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='tasks'").fetchone()
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if has_tables and version != SCHEMA_VERSION:
        conn.close()
        raise RuntimeError(
            f"DB 구조가 바뀌었습니다 (현재 {version} → 필요 {SCHEMA_VERSION}). "
            "contract_tasks.db 를 지우거나 이름을 바꾼 뒤 다시 실행하세요 (시연 기록만 들어 있는 파일)."
        )


def _log(conn, review_id, action, detail=""):
    conn.execute(
        "INSERT INTO events (review_id, action, detail, at) VALUES (?, ?, ?, ?)",
        (review_id, action, detail, _now()),
    )


# ===== 1. 진행 중 업무 조회와 조건 변경 비교 =====
def current_open_task(conn, contract_id, task_type=TASK_RENEWAL_NOTICE):
    return conn.execute(
        "SELECT * FROM tasks WHERE contract_id = ? AND task_type = ? AND status = 'OPEN'",
        (contract_id, task_type),
    ).fetchone()


def compare_with_open_task(conn, contract_id, validation):
    """새 검증 결과를 진행 중인 업무와 비교한다.
    반환: None (진행 중 업무 없음) 또는
          {"task_id", "old_due", "new_due", "old_title", "changed": bool}"""
    task = current_open_task(conn, contract_id)
    if task is None:
        return None
    new_due = validation.get("notice_deadline")
    return {
        "task_id": task["id"],
        "old_due": task["due_date"],
        "new_due": new_due,
        "old_title": task["title"],
        "changed": new_due is not None and new_due != task["due_date"],
    }


# ===== 2. 검토 건 등록 =====
def create_review(conn, document, document_sha256, extraction, validation,
                  human_inputs=None, contract_id=None):
    """human_inputs: 담당자가 보완 입력한 값 (예: {"term_start_date": "2027-01-01", "entered_by": "홍길동"}).
    AI 추출값(extraction)은 수정하지 않고, 사람이 넣은 값은 따로 기록해 출처를 구분한다.
    contract_id: 같은 계약의 개정본을 묶는 ID. 없으면 파일 이름."""
    contract_id = contract_id or default_contract_id(document)
    change = compare_with_open_task(conn, contract_id, validation)

    validation = dict(validation)
    if human_inputs:
        validation["human_inputs"] = human_inputs
    if change:
        validation["condition_change"] = change

    with conn:   # with 블록 안의 작업은 모두 성공하거나 모두 취소된다 (트랜잭션)
        cur = conn.execute(
            """INSERT INTO reviews
               (contract_id, document, document_sha256, extraction_json, validation_json, status, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (contract_id, document, document_sha256,
             json.dumps(extraction, ensure_ascii=False),
             json.dumps(validation, ensure_ascii=False),
             validation["status"], _now()),
        )
        review_id = cur.lastrowid
        if human_inputs:
            _log(conn, review_id, "HUMAN_INPUT", json.dumps(human_inputs, ensure_ascii=False))
        _log(conn, review_id, "REVIEW_CREATED", f"계약 {contract_id}, 검증 결과 {validation['status']}")
        if change and change["changed"]:
            _log(conn, review_id, "CONDITION_CHANGE_DETECTED",
                 f"진행 중 업무 #{change['task_id']} 기한 {change['old_due']} → 새 검토 기한 {change['new_due']}")
    return review_id


def get_review(conn, review_id):
    row = conn.execute("SELECT * FROM reviews WHERE id = ?", (review_id,)).fetchone()
    if row is None:
        raise ApprovalError(f"검토 건 {review_id}이(가) 없습니다.")
    return row


# ===== 3. 승인 / 반려 =====
def decide(conn, review_id, decision, reviewer, comment=""):
    """담당자 결정을 기록한다. 승인이면 후속 업무를 생성하고, 조건이 바뀌었으면 기존 업무를 대체한다.
    반환: {"decision", "task_created": bool, "task_id": int | None, "superseded_task_id": int | None}"""
    if decision not in ("APPROVED", "REJECTED"):
        raise ApprovalError("결정은 APPROVED 또는 REJECTED 만 가능합니다.")
    if not reviewer.strip():
        raise ApprovalError("결정한 담당자 이름이 필요합니다.")

    review = get_review(conn, review_id)

    # 통제 규칙 2: 결정은 한 번만
    if review["status"] in ("APPROVED", "REJECTED"):
        raise ApprovalError(f"검토 건 {review_id}은(는) 이미 {review['status']} 처리되었습니다.")

    # 통제 규칙 1: 검증을 통과한 건만 승인 가능 (Fail-Safe)
    if decision == "APPROVED" and review["status"] != "READY":
        with conn:
            _log(conn, review_id, "APPROVAL_BLOCKED", f"상태 {review['status']} 승인 시도 차단")
        raise ApprovalError(
            f"검증 상태가 {review['status']}인 건은 승인할 수 없습니다. 원문 확인 후 반려하세요."
        )

    outcome = {"decision": decision, "task_created": False, "task_id": None, "superseded_task_id": None}

    with conn:
        conn.execute(
            "INSERT INTO decisions (review_id, decision, reviewer, comment, decided_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (review_id, decision, reviewer, comment, _now()),
        )
        conn.execute("UPDATE reviews SET status = ? WHERE id = ?", (decision, review_id))
        _log(conn, review_id, decision, f"{reviewer}: {comment}")

        # 통제 규칙 3: 승인된 경우에만 업무 생성 (반려하면 기존 업무는 그대로)
        if decision == "APPROVED":
            validation = json.loads(review["validation_json"])
            outcome.update(_create_or_replace_task(conn, review, validation))

    return outcome


_UNIT_LABEL = {"days": "일", "weeks": "주", "months": "개월"}


def _notice_text(validation):
    """업무 제목의 통지기간 표기. v5부터 주·월 단위가 있어 notice_period 를 우선 쓴다.
    (이전에 저장된 검토 건에는 notice_period 가 없으므로 notice_days 로 대신한다)"""
    period = validation.get("notice_period")
    if period:
        return f"{period['value']}{_UNIT_LABEL.get(period['unit'], period['unit'])}"
    return f"{validation['notice_days']}일"


def _create_or_replace_task(conn, review, validation):
    due = validation["notice_deadline"]
    basis = f", 기간 계산 기준 {validation['term_convention']}" if validation.get("term_convention") else ""
    by_human = ", 통지기간 담당자 입력" if validation.get("notice_source") == "담당자 입력" else ""
    title = (f"[{review['contract_id']}] 자동갱신 거절 통지 여부 결정 및 통지 "
             f"(만료일 {validation['expiration_date']}, 통지 {_notice_text(validation)} 전{basis}{by_human}, "
             f"근거 문서 {review['document']})")

    existing = current_open_task(conn, review["contract_id"])

    # 같은 계약에 같은 기한의 업무가 이미 진행 중 → 새로 만들지 않음 (중복 실행 방지)
    if existing is not None and existing["due_date"] == due:
        _log(conn, review["id"], "TASK_DUPLICATE_SKIPPED", f"기존 업무 #{existing['id']} 유지 (기한 동일)")
        return {"task_created": False, "task_id": existing["id"]}

    # 조건 변경 → 기존 업무를 먼저 대체 처리 (계약당 OPEN 1건 규칙 때문에 순서가 중요)
    if existing is not None:
        conn.execute(
            "UPDATE tasks SET status = 'SUPERSEDED', closed_at = ? WHERE id = ?",
            (_now(), existing["id"]),
        )

    cur = conn.execute(
        """INSERT INTO tasks
           (review_id, contract_id, document_sha256, task_type, title, due_date, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (review["id"], review["contract_id"], review["document_sha256"],
         TASK_RENEWAL_NOTICE, title, due, _now()),
    )
    new_id = cur.lastrowid
    _log(conn, review["id"], "TASK_CREATED", f"업무 #{new_id}, 기한 {due}")

    if existing is not None:
        conn.execute("UPDATE tasks SET superseded_by = ? WHERE id = ?", (new_id, existing["id"]))
        _log(conn, review["id"], "TASK_SUPERSEDED",
             f"기존 업무 #{existing['id']} (기한 {existing['due_date']}) → 새 업무 #{new_id} (기한 {due})")
        return {"task_created": True, "task_id": new_id, "superseded_task_id": existing["id"]}

    return {"task_created": True, "task_id": new_id}


# ===== 4. 조회 =====
def list_tasks(conn, include_closed=True):
    if include_closed:
        return conn.execute("SELECT * FROM tasks ORDER BY contract_id, id").fetchall()
    return conn.execute("SELECT * FROM tasks WHERE status = 'OPEN' ORDER BY due_date").fetchall()


def list_events(conn, review_id=None):
    if review_id is None:
        return conn.execute("SELECT * FROM events ORDER BY id").fetchall()
    return conn.execute(
        "SELECT * FROM events WHERE review_id = ? ORDER BY id", (review_id,)
    ).fetchall()
