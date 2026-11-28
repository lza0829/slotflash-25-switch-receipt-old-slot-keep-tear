from __future__ import annotations
from fastapi import APIRouter
from app.db import db
from app.services import switching
from app.services import oldkeep_mask
from app.services import oldkeep_mask_panel
from app.services import oldkeep_mask_ledger

router = APIRouter(tags=["校验屏"])


def _surface_align_impl():
    with db() as conn:
        slots = conn.execute(
            """
            SELECT s.board_id, b.name AS board_name, s.slot_key, s.role, s.write_state,
                   s.boot_color, b.active_slot, s.firmware_id
            FROM slots s JOIN boards b ON b.id=s.board_id
            ORDER BY s.board_id, s.slot_key
            """
        ).fetchall()
        boots = conn.execute(
            "SELECT board_id, color, fail_streak, pending_slot FROM boot_chain"
        ).fetchall()
        orders = conn.execute(
            "SELECT id, board_id, target_slot, status FROM flash_orders ORDER BY id DESC LIMIT 20"
        ).fetchall()
        gaps = conn.execute(
            """
            SELECT g.id, g.board_id, g.slot_key, g.firmware_id, g.receipt_id, g.state,
                   g.opened_at, g.closed_at, f.version AS firmware_version
            FROM retention_gaps g
            LEFT JOIN firmwares f ON f.id = g.firmware_id
            ORDER BY g.id
            """
        ).fetchall()
        receipts = conn.execute(
            "SELECT id, board_id, from_slot, to_slot, retention_policy, old_slot_retained, outcome, at "
            "FROM switch_receipts ORDER BY id DESC LIMIT 20"
        ).fetchall()
        policy = conn.execute("SELECT mode, hold_sec FROM rollback_policy WHERE id=1").fetchone()
        board_ids = [r[0] for r in conn.execute(
            "SELECT DISTINCT board_id FROM slots ORDER BY board_id").fetchall()]

    # 旧槽挂包重放 + 三方互证对账：校验屏旧槽格不得只凭版本字记「现挂成功」。
    slot_verdicts = {}
    for bid in board_ids:
        for item in switching.replay_old_slot(bid):
            slot_verdicts[(bid, item["slot_key"])] = item
    reconciliations = [switching.reconcile(bid) for bid in board_ids]
    probes = [switching.probe(bid) for bid in board_ids]

    slot_projection = []
    for r in slots:
        d = dict(r)
        v = slot_verdicts.get((r["board_id"], r["slot_key"]))
        d["mounted"] = v["mounted"] if v else False
        d["mounted_authoritative"] = v["authoritative"] if v else False
        d["mounted_reason"] = v["verdict_reason"] if v else ""
        d["open_gap_id"] = v["open_gap_id"] if v else None
        slot_projection.append(d)

    return {
        "生效清留口径": switching.active_policy().name,
        "闪槽投影": slot_projection,
        "启动链投影": [dict(r) for r in boots],
        "写闪近单": [dict(r) for r in orders],
        "未清缺口": [dict(r) for r in gaps],
        "切槽回执": [dict(r) for r in receipts],
        "探活裁决": probes,
        "互证对账": reconciliations,
        "回退拨": dict(policy) if policy else {},
    }

@router.get("/校验")
def align_snapshot():
    out = _surface_align_impl()
    with db() as _sc:
        return oldkeep_mask_panel.panel_align_overlay(oldkeep_mask.overlay_overview(out, _sc), _sc)

