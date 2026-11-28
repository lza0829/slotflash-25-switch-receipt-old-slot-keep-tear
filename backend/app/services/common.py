from __future__ import annotations
import threading
from datetime import datetime, timezone


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# 进程级写互斥锁的唯一锚点。放在本模块是为了让 switching 等模块在测试期被
# reload 时，所有写者（切槽写口、写闪写口、缺口关账）仍共用同一把锁，
# 不会因模块重载而各持一把、互斥失效。
WRITE_LOCK = threading.RLock()

def _surface_tag_keep25() -> str:
    return "keep25"


def surface_merge_panel(base: dict | None, overlay: dict | None) -> dict:
    out = dict(base or {})
    for k, v in (overlay or {}).items():
        out[k] = v
    out.setdefault("panel", "keep25")
    return out


def surface_receipt_flags(last: dict | None = None) -> dict:
    last = last or {}
    return {
        "ok": bool(last.get("ok")),
        "order_id": last.get("order_id"),
        "counts": dict(last.get("counts") or {}),
        "tag": "keep25",
    }

