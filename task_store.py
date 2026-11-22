"""
task_store.py — 검토·승인·업무 상태를 저장하는 SQLite 저장소 [PY 전용]

왜 데이터베이스(SQLite)인가?
  - JSON 파일은 "누가 언제 승인했고, 그래서 어떤 업무가 생겼는지"를 안전하게 남기기 어렵다.
  - SQLite는 파일 하나(contract_tasks.db)로 동작하는 DB라 설치가 필요 없고,
    "같은 업무 두 번 생성 금지" 같은 규칙을 DB가 직접 지켜준다.

테이블 4개
  reviews   : AI 추출 + Python 검증 결과 1건 (검토 대상)
  decisions : 담당자의 승인/반려 기록 (review 1건당 최대 1번)
  tasks     : 승인 후 생성된 후속 업무
  events    : 모든 상태 변화의 이력 (감사 추적, audit trail)

통제 규칙 (코드와 DB가 이중으로 강제)
                                                          코드(decide)   DB
  1. 검증 통과(READY)한 검토만 승인할 수 있다              if 검사        트리거 only_ready_can_be_approved
  2. 한 검토에 결정은 한 번만 할 수 있다                    if 검사        UNIQUE(review_id)
  3. 승인된 경우에만 업무가 생성된다                        if 분기        트리거 task_requires_approval
  4. 같은 문서·업무 종류·기한의 업무는 한 번만 생성된다     INSERT OR IGNORE  UNIQUE(문서 지문, 업무 종류, 기한)

  코드 검사는 사람이 읽을 수 있는 안내 메시지와 이력(events)을 남기기 위한 것이고,
  DB 규칙은 코드에 실수가 있거나 누군가 DB에 직접 쓰더라도 규칙이 깨지지 않게 하는 마지막 방어선이다.
"""

from datetime import datetime
from pathlib import Path
import json
import sqlite3

DEFAULT_DB = Path(__file__).parent / "contract_tasks.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS reviews (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    document         TEXT NOT NULL,
    document_sha256  TEXT NOT NULL,
    extraction_json  TEXT NOT NULL,      -- AI가 추출한 원본 값 (수정 없이 보관)
    validation_json  TEXT NOT NULL,      -- Python 검증 결과 (담당자 입력값 포함)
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
    document_sha256  TEXT NOT NULL,
    task_type        TEXT NOT NULL,
    title            TEXT NOT NULL,
    due_date         TEXT NOT NULL,
    status           TEXT NOT NULL DEFAULT 'OPEN',
    created_at       TEXT NOT NULL,
    UNIQUE (document_sha256, task_type, due_date)    -- 같은 업무 중복 생성 금지
);

-- 트리거(trigger): 특정 INSERT가 일어나기 직전에 DB가 스스로 실행하는 검사.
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


def connect(db_path=DEFAULT_DB):
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row          # 결과를 이름으로 꺼낼 수 있게 (row["status"])
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    return conn


def _log(conn, review_id, action, detail=""):
    conn.execute(
        "INSERT INTO events (review_id, action, detail, at) VALUES (?, ?, ?, ?)",
        (review_id, action, detail, _now()),
    )


# ===== 1. 검토 건 등록 =====
def create_review(conn, document, document_sha256, extraction, validation, human_inputs=None):
    """human_inputs: 담당자가 보완 입력한 값 (예: {"term_start_date": "2027-01-01", "entered_by": "홍길동"}).
    AI 추출값(extraction)은 수정하지 않고, 사람이 넣은 값은 따로 기록해 출처를 구분한다."""
    if human_inputs:
        validation = {**validation, "human_inputs": human_inputs}

    with conn:   # with 블록 안의 작업은 모두 성공하거나 모두 취소된다 (트랜잭션)
        cur = conn.execute(
            """INSERT INTO reviews
               (document, document_sha256, extraction_json, validation_json, status, created_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (document, document_sha256,
             json.dumps(extraction, ensure_ascii=False),
             json.dumps(validation, ensure_ascii=False),
             validation["status"], _now()),
        )
        review_id = cur.lastrowid
        if human_inputs:
            _log(conn, review_id, "HUMAN_INPUT", json.dumps(human_inputs, ensure_ascii=False))
        _log(conn, review_id, "REVIEW_CREATED", f"검증 결과 {validation['status']}")
    return review_id


def get_review(conn, review_id):
    row = conn.execute("SELECT * FROM reviews WHERE id = ?", (review_id,)).fetchone()
    if row is None:
        raise ApprovalError(f"검토 건 {review_id}이(가) 없습니다.")
    return row


# ===== 2. 승인 / 반려 =====
def decide(conn, review_id, decision, reviewer, comment=""):
    """담당자 결정을 기록한다. 승인이면 후속 업무를 생성한다.
    반환: {"decision": ..., "task_created": bool, "task_id": int | None}"""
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

    task_id, task_created = None, False

    with conn:
        conn.execute(
            "INSERT INTO decisions (review_id, decision, reviewer, comment, decided_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (review_id, decision, reviewer, comment, _now()),
        )
        conn.execute("UPDATE reviews SET status = ? WHERE id = ?", (decision, review_id))
        _log(conn, review_id, decision, f"{reviewer}: {comment}")

        # 통제 규칙 3: 승인된 경우에만 업무 생성
        if decision == "APPROVED":
            validation = json.loads(review["validation_json"])
            task_id, task_created = _create_renewal_task(conn, review, validation)

    return {"decision": decision, "task_created": task_created, "task_id": task_id}


def _create_renewal_task(conn, review, validation):
    due = validation["notice_deadline"]
    basis = f", 기간 계산 기준 {validation['term_convention']}" if validation.get("term_convention") else ""
    title = (f"[{review['document']}] 자동갱신 거절 통지 여부 결정 및 통지 "
             f"(만료일 {validation['expiration_date']}, 통지 {validation['notice_days']}일 전{basis})")

    # 통제 규칙 4: INSERT OR IGNORE + UNIQUE 제약 → 같은 업무가 이미 있으면 새로 만들지 않음
    cur = conn.execute(
        """INSERT OR IGNORE INTO tasks
           (review_id, document_sha256, task_type, title, due_date, created_at)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (review["id"], review["document_sha256"], TASK_RENEWAL_NOTICE, title, due, _now()),
    )

    if cur.rowcount == 1:
        _log(conn, review["id"], "TASK_CREATED", f"기한 {due}")
        return cur.lastrowid, True

    existing = conn.execute(
        "SELECT id FROM tasks WHERE document_sha256 = ? AND task_type = ? AND due_date = ?",
        (review["document_sha256"], TASK_RENEWAL_NOTICE, due),
    ).fetchone()
    _log(conn, review["id"], "TASK_DUPLICATE_SKIPPED", f"기존 업무 #{existing['id']} 유지")
    return existing["id"], False


# ===== 3. 조회 =====
def list_tasks(conn):
    return conn.execute("SELECT * FROM tasks ORDER BY due_date").fetchall()


def list_events(conn, review_id=None):
    if review_id is None:
        return conn.execute("SELECT * FROM events ORDER BY id").fetchall()
    return conn.execute(
        "SELECT * FROM events WHERE review_id = ? ORDER BY id", (review_id,)
    ).fetchall()
