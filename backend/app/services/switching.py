"""切槽同事务与旧槽清留的唯一业务入口。

设计铁律（对应现场口径）：
1. 切槽与旧槽清留是同一笔数据库事务：任何一步失败整体回滚，不允许半截清包/双挂落库。
2. 读侧「旧槽包是否仍挂」必须能从持久记录重放：以 switch_receipts + retention_gaps +
   slots 写态三方互证，禁止只看 slots.firmware_id/role 字面量。
3. 清留口径全系统只贯彻一种：ACTIVE_RETENTION_POLICY 部署期写死，切槽路径不接受现场传参。
4. 保旧：切后旧包可挂但未清账必须可核（同事务落未清缺口），缺口未关探活不得放行。
   清旧：切槽成功即同事务把旧槽写态回空并解挂；清旧失败整笔回滚，新槽不得现运行。
5. 在途改回退拨不在本题范围，本模块不实现回拨语义。
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from contextvars import ContextVar
from typing import Any

from app import config
from app.db import connect, init_schema
from app.services.common import WRITE_LOCK, now_iso

KEEP_OLD = "KEEP_OLD"
CLEAN_OLD = "CLEAN_OLD"

WRITE_OK = "完好"
WRITE_EMPTY = "空"
WRITE_FLASHING = "写闪中"
GAP_OPEN = "未关"
GAP_CLOSED = "已关"
OUTCOME_COMMITTED = "已切"
OUTCOME_ROLLED_BACK = "已回滚"

# 进程内写互斥：切槽写口与写闪写口互斥，杜绝并发切与写闪交错。
# 锁本体定义在 services.common，保证模块 reload 后所有写者仍共用同一把锁。
# 配合 SQLite 单连接事务，保证同一时刻只有一个写者进入临界区。
_WRITE_LOCK = WRITE_LOCK

# 测试用故障注入：在清留动作执行前抛错，模拟「半截清包」与「清旧失败」。
# 用 ContextVar 而非全局变量，避免并发用例相互污染。
_FAULT_BEFORE_RETENTION: ContextVar[bool] = ContextVar("fault_before_retention", default=False)


class SwitchError(RuntimeError):
    """切槽业务错误（整笔回滚，不产生任何已切回执）。"""


class RetentionFault(RuntimeError):
    """清留动作自身故障（注入或底层写失败），触发同事务回滚。"""


def arm_retention_fault() -> None:
    _FAULT_BEFORE_RETENTION.set(True)


def clear_retention_fault() -> None:
    _FAULT_BEFORE_RETENTION.set(False)


class RetentionPolicy(ABC):
    """旧槽清留策略接口。两套实现的分叉只允许存在于此边界之内。"""

    name: str

    @abstractmethod
    def apply(self, conn, *, board_id: int, old_slot_key: str, old_firmware_id: int | None,
              ts: str, receipt_id: int) -> dict[str, Any]:
        """在调用方已开启的同一事务内执行旧槽清留，返回旧槽处理摘要。

        实现必须只通过传入的 conn 写库，禁止自行提交；提交/回滚由调用方统一裁决。
        """

    @abstractmethod
    def replay_mounted(self, *, old_slot_retained: bool, open_gap: dict | None,
                       slot_firmware_id: int | None, write_state: str) -> dict[str, Any]:
        """依据持久记录重放「旧槽包是否仍挂」，给出该口径下的权威判定。"""


class CleanOldPolicy(RetentionPolicy):
    """清旧：切槽成功即同事务清空旧槽写态并解挂。"""

    name = CLEAN_OLD

    def apply(self, conn, *, board_id, old_slot_key, old_firmware_id, ts, receipt_id):
        if _FAULT_BEFORE_RETENTION.get():
            raise RetentionFault("注入：清旧解挂前故障")
        # 写态回空 + 解挂是同一条 UPDATE 的两个字段，物理上不可能只改版本字。
        conn.execute(
            "UPDATE slots SET firmware_id=NULL, write_state=?, role='空闲' "
            "WHERE board_id=? AND slot_key=?",
            (WRITE_EMPTY, board_id, old_slot_key),
        )
        return {"old_slot_retained": 0, "gap": None}

    def replay_mounted(self, *, old_slot_retained, open_gap, slot_firmware_id, write_state):
        # 清旧口径：切成即清空，校验屏旧槽格不得仍记旧包现挂成功。
        # 若旧槽竟还挂着包，属于违例，而非「保旧挂账」。
        mounted = slot_firmware_id is not None
        return {
            "mounted": mounted,
            "authoritative": not mounted,
            "reason": "清旧口径：切成后旧槽应已写态回空并解挂"
            if not mounted else "违例：清旧口径下旧槽仍挂包且无缺口账可核",
        }


class KeepOldPolicy(RetentionPolicy):
    """保旧：切后允许旧包仍挂，但必须同事务落一条可核未清缺口。"""

    name = KEEP_OLD

    def apply(self, conn, *, board_id, old_slot_key, old_firmware_id, ts, receipt_id):
        if _FAULT_BEFORE_RETENTION.get():
            raise RetentionFault("注入：保旧缺口落账前故障")
        if old_firmware_id is None:
            # 旧槽本就空：无包可保，不制造缺口，写态保持空。
            return {"old_slot_retained": 0, "gap": None}
        # 旧槽保留挂包：写态显式标「挂账保留」，与普通空闲区分，杜绝被误读成已清空。
        conn.execute(
            "UPDATE slots SET write_state='挂账保留', role='空闲' "
            "WHERE board_id=? AND slot_key=?",
            (board_id, old_slot_key),
        )
        cur = conn.execute(
            """
            INSERT INTO retention_gaps
                (board_id, slot_key, firmware_id, receipt_id, state, opened_at)
            VALUES (?,?,?,?,?,?)
            """,
            (board_id, old_slot_key, old_firmware_id, receipt_id, GAP_OPEN, ts),
        )
        return {"old_slot_retained": 1, "gap_id": cur.lastrowid}

    def replay_mounted(self, *, old_slot_retained, open_gap, slot_firmware_id, write_state):
        # 保旧口径：挂包分两种，必须分清——
        #   挂账保留（切后旧包留存）：必须有「未关」缺口互证，有账可核才叫保旧；
        #   入槽暂存（从未切过、等激活的包，写态非「挂账保留」）：正常暂存，非旧包留存。
        mounted = slot_firmware_id is not None
        if write_state == "挂账保留":
            if mounted and old_slot_retained and open_gap is not None:
                return {
                    "mounted": True,
                    "authoritative": True,
                    "reason": "保旧口径：旧包仍挂且未清缺口可核，未关闭前不得按已清空处理",
                }
            return {
                "mounted": mounted,
                "authoritative": False,
                "reason": "违例：挂账保留态与未清缺口不能互证（有账无包/有包无账）",
            }
        if mounted:
            return {
                "mounted": True,
                "authoritative": True,
                "reason": "入槽暂存包（非切后旧包留存），无未清缺口，不按保旧账处理",
            }
        if open_gap is None:
            return {"mounted": False, "authoritative": True, "reason": "保旧口径：旧槽无挂包、无未清缺口"}
        return {
            "mounted": False,
            "authoritative": False,
            "reason": "违例：存在未清缺口但槽内已无包，有账无包",
        }


_POLICIES = {CLEAN_OLD: CleanOldPolicy(), KEEP_OLD: KeepOldPolicy()}


def active_policy() -> RetentionPolicy:
    """返回部署期写死的唯一生效策略。切槽路径只能用它。"""
    return _POLICIES[config.ACTIVE_RETENTION_POLICY]


def _get_board_slots(conn, board_id: int):
    board = conn.execute("SELECT * FROM boards WHERE id=?", (board_id,)).fetchone()
    if not board:
        raise SwitchError("板卡不存在")
    rows = conn.execute(
        "SELECT * FROM slots WHERE board_id=? ORDER BY slot_key", (board_id,)
    ).fetchall()
    slots = {r["slot_key"]: r for r in rows}
    if set(slots) != {"A", "B"}:
        raise SwitchError("板卡 A/B 双槽不完整，禁止切槽")
    return board, slots


def switch_slot(board_id: int, target_slot: str) -> dict[str, Any]:
    """切槽 + 旧槽清留同事务。返回切槽回执摘要。

    临界区持进程写锁；事务内先做全部校验与状态写，最后插回执再提交。
    任一步抛错 -> rollback，新槽绝不出现「现运行」，并以独立事务留一条回滚审计。
    """
    if target_slot not in ("A", "B"):
        raise SwitchError("目标槽只能是 A 或 B")
    policy = active_policy()
    with _WRITE_LOCK:
        conn = connect()
        init_schema(conn)
        try:
            board, slots = _get_board_slots(conn, board_id)
            cur_active = board["active_slot"]
            if cur_active == target_slot:
                raise SwitchError(f"目标槽 {target_slot} 已是现运行槽，无需切槽")
            new_slot, old_slot = slots[target_slot], slots[cur_active]
            # 写闪在途槽禁止参与切槽，避免与写闪写口交错。
            if new_slot["write_state"] == WRITE_FLASHING or old_slot["write_state"] == WRITE_FLASHING:
                raise SwitchError("存在写闪在途槽，切槽被拒")
            if new_slot["firmware_id"] is None:
                raise SwitchError("目标槽无固件包，不能切到空槽")
            # 板级清账检查：板上只要存在任一未关缺口（无论挂在哪个槽），说明上一轮
            # 保旧账未清，禁止再切造成双账；必须先关账。缺口可能挂在旧槽即本次目标槽上。
            open_gap = conn.execute(
                "SELECT * FROM retention_gaps WHERE board_id=? AND state=? LIMIT 1",
                (board_id, GAP_OPEN),
            ).fetchone()
            if open_gap is not None:
                raise SwitchError("板卡存在未关未清缺口，须先关账再切槽，禁止双账")

            ts = now_iso()
            old_fw = old_slot["firmware_id"]
            new_fw = new_slot["firmware_id"]

            # 1) 新槽转现运行（先占位插回执需要其 id，故先建回执草稿行再补清留）。
            receipt_cur = conn.execute(
                """
                INSERT INTO switch_receipts
                    (board_id, from_slot, to_slot, to_firmware_id, old_firmware_id,
                     retention_policy, old_slot_retained, outcome, at)
                VALUES (?,?,?,?,?,?,?,?,?)
                """,
                (board_id, cur_active, target_slot, new_fw, old_fw,
                 policy.name, 0, OUTCOME_COMMITTED, ts),
            )
            receipt_id = receipt_cur.lastrowid

            # 2) 角色与板现运行指针翻转（角色只是显示，权威在回执/缺口/写态）。
            conn.execute(
                "UPDATE slots SET role='空闲' WHERE board_id=? AND slot_key=?",
                (board_id, cur_active),
            )
            conn.execute(
                "UPDATE slots SET role='现运行', write_state=? WHERE board_id=? AND slot_key=?",
                (WRITE_OK, board_id, target_slot),
            )
            conn.execute("UPDATE boards SET active_slot=? WHERE id=?", (target_slot, board_id))
            conn.execute(
                "UPDATE boot_chain SET pending_slot=NULL, color='绿', fail_streak=0, updated_at=? "
                "WHERE board_id=?",
                (ts, board_id),
            )

            # 3) 旧槽清留——同事务、同一把锁，策略分叉只在此一调用。
            summary = policy.apply(
                conn,
                board_id=board_id,
                old_slot_key=cur_active,
                old_firmware_id=old_fw,
                ts=ts,
                receipt_id=receipt_id,
            )
            conn.execute(
                "UPDATE switch_receipts SET old_slot_retained=? WHERE id=?",
                (1 if summary.get("old_slot_retained") else 0, receipt_id),
            )

            conn.execute(
                "INSERT INTO events(kind, ref, detail, at) VALUES (?,?,?,?)",
                ("切槽", f"receipt-{receipt_id}",
                 f"{cur_active}->{target_slot} 清留={policy.name} "
                 f"旧槽{'保留挂账' if summary.get('old_slot_retained') else '未保留'}", ts),
            )
            conn.commit()
            return {
                "receipt_id": receipt_id,
                "board_id": board_id,
                "active_slot": target_slot,
                "retention_policy": policy.name,
                "old_slot_retained": bool(summary.get("old_slot_retained")),
                "gap_id": summary.get("gap_id"),
                "outcome": OUTCOME_COMMITTED,
                "at": ts,
            }
        except Exception:
            # 同事务回滚：板指针、角色、清留、回执草稿全部撤销，新槽不现运行。
            conn.rollback()
            _record_rollback_audit(board_id, target_slot, policy.name)
            raise
        finally:
            conn.close()


def _record_rollback_audit(board_id: int, target_slot: str, policy_name: str) -> None:
    """回滚审计用独立事务留痕；自身失败不得掩盖原始异常。"""
    audit = connect()
    try:
        ts = now_iso()
        audit.execute(
            """
            INSERT INTO switch_receipts
                (board_id, from_slot, to_slot, to_firmware_id, old_firmware_id,
                 retention_policy, old_slot_retained, outcome, at)
            VALUES (?,?,?,?,?,?,?,?,?)
            """,
            (board_id, "", target_slot, 0, None, policy_name, 0, OUTCOME_ROLLED_BACK, ts),
        )
        audit.execute(
            "INSERT INTO events(kind, ref, detail, at) VALUES (?,?,?,?)",
            ("切槽回滚", f"board-{board_id}", f"切向 {target_slot} 失败，同事务整体回滚", ts),
        )
        audit.commit()
    except Exception:
        audit.rollback()
    finally:
        audit.close()


def close_gap(board_id: int, slot_key: str, note: str = "现场清包关账") -> dict[str, Any]:
    """保旧缺口关闭：解挂旧包、写态回空、缺口置已关，同事务三账齐动。"""
    if active_policy().name != KEEP_OLD:
        raise SwitchError("清旧口径下不存在未清缺口，禁止关账操作")
    with _WRITE_LOCK:
        conn = connect()
        try:
            gap = conn.execute(
                "SELECT * FROM retention_gaps WHERE board_id=? AND slot_key=? AND state=?",
                (board_id, slot_key, GAP_OPEN),
            ).fetchone()
            if not gap:
                raise SwitchError("该槽没有未关缺口")
            ts = now_iso()
            conn.execute(
                "UPDATE retention_gaps SET state=?, closed_at=?, close_note=? WHERE id=?",
                (GAP_CLOSED, ts, note, gap["id"]),
            )
            # 关账即真正清包解挂，写态回空，三方仍互证。
            conn.execute(
                "UPDATE slots SET firmware_id=NULL, write_state=?, role='空闲' "
                "WHERE board_id=? AND slot_key=?",
                (WRITE_EMPTY, board_id, slot_key),
            )
            conn.execute(
                "INSERT INTO events(kind, ref, detail, at) VALUES (?,?,?,?)",
                ("缺口关账", f"gap-{gap['id']}", f"{slot_key} 清包解挂：{note}", ts),
            )
            conn.commit()
            return {"gap_id": gap["id"], "state": GAP_CLOSED, "closed_at": ts}
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()


def replay_old_slot(board_id: int) -> list[dict[str, Any]]:
    """读侧重放：对每块板的非现运行（旧）槽，给出「包是否仍挂」的可核判定。

    只依据持久记录（回执 + 未清缺口 + 槽写态），新开会话重放结果一致。
    """
    policy = active_policy()
    conn = connect()
    try:
        board = conn.execute("SELECT * FROM boards WHERE id=?", (board_id,)).fetchone()
        if not board:
            raise SwitchError("板卡不存在")
        active = board["active_slot"]
        out: list[dict[str, Any]] = []
        for slot_key in ("A", "B"):
            slot = conn.execute(
                "SELECT * FROM slots WHERE board_id=? AND slot_key=?", (board_id, slot_key)
            ).fetchone()
            open_gap = conn.execute(
                "SELECT * FROM retention_gaps WHERE board_id=? AND slot_key=? AND state=?",
                (board_id, slot_key, GAP_OPEN),
            ).fetchone()
            last_receipt = conn.execute(
                "SELECT * FROM switch_receipts WHERE board_id=? AND outcome=? "
                "ORDER BY id DESC LIMIT 1",
                (board_id, OUTCOME_COMMITTED),
            ).fetchone()
            is_old = slot_key != active
            retained = bool(last_receipt and last_receipt["old_slot_retained"]
                            and last_receipt["from_slot"] == slot_key)
            if not is_old:
                # 现运行槽：挂包即当前运行固件，天然权威，不套用旧槽清留裁决。
                verdict = {
                    "mounted": slot["firmware_id"] is not None,
                    "authoritative": True,
                    "reason": "现运行槽，挂包为当前运行固件，非旧槽清留范畴",
                }
            else:
                verdict = policy.replay_mounted(
                    old_slot_retained=retained,
                    open_gap=dict(open_gap) if open_gap else None,
                    slot_firmware_id=slot["firmware_id"],
                    write_state=slot["write_state"],
                )
            out.append({
                "board_id": board_id,
                "slot_key": slot_key,
                "is_old_slot": is_old,
                "role": slot["role"],
                "write_state": slot["write_state"],
                "firmware_id": slot["firmware_id"],
                "open_gap_id": open_gap["id"] if open_gap else None,
                "last_receipt_id": last_receipt["id"] if last_receipt else None,
                "retention_policy": policy.name,
                "mounted": verdict["mounted"],
                "authoritative": verdict["authoritative"],
                "verdict_reason": verdict["reason"],
            })
        return out
    finally:
        conn.close()


def probe(board_id: int) -> dict[str, Any]:
    """探活：启动色 + 未清缺口 + 清留证据互证联合裁决。

    保旧口径下，只要板上存在未关缺口，旧包不得被当成已清空，探活一律不放行；
    清留痕缺失或对不齐（挂账无缺口、有账无包、口径混站）同样冻结切走宣称——
    证据不齐宁可拦截，不得把「切走成功」放行为既成事实。清旧口径下不存在缺口。
    """
    conn = connect()
    try:
        chain = conn.execute(
            "SELECT * FROM boot_chain WHERE board_id=?", (board_id,)
        ).fetchone()
        if not chain:
            raise SwitchError("启动链不存在")
        open_gaps = conn.execute(
            "SELECT id, slot_key, firmware_id FROM retention_gaps WHERE board_id=? AND state=?",
            (board_id, GAP_OPEN),
        ).fetchall()
        blocked_by_gap = len(open_gaps) > 0
        color_ok = chain["color"] == "绿"
    finally:
        conn.close()
    # 清留证据互证：缺口行被静默抹掉时，挂账写态与回执仍在，对账必报违例，
    # 探活据此继续冻结切走宣称，直到钉账并关账结清。
    evidence = reconcile(board_id)
    evidence_ok = evidence["ok"]
    allowed = color_ok and not blocked_by_gap and evidence_ok
    if allowed:
        reason = "放行了"
    elif blocked_by_gap:
        reason = "未清缺口未关，旧包不得按已清空处理，探活拦截"
    elif not evidence_ok:
        reason = "清留证据对不齐（" + "；".join(evidence["violations"]) + "），冻结切走宣称，探活拦截"
    else:
        reason = f"启动色={chain['color']} 非绿，探活拦截"
    return {
        "board_id": board_id,
        "color": chain["color"],
        "open_gaps": [dict(g) for g in open_gaps],
        "evidence_ok": evidence_ok,
        "allowed": allowed,
        "reason": reason,
    }


def repin_missing_gaps(board_id: int) -> dict[str, Any]:
    """清留缺口臂的钉账：旧槽固件仍在挂而清留痕缺失时，按回执补钉未清缺口。

    只补钉、不回退：已切回执保持不动（成功条暂留），补钉后探活继续冻结切走宣称，
    直到现场关账清包。幂等：已有未关缺口的槽不重复钉（部分唯一索引 ux_gap_open_once
    数据库层兜底）；与切槽/写闪/关账共用同一把进程写锁，半截状态不得落库。
    """
    if active_policy().name != KEEP_OLD:
        raise SwitchError("清旧口径下不存在未清缺口，无需钉账")
    with _WRITE_LOCK:
        conn = connect()
        init_schema(conn)
        try:
            board = conn.execute("SELECT * FROM boards WHERE id=?", (board_id,)).fetchone()
            if not board:
                raise SwitchError("板卡不存在")
            active = board["active_slot"]
            last_receipt = conn.execute(
                "SELECT * FROM switch_receipts WHERE board_id=? AND outcome=? "
                "ORDER BY id DESC LIMIT 1",
                (board_id, OUTCOME_COMMITTED),
            ).fetchone()
            ts = now_iso()
            pinned: list[int] = []
            for slot_key in ("A", "B"):
                if slot_key == active:
                    continue
                slot = conn.execute(
                    "SELECT * FROM slots WHERE board_id=? AND slot_key=?",
                    (board_id, slot_key),
                ).fetchone()
                open_gap = conn.execute(
                    "SELECT id FROM retention_gaps WHERE board_id=? AND slot_key=? AND state=?",
                    (board_id, slot_key, GAP_OPEN),
                ).fetchone()
                if open_gap is not None:
                    continue  # 清留痕尚在，无需补钉
                # 缺痕判定：写态已挂账保留，或最近已切回执记载该槽旧包被保留且包仍在挂。
                retained = slot["write_state"] == "挂账保留" or (
                    last_receipt is not None
                    and last_receipt["old_slot_retained"]
                    and last_receipt["from_slot"] == slot_key
                )
                if not retained or slot["firmware_id"] is None:
                    continue  # 无包可钉（有账无包属对账违例，由对账报出，不伪造缺口）
                if last_receipt is None:
                    continue  # 无已切回执可归属，留给对账报违例
                # 补钉：写态归位「挂账保留」+ 同事务落未关缺口 + 事件留痕。
                conn.execute(
                    "UPDATE slots SET write_state='挂账保留', role='空闲' "
                    "WHERE board_id=? AND slot_key=?",
                    (board_id, slot_key),
                )
                cur = conn.execute(
                    """
                    INSERT INTO retention_gaps
                        (board_id, slot_key, firmware_id, receipt_id, state, opened_at)
                    VALUES (?,?,?,?,?,?)
                    """,
                    (board_id, slot_key, slot["firmware_id"], last_receipt["id"], GAP_OPEN, ts),
                )
                gap_id = cur.lastrowid
                conn.execute(
                    "INSERT INTO events(kind, ref, detail, at) VALUES (?,?,?,?)",
                    ("缺口钉账", f"gap-{gap_id}",
                     f"{slot_key} 清留痕缺失，按回执 #{last_receipt['id']} 补钉未清缺口，"
                     f"切走宣称冻结至关账", ts),
                )
                pinned.append(gap_id)
            conn.commit()
            return {
                "board_id": board_id,
                "pinned_gap_ids": pinned,
                "pinned": len(pinned),
                "at": ts,
            }
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()


def reconcile(board_id: int) -> dict[str, Any]:
    """互证对账：切槽写口(回执) × 旧槽写态 × 未清缺口，返回违例清单。

    清旧与保旧不得混站：违例即双账/有包无账/有账无包/回执与写态不符。
    """
    policy = active_policy()
    conn = connect()
    try:
        board = conn.execute("SELECT * FROM boards WHERE id=?", (board_id,)).fetchone()
        if not board:
            raise SwitchError("板卡不存在")
        violations: list[str] = []
        active = board["active_slot"]
        slots = {r["slot_key"]: r for r in conn.execute(
            "SELECT * FROM slots WHERE board_id=?", (board_id,)).fetchall()}

        # 现运行槽必须有包且写态完好；旧槽不得挂「现运行」角色。
        if slots[active]["firmware_id"] is None:
            violations.append(f"现运行槽 {active} 无固件包")
        for key, slot in slots.items():
            if key != active and slot["role"] == "现运行":
                violations.append(f"非现运行槽 {key} 仍挂现运行角色")

        receipts = conn.execute(
            "SELECT * FROM switch_receipts WHERE board_id=? AND outcome=? ORDER BY id",
            (board_id, OUTCOME_COMMITTED)).fetchall()
        gaps = conn.execute(
            "SELECT * FROM retention_gaps WHERE board_id=? ORDER BY id", (board_id,)).fetchall()

        # 口径混站检查：所有已切回执必须等于当前生效策略。
        for r in receipts:
            if r["retention_policy"] != policy.name:
                violations.append(
                    f"回执 {r['id']} 口径 {r['retention_policy']} 与生效口径 {policy.name} 混站")

        # 未清缺口与旧槽写态逐账互证。
        for g in gaps:
            slot = slots[g["slot_key"]]
            if g["state"] == GAP_OPEN:
                if slot["firmware_id"] != g["firmware_id"]:
                    violations.append(f"缺口 {g['id']} 挂包 {g['firmware_id']} 与槽内包 {slot['firmware_id']} 不符")
                if slot["write_state"] != "挂账保留":
                    violations.append(f"缺口 {g['id']} 未关但槽写态={slot['write_state']}，未显式挂账")
            else:  # 已关缺口对应的槽必须已解挂回空
                if slot["firmware_id"] is not None and slot["write_state"] == "挂账保留":
                    violations.append(f"缺口 {g['id']} 已关但槽仍挂账未解挂")

        # 保旧：每个「保留挂账」写态必须恰好对应一条未关缺口，反之亦然（不得双账）。
        retained_slots = [k for k, s in slots.items() if s["write_state"] == "挂账保留"]
        open_gap_slots = [g["slot_key"] for g in gaps if g["state"] == GAP_OPEN]
        if policy.name == KEEP_OLD and sorted(retained_slots) != sorted(open_gap_slots):
            violations.append(
                f"挂账槽 {retained_slots} 与未关缺口槽 {open_gap_slots} 不能一一互证，存在双账/漏账")
        if policy.name == CLEAN_OLD and (retained_slots or open_gap_slots):
            violations.append("清旧口径下不得出现挂账保留槽或未清缺口")

        # 保旧：每张记「保留挂账」的已切回执必须追得到缺口账（未关或已关），
        # 否则即「审计有切槽、清留痕为空」的静默抹痕，切走宣称不得成立。
        if policy.name == KEEP_OLD:
            gap_receipt_ids = {g["receipt_id"] for g in gaps}
            for r in receipts:
                if r["old_slot_retained"] and r["id"] not in gap_receipt_ids:
                    violations.append(
                        f"回执 {r['id']} 记保旧挂账但清留缺口账缺失，疑静默抹痕")

        # 清旧口径：每张已切回执的「来源旧槽」此刻必须已解挂回空。
        # 只核对真正当过旧槽的槽，不把切前的空闲入槽暂存误判为违例。
        if policy.name == CLEAN_OLD:
            for r in receipts:
                src = slots[r["from_slot"]]
                if src["firmware_id"] is not None or src["write_state"] != WRITE_EMPTY:
                    violations.append(
                        f"清旧口径下回执 {r['id']} 的旧槽 {r['from_slot']} 未清空："
                        f"包={src['firmware_id']} 写态={src['write_state']}")

        return {
            "board_id": board_id,
            "retention_policy": policy.name,
            "ok": not violations,
            "violations": violations,
        }
    finally:
        conn.close()
