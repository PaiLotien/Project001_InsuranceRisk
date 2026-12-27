"""SQLite 预警处置状态机，所有时刻统一使用 UTC Unix 秒。"""

import json
import math
import sqlite3
import time
import uuid
from pathlib import Path

DEFAULT_DB = Path(__file__).resolve().parents[2] / "data/runtime/irds.db"
STATES = ["新建", "已确认", "处置中", "已关闭"]
TERMINAL = {"已关闭", "已作废"}


class AlertLifecycle:
    def __init__(self, path=None):
        path = Path(path or DEFAULT_DB)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        with self.connect() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS lifecycle (id TEXT PRIMARY KEY,status TEXT,owner TEXT,deadline REAL,escalated INTEGER,records TEXT)"
            )

            columns = {r[1] for r in db.execute("PRAGMA table_info(lifecycle)")}
            if "alert_ref" not in columns:
                db.execute("ALTER TABLE lifecycle ADD COLUMN alert_ref TEXT NOT NULL DEFAULT ''")
            if "supervisor_email" not in columns:
                db.execute("ALTER TABLE lifecycle ADD COLUMN supervisor_email TEXT NOT NULL DEFAULT ''")
            if "auto_escalation" not in columns:
                db.execute("ALTER TABLE lifecycle ADD COLUMN auto_escalation INTEGER NOT NULL DEFAULT 0")
            db.execute("CREATE TABLE IF NOT EXISTS escalation_outbox (case_id TEXT, at REAL, recipient TEXT, status TEXT, PRIMARY KEY(case_id,at))")

    def connect(self):
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        return db

    def create(self, owner, deadline, *, now=None, alert_ref="", supervisor_email="", auto_escalation=False):
        if not owner or not owner.strip():
            raise ValueError("责任人必填")
        if not math.isfinite(float(deadline)):
            raise ValueError("处置时限必须为有限时间")
        from src.notification.address_input import parse_addresses
        addresses = parse_addresses(supervisor_email)
        if auto_escalation and not addresses:
            raise ValueError("启用自动通知前须配置并确认上级邮箱")
        ident = uuid.uuid4().hex
        with self.connect() as db:
            db.execute(
                "INSERT INTO lifecycle (id,status,owner,deadline,escalated,records,alert_ref,supervisor_email,auto_escalation) VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    ident,
                    STATES[0],
                    owner,
                    float(deadline),
                    0,
                    json.dumps(
                        [{"status": STATES[0], "at": now if now is not None else time.time(), "note": "创建", "owner": owner.strip()}],
                        ensure_ascii=False,
                    ),
                    alert_ref, ";".join(addresses), int(bool(auto_escalation)),
                ),
            )
        return ident

    def get(self, ident):
        with self.connect() as db:
            row = db.execute("SELECT * FROM lifecycle WHERE id=?", (ident,)).fetchone()
        if row is None:
            raise KeyError(ident)
        result = dict(row)
        result["records"] = json.loads(result["records"])
        return result

    def transition(self, ident, status, note, *, now=None):
        if not note.strip():
            raise ValueError("处置记录必填")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM lifecycle WHERE id=?", (ident,)).fetchone()
            if row is None:
                raise KeyError(ident)
            if row["status"] in TERMINAL or status != STATES[STATES.index(row["status"]) + 1]:
                raise ValueError("非法状态流转")
            records = json.loads(row["records"])
            records.append(
                {"status": status, "at": now if now is not None else time.time(), "note": note, "owner": row["owner"]}
            )
            if status == "已关闭":
                db.execute("UPDATE escalation_outbox SET status='已撤销' WHERE case_id=? AND status LIKE '待%'",(ident,))
            db.execute(
                "UPDATE lifecycle SET status=?,records=? WHERE id=?",
                (status, json.dumps(records, ensure_ascii=False), ident),
            )
        return self.get(ident)

    def escalate_overdue(self, *, now=None):
        timestamp = now if now is not None else time.time()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute(
                "SELECT * FROM lifecycle WHERE status NOT IN ('已关闭','已作废') AND deadline<? AND escalated=0", (timestamp,)
            ).fetchall()
            db.execute("CREATE TABLE IF NOT EXISTS escalation_outbox (case_id TEXT, at REAL, recipient TEXT, status TEXT, PRIMARY KEY(case_id,at))")
            for row in rows:
                records = json.loads(row["records"])
                records.append({"status": row["status"], "at": timestamp, "note": "超时升级", "owner": row["owner"], "通知状态": "待核对上级收件人"})
                pending = "待自动通知" if row["auto_escalation"] and row["supervisor_email"] else "待核对上级收件人"
                db.execute("INSERT OR IGNORE INTO escalation_outbox VALUES (?,?,?,?)", (row["id"], timestamp, row["supervisor_email"], pending))
                db.execute(
                    "UPDATE lifecycle SET escalated=1,records=? WHERE id=?",
                    (json.dumps(records, ensure_ascii=False), row["id"]),
                )
            return len(rows)

    def list_cases(self):
        """按截止时间返回全部处置单，供处置跟踪页展示。"""
        with self.connect() as db:
            rows = db.execute("SELECT * FROM lifecycle ORDER BY deadline").fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item["records"] = json.loads(item["records"])
            result.append(item)
        return result


    def revise(self, ident, note, *, owner=None, deadline=None, rollback=False, void=False, now=None):
        """改派/改期/回退/作废保留明确理由与审计轨迹，不删除历史。"""
        if not str(note).strip():
            raise ValueError("变更原因必填")
        if owner is not None and not str(owner).strip():
            raise ValueError("责任人必填")
        if deadline is not None and not math.isfinite(float(deadline)):
            raise ValueError("截止时间无效")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM lifecycle WHERE id=?", (ident,)).fetchone()
            if row is None:
                raise KeyError(ident)
            if row["status"] in TERMINAL:
                raise ValueError("已关闭或作废的处置单不可修改")
            status = row["status"]
            if void:
                status = "已作废"
            elif rollback:
                if status == STATES[0]:
                    raise ValueError("新建状态不能再回退")
                status = STATES[STATES.index(status)-1]
            new_owner = owner if owner is not None else row["owner"]
            new_deadline = float(deadline) if deadline is not None else row["deadline"]
            records = json.loads(row["records"])
            records.append({"status":status,"at":now if now is not None else time.time(),"note":note,
                            "owner":new_owner,"原责任人":row["owner"],"原截止":row["deadline"],"新截止":new_deadline})
            if void or deadline is not None:
                db.execute("UPDATE escalation_outbox SET status='已撤销' WHERE case_id=? AND status LIKE '待%'",(ident,))
            db.execute("UPDATE lifecycle SET status=?,owner=?,deadline=?,escalated=?,records=? WHERE id=?",
                       (status,new_owner,new_deadline,0 if deadline is not None else row["escalated"],
                        json.dumps(records,ensure_ascii=False),ident))
        return self.get(ident)

    def append_note(self, ident, note, *, now=None):
        return self.revise(ident, note, now=now)

    def escalation_notices(self):
        with self.connect() as db:
            db.execute("CREATE TABLE IF NOT EXISTS escalation_outbox (case_id TEXT, at REAL, recipient TEXT, status TEXT, PRIMARY KEY(case_id,at))")
            return [dict(r) for r in db.execute("SELECT * FROM escalation_outbox ORDER BY at DESC")]


    def send_escalation_notice(self, ident, stamp, recipients="", *, confirmed=False, sender=None):
        """先原子占用待发送记录，避免重复投递；未确认不发送。"""
        from html import escape
        from src.notification.address_input import parse_addresses
        from src.notification.email_sender import send_email
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            notice=db.execute("SELECT * FROM escalation_outbox WHERE case_id=? AND at=?",(ident,stamp)).fetchone()
            case=db.execute("SELECT * FROM lifecycle WHERE id=?",(ident,)).fetchone()
            if notice is None or case is None or notice["status"] not in ("待自动通知","待核对上级收件人"):
                raise ValueError("通知不存在、已撤销或已被处理")
            if case["status"] in TERMINAL:
                raise ValueError("处置单已结束")
            auto = notice["status"]=="待自动通知" and bool(case["auto_escalation"])
            if not confirmed and not auto:
                raise ValueError("须先核对收件人")
            if auto and recipients and not confirmed:
                raise ValueError("自动通知只能使用已确认的上级地址")
            addresses=parse_addresses(recipients or notice["recipient"])
            if not addresses:
                raise ValueError("收件人不能为空")
            db.execute("UPDATE escalation_outbox SET status='提交中',recipient=? WHERE case_id=? AND at=?",
                       (";".join(addresses),ident,stamp))
        subject=f"IRDS 处置超时升级 {ident[:8]}"
        body=f"<p>处置单 {escape(ident[:8])} 已超时，请核查。</p><p>责任人：{escape(case['owner'])}</p><p>关联预警：{escape(case['alert_ref'])}</p>"
        try:
            result=(sender or send_email)(subject,body,addresses,[])
            state="模拟成功" if result.status=="success" and result.mode=="mock" else "已提交" if result.status=="success" else "提交失败"
        except Exception:
            state="提交状态不明（勿自动重试）"
        with self.connect() as db:
            db.execute("UPDATE escalation_outbox SET status=? WHERE case_id=? AND at=?",(state,ident,stamp))
        return state

    def check_and_notify(self, *, sender=None):
        """应用运行时检查时限；只自动发送已明确配置并授权的上级通知。"""
        count=self.escalate_overdue()
        for notice in self.escalation_notices():
            if notice["status"]=="待自动通知":
                try:
                    self.send_escalation_notice(notice["case_id"],notice["at"],sender=sender)
                except ValueError:
                    pass
        return count
