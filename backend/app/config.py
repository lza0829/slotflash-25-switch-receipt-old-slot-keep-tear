from __future__ import annotations
import os
from pathlib import Path

PROJECT_NAME = "槽闪"
DB_PATH = Path(os.environ.get("SLOTFLASH_DB", str(Path(__file__).resolve().parents[2] / "data" / "slotflash.db")))
DB_PATH.parent.mkdir(parents=True, exist_ok=True)

# 旧槽清留口径：全系统只贯彻一种做法，切槽路上不再询问现场。
#   保旧 KEEP_OLD —— 切后允许旧包仍挂，但必须同步落一条「未清缺口」可核账；
#                    探活在缺口关闭前不得把旧包当已清空。【全局唯一启用】
#   清旧 CLEAN_OLD —— 切槽成功即同事务清空旧槽写态并解挂；清旧失败整笔回滚，
#                    新槽不得现运行。仅作为另一套实现由测试钉死，运行期不启用。
# 该常量为部署期写死的单一事实源，不接受请求级覆盖；两套实现共存于同一策略接口，
# 但任一进程/库只允许 ACTIVE_RETENTION_POLICY 这一种做法在切槽路径生效。
ACTIVE_RETENTION_POLICY = os.environ.get("SLOTFLASH_RETENTION", "KEEP_OLD").upper()
assert ACTIVE_RETENTION_POLICY in {"KEEP_OLD", "CLEAN_OLD"}, "旧槽清留口径只能是 KEEP_OLD 或 CLEAN_OLD"

# SQLite 落盘同步级别。生产默认 FULL（每次提交 fsync，安全优先）；
# 在 fsync 极慢的挂载点（容器/测试）可用 SLOTFLASH_SYNC=OFF 提速，风险由部署方承担。
SYNC_MODE = os.environ.get("SLOTFLASH_SYNC", "FULL").upper()
