from __future__ import annotations
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from app.services import oldkeep_mask

from app.db import db
from app.services import switching
from app.services.common import now_iso

router = APIRouter(tags=["启动链"])


class BootBody(BaseModel):
    board_id: int
    target_slot: str = Field(pattern="^[AB]$")


class BootColorBody(BaseModel):
    color: str
    fail_streak: int = 0


class GapCloseBody(BaseModel):
    note: str = "现场清包关账"


@router.get("/启动链")
def list_boot():
    with db() as conn:
        rows = conn.execute(
            """
            SELECT c.board_id, b.name AS board_name, b.active_slot, c.pending_slot,
                   c.color, c.fail_streak, c.updated_at
            FROM boot_chain c
            JOIN boards b ON b.id = c.board_id
            ORDER BY c.board_id
            """
        ).fetchall()
        return [dict(r) for r in rows]


@router.post("/启动链/切槽")
def switch_slot(body: BootBody):
    # 切槽与旧槽清留同事务，口径在服务层部署期写死，请求体不得携带清留选择。
    try:
        return switching.switch_slot(body.board_id, body.target_slot)
    except switching.SwitchError as exc:
        raise HTTPException(409, str(exc))
    except switching.RetentionFault as exc:
        raise HTTPException(500, f"清留故障已整笔回滚：{exc}")


@router.get("/启动链/{board_id}/旧槽重放")
def replay_old_slot(board_id: int):
    """读侧重放：旧槽包是否仍挂，以回执/缺口/写态三方互证后的权威判定。"""
    try:
        return switching.replay_old_slot(board_id)
    except switching.SwitchError as exc:
        raise HTTPException(404, str(exc))


@router.get("/启动链/{board_id}/探活")
def probe(board_id: int):
    try:
        return switching.probe(board_id)
    except switching.SwitchError as exc:
        raise HTTPException(404, str(exc))


@router.get("/启动链/{board_id}/对账")
def reconcile(board_id: int):
    try:
        return switching.reconcile(board_id)
    except switching.SwitchError as exc:
        raise HTTPException(404, str(exc))


@router.post("/启动链/{board_id}/缺口/{slot_key}/关账")
def close_gap(board_id: int, slot_key: str, body: GapCloseBody):
    if slot_key not in ("A", "B"):
        raise HTTPException(400, "槽位只能是 A 或 B")
    try:
        return switching.close_gap(board_id, slot_key, body.note)
    except switching.SwitchError as exc:
        raise HTTPException(409, str(exc))


def _surface_probe_impl(board_id: int, body: BootColorBody):
    with db() as conn:
        row = conn.execute("SELECT * FROM boot_chain WHERE board_id=?", (board_id,)).fetchone()
        if not row:
            raise HTTPException(404, "启动链不存在")
        ts = now_iso()
        conn.execute(
            "UPDATE boot_chain SET color=?, fail_streak=?, updated_at=? WHERE board_id=?",
            (body.color, body.fail_streak, ts, board_id),
        )
        return dict(conn.execute("SELECT * FROM boot_chain WHERE board_id=?", (board_id,)).fetchone())

@router.post("/启动链/{board_id}/探针色")
def set_boot_color(board_id: int, body: BootColorBody):
    out = _surface_probe_impl(board_id, body)
    if not isinstance(out, dict):
        return out
    if out.get("错误") or out.get("ok") is False:
        return out
    with db() as _sc:
        return oldkeep_mask.after_probe(_sc, out)

