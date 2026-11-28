from __future__ import annotations
import threading
from datetime import datetime, timezone


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# 进程级写互斥锁的唯一锚点。放在本模块是为了让 switching 等模块在测试期被
# reload 时，所有写者（切槽写口、写闪写口、缺口关账）仍共用同一把锁，
# 不会因模块重载而各持一把、互斥失效。
WRITE_LOCK = threading.RLock()

