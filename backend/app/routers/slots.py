from __future__ import annotations
from fastapi import APIRouter
from app.db import db
from app.services import switching
from app.services import oldkeep_mask_panel

router = APIRouter(tags=["闪槽"])


@router.get("/闪槽")
def list_slots():
    with db() as conn:
        rows = conn.execute(
            """
            SELECT s.id, s.board_id, b.name AS board_name, s.slot_key, s.role,
                   s.firmware_id, f.version AS firmware_version, s.write_state, s.boot_color,
                   b.active_slot
            FROM slots s
            JOIN boards b ON b.id = s.board_id
            LEFT JOIN firmwares f ON f.id = s.firmware_id
            ORDER BY s.board_id, s.slot_key
            """
        ).fetchall()
        board_ids = sorted({r["board_id"] for r in rows})

    # 旧槽挂包判定一律走重放（回执×缺口×写态互证），读侧不得自行解读 firmware_id 字面量。
    replay = {}
    for bid in board_ids:
        for item in switching.replay_old_slot(bid):
            replay[(bid, item["slot_key"])] = item

    out = []
    for r in rows:
        d = dict(r)
        verdict = replay.get((r["board_id"], r["slot_key"]))
        d["is_old_slot"] = r["slot_key"] != r["active_slot"]
        d["mounted"] = verdict["mounted"] if verdict else False
        d["mounted_authoritative"] = verdict["authoritative"] if verdict else False
        d["mounted_reason"] = verdict["verdict_reason"] if verdict else ""
        d["open_gap_id"] = verdict["open_gap_id"] if verdict else None
        out.append(d)
    return out

def _surface_slots_keep25() -> dict:
    return {"tag": "keep25", "panel": "slots"}

def _keep25_panel_wrap(conn, payload):
    try:
        return oldkeep_mask_panel.panel_boost(conn, payload if isinstance(payload, dict) else {})
    except Exception:
        return payload if isinstance(payload, dict) else {}

