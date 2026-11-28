"""清留缺口臂夹具 + 假切走成功面具层拆除回归。

夹具「切槽已绿、旧槽固件无清留痕」：本系统认领 **清留缺口臂**——
切槽成功条暂留（不退回切槽绿），但必须 **冻结切走宣称** 并 **点亮清留缺口**；
与清留证据臂「缺任一侧即退回切槽绿」结论相反，在此钉死本臂结论，两臂不得混站。

排查顺序对应：切槽绿旧槽固件仍在 / 静默抹掉无痕 / 审计有切槽清留空 /
旁读改清留痕后列回挂 / 切槽与清旧交错（交错互斥由 test_switching 并发用例钉死）。
"""
from __future__ import annotations

import importlib
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path


def _fresh_db() -> Path:
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    os.unlink(path)
    return Path(path)


class _ServiceBase(unittest.TestCase):
    policy = "KEEP_OLD"

    def setUp(self):
        self.db_path = _fresh_db()
        os.environ["SLOTFLASH_DB"] = str(self.db_path)
        os.environ["SLOTFLASH_RETENTION"] = self.policy
        os.environ["SLOTFLASH_SYNC"] = "OFF"
        import app.config as config
        self.config = importlib.reload(config)
        from app.services import switching
        self.switching = switching
        self._seed()

    def tearDown(self):
        self.switching.clear_retention_fault()
        if self.db_path.exists():
            self.db_path.unlink()

    def _conn(self):
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _seed(self):
        sw = self.switching
        conn = sw.connect()
        sw.init_schema(conn)
        ts = "2026-11-28T00:00:00Z"
        conn.execute("INSERT INTO firmwares(name,version,digest,verify_state,size_kb,ready_at) "
                     "VALUES ('fw','1.0','d1','已校验',100,?)", (ts,))
        conn.execute("INSERT INTO firmwares(name,version,digest,verify_state,size_kb,ready_at) "
                     "VALUES ('fw','2.0','d2','已校验',100,?)", (ts,))
        conn.execute("INSERT INTO boards(id,name,active_slot,watchdog_sec) VALUES (1,'edge-1','A',30)")
        conn.execute("INSERT INTO slots(board_id,slot_key,role,firmware_id,write_state,boot_color) "
                     "VALUES (1,'A','现运行',1,'完好','绿')")
        conn.execute("INSERT INTO slots(board_id,slot_key,role,firmware_id,write_state,boot_color) "
                     "VALUES (1,'B','空闲',2,'空','灰')")
        conn.execute("INSERT INTO boot_chain(board_id,pending_slot,color,fail_streak,updated_at) "
                     "VALUES (1,NULL,'绿',0,?)", (ts,))
        conn.execute("INSERT INTO rollback_policy(id,mode,hold_sec) VALUES (1,'失败硬退',20)")
        conn.commit()
        conn.close()

    def _slot(self, key):
        conn = self._conn()
        row = conn.execute("SELECT * FROM slots WHERE board_id=1 AND slot_key=?", (key,)).fetchone()
        conn.close()
        return dict(row)

    def _gaps(self):
        conn = self._conn()
        rows = conn.execute("SELECT * FROM retention_gaps WHERE board_id=1 ORDER BY id").fetchall()
        conn.close()
        return [dict(r) for r in rows]

    def _committed(self):
        conn = self._conn()
        rows = conn.execute(
            "SELECT * FROM switch_receipts WHERE board_id=1 AND outcome='已切' ORDER BY id").fetchall()
        conn.close()
        return [dict(r) for r in rows]

    def _rollback_audits(self):
        conn = self._conn()
        rows = conn.execute(
            "SELECT * FROM switch_receipts WHERE board_id=1 AND outcome='已回滚' ORDER BY id").fetchall()
        conn.close()
        return [dict(r) for r in rows]

    def _wipe_gap_trace(self):
        """模拟面具层静默抹痕：缺口账整行消失，旧槽包与挂账写态原样。"""
        conn = self._conn()
        conn.execute("DELETE FROM retention_gaps WHERE board_id=1")
        conn.commit()
        conn.close()


class TestGapArmFixture(_ServiceBase):
    """夹具「切槽已绿、旧槽固件无清留痕」在清留缺口臂下的唯一合法结论。"""

    def test_夹具_成功条暂留_冻切走宣称_点亮清留缺口(self):
        sw = self.switching
        rec = sw.switch_slot(1, "B")
        self.assertEqual(rec["outcome"], "已切")
        self.assertTrue(rec["old_slot_retained"])
        self._wipe_gap_trace()  # 切槽已绿、旧槽固件仍在、清留痕被抹

        # 1) 成功条暂留：已切回执不退回、不补回滚审计（与证据臂结论相反）
        self.assertEqual(len(self._committed()), 1)
        self.assertEqual(self._rollback_audits(), [])

        # 2) 冻切走宣称：探活拦截，且原因是清留证据对不齐而非启动色
        verdict = sw.probe(1)
        self.assertFalse(verdict["allowed"])
        self.assertFalse(verdict["evidence_ok"])
        self.assertIn("冻结切走宣称", verdict["reason"])
        # 对账必须报「静默抹痕」违例（审计有切槽、清留空）
        rec_check = sw.reconcile(1)
        self.assertFalse(rec_check["ok"])
        self.assertTrue(any("缺口账缺失" in v for v in rec_check["violations"]))

        # 3) 旧槽作废投影不得记成已作废：缺痕时只能判违例，不得判已解挂
        replay = {x["slot_key"]: x for x in sw.replay_old_slot(1)}
        self.assertTrue(replay["A"]["mounted"])
        self.assertFalse(replay["A"]["authoritative"])
        self.assertNotIn("已解挂", replay["A"]["verdict_reason"])

        # 4) 点亮清留缺口：钉账补出未关缺口，旧槽仍挂但可核
        pinned = sw.repin_missing_gaps(1)
        self.assertEqual(pinned["pinned"], 1)
        gaps = self._gaps()
        self.assertEqual(len(gaps), 1)
        self.assertEqual(gaps[0]["state"], "未关")
        self.assertEqual(gaps[0]["firmware_id"], 1)
        self.assertEqual(gaps[0]["receipt_id"], rec["receipt_id"])
        self.assertEqual(self._slot("A")["write_state"], "挂账保留")
        # 钉账后三方互证恢复，但缺口未结清前切走宣称仍冻结
        self.assertTrue(sw.reconcile(1)["ok"], sw.reconcile(1))
        replay = {x["slot_key"]: x for x in sw.replay_old_slot(1)}
        self.assertTrue(replay["A"]["mounted"] and replay["A"]["authoritative"])
        self.assertIn("未清缺口可核", replay["A"]["verdict_reason"])
        self.assertFalse(sw.probe(1)["allowed"])
        # 成功条始终暂留，未因缺痕被退回
        self.assertEqual(len(self._committed()), 1)
        self.assertEqual(self._rollback_audits(), [])

        # 5) 缺口结清后才允许投影「已解挂回空」并放行探活
        sw.close_gap(1, "A")
        replay = {x["slot_key"]: x for x in sw.replay_old_slot(1)}
        self.assertFalse(replay["A"]["mounted"])
        self.assertTrue(replay["A"]["authoritative"])
        self.assertTrue(sw.probe(1)["allowed"])
        self.assertTrue(sw.reconcile(1)["ok"])

    def test_钉账幂等_无回执无包不钉(self):
        sw = self.switching
        # 从未切槽：无回执无挂账，钉账是空操作
        self.assertEqual(sw.repin_missing_gaps(1)["pinned"], 0)
        sw.switch_slot(1, "B")
        # 清留痕完好：无需补钉
        self.assertEqual(sw.repin_missing_gaps(1)["pinned"], 0)
        self._wipe_gap_trace()
        self.assertEqual(sw.repin_missing_gaps(1)["pinned"], 1)
        # 已有未关缺口：重复钉账不再产生双账（数据库部分唯一索引兜底）
        self.assertEqual(sw.repin_missing_gaps(1)["pinned"], 0)
        self.assertEqual(len([g for g in self._gaps() if g["state"] == "未关"]), 1)

    def test_切槽同事务_清留痕不可能缺_正常路径无需钉账(self):
        sw = self.switching
        sw.switch_slot(1, "B")
        # 切槽绿、旧槽固件仍在、清留痕同事务落账：三方互证直接成立
        self.assertTrue(sw.reconcile(1)["ok"], sw.reconcile(1))
        replay = {x["slot_key"]: x for x in sw.replay_old_slot(1)}
        self.assertTrue(replay["A"]["mounted"] and replay["A"]["authoritative"])
        self.assertFalse(sw.probe(1)["allowed"])  # 缺口未关，切走宣称冻结
        self.assertEqual(sw.repin_missing_gaps(1)["pinned"], 0)


class _ApiBase(unittest.TestCase):
    policy = "KEEP_OLD"

    def setUp(self):
        self.db_path = _fresh_db()
        os.environ["SLOTFLASH_DB"] = str(self.db_path)
        os.environ["SLOTFLASH_RETENTION"] = self.policy
        os.environ["SLOTFLASH_SYNC"] = "OFF"
        import app.config as config
        import app.db as db
        # 先 reload config/db 再碰 app.main：main 导入即播种，必须读到本用例的临时库，
        # 且不能复用其它用例遗留的 _SCHEMA_READY 标记而跳过建表。
        importlib.reload(config)
        importlib.reload(db)
        import app.main as main
        importlib.reload(main)
        from starlette.testclient import TestClient
        self.client = TestClient(main.app)

    def tearDown(self):
        if self.db_path.exists():
            self.db_path.unlink()

    def _table(self, name):
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        rows = [dict(r) for r in conn.execute(f"SELECT * FROM {name}").fetchall()]
        conn.close()
        return rows

    def _flash_and_switch(self):
        c = self.client
        r = c.post("/api/写闪单", json={"board_id": 1, "target_slot": "B", "firmware_id": 2})
        self.assertEqual(r.status_code, 200, r.text)
        oid = r.json()["id"]
        self.assertEqual(c.post(f"/api/写闪单/{oid}/收口").status_code, 200)
        r = c.post("/api/启动链/切槽", json={"board_id": 1, "target_slot": "B"})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()


class TestMaskRemovedApi(_ApiBase):
    """假切走成功面具层拆除后，四个面只呈现三方互证的真实记录。"""

    def test_写闪口不再伪造切走成功_不留面具痕(self):
        c = self.client
        r = c.post("/api/写闪单", json={"board_id": 1, "target_slot": "B", "firmware_id": 2})
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        # 响应即真实单据：无覆层字段、无伪造回执
        for k in ("surface_ok", "panel_keep25", "ledger", "回执"):
            self.assertNotIn(k, body)
        self.assertEqual(body["status"], "写闪中")
        self.assertEqual(body["note"], "底座占位写闪")
        oid = body["id"]
        r = c.post(f"/api/写闪单/{oid}/收口")
        self.assertEqual(r.status_code, 200, r.text)
        # 收口后不得被改成「切走成功」——写闪与切走是两笔事
        order = self._table("flash_orders")[0]
        self.assertEqual(order["status"], "已完成")
        self.assertNotIn("切走成功", order["note"] or "")
        # 设置表不得落任何面具键
        self.assertEqual(self._table("settings"),
                         [{"key": "verify_digest_required", "value": "1"}])
        # 事务外不得改槽：旧槽 A 原样挂着运行包
        slot_a = next(s for s in self._table("slots") if s["slot_key"] == "A")
        self.assertEqual(slot_a["firmware_id"], 1)
        self.assertEqual(slot_a["write_state"], "完好")

    def test_探针色不再旁改清留痕(self):
        c = self.client
        self._flash_and_switch()
        before = {t: self._table(t)
                  for t in ("slots", "retention_gaps", "switch_receipts", "flash_orders", "settings")}
        r = c.post("/api/启动链/1/探针色", json={"color": "红", "fail_streak": 1})
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        self.assertEqual(body["color"], "红")
        self.assertNotIn("surface_ok", body)
        after = {t: self._table(t)
                 for t in ("slots", "retention_gaps", "switch_receipts", "flash_orders", "settings")}
        self.assertEqual(before, after)  # 旁读/旁写口一律不得改清留证据

    def test_校验屏无覆层_旧槽格与重放旁读一致(self):
        c = self.client
        rec = self._flash_and_switch()
        r = c.get("/api/校验")
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        # 无覆层残留字段
        for k in ("surface_ok", "panel_keep25", "counts", "align"):
            self.assertNotIn(k, body)
        self.assertEqual(body["生效清留口径"], "KEEP_OLD")
        # 旧槽格不空：与读侧重放、闪槽旧槽列、事件旁读同屏可核
        old_cell = next(x for x in body["闪槽投影"] if x["slot_key"] == "A")
        self.assertTrue(old_cell["mounted"] and old_cell["mounted_authoritative"])
        self.assertEqual(old_cell["open_gap_id"], rec["gap_id"])
        replay = {x["slot_key"]: x for x in c.get("/api/启动链/1/旧槽重放").json()}
        self.assertEqual(old_cell["mounted"], replay["A"]["mounted"])
        self.assertEqual(old_cell["mounted_authoritative"], replay["A"]["authoritative"])
        slots_col = {x["slot_key"]: x for x in c.get("/api/闪槽").json() if x["board_id"] == 1}
        self.assertEqual(slots_col["A"]["mounted"], old_cell["mounted"])
        self.assertEqual(slots_col["A"]["open_gap_id"], old_cell["open_gap_id"])
        # 未清缺口一屏点亮
        self.assertEqual(len(body["未清缺口"]), 1)
        self.assertEqual(body["未清缺口"][0]["state"], "未关")
        # 探活裁决冻结切走宣称
        probe = next(x for x in body["探活裁决"] if x["board_id"] == 1)
        self.assertFalse(probe["allowed"])

    def test_事件旁读与回执缺口互证_无切走成功伪迹(self):
        c = self.client
        rec = self._flash_and_switch()
        events = c.get("/api/事件").json()
        switch_events = [e for e in events if e["kind"] == "切槽"]
        self.assertEqual(len(switch_events), 1)
        self.assertIn("保留挂账", switch_events[0]["detail"])
        self.assertEqual(switch_events[0]["ref"], f"receipt-{rec['receipt_id']}")
        # 事件流与单据里都不存在「切走成功」字样
        self.assertFalse(any("切走成功" in e["detail"] for e in events))
        self.assertFalse(any("切走成功" in (o["note"] or "") for o in self._table("flash_orders")))

    def test_读侧端点不写日记_旁读不改清留痕(self):
        c = self.client
        self._flash_and_switch()
        tables = ("slots", "retention_gaps", "switch_receipts", "flash_orders",
                  "settings", "events", "boot_chain", "boards")
        before = {t: self._table(t) for t in tables}
        for url in ("/api/校验", "/api/闪槽", "/api/事件", "/api/板规",
                    "/api/启动链/1/探活", "/api/启动链/1/对账", "/api/启动链/1/旧槽重放"):
            r = c.get(url)
            self.assertEqual(r.status_code, 200, f"{url}: {r.text}")
        after = {t: self._table(t) for t in tables}
        self.assertEqual(before, after)

    def test_钉账写口_缺痕补钉后全链路收敛(self):
        c = self.client
        rec = self._flash_and_switch()
        # 静默抹掉清留痕（模拟面具期遗留现场）
        conn = sqlite3.connect(self.db_path)
        conn.execute("DELETE FROM retention_gaps WHERE board_id=1")
        conn.commit()
        conn.close()
        # 探活冻结、对账报抹痕
        self.assertFalse(c.get("/api/启动链/1/探活").json()["allowed"])
        self.assertFalse(c.get("/api/启动链/1/对账").json()["ok"])
        # 钉账点亮缺口，已切回执不动
        r = c.post("/api/启动链/1/缺口/钉账")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["pinned"], 1)
        self.assertTrue(c.get("/api/启动链/1/对账").json()["ok"])
        self.assertFalse(c.get("/api/启动链/1/探活").json()["allowed"])  # 未关账仍冻结
        receipts = self._table("switch_receipts")
        self.assertEqual([x["outcome"] for x in receipts], ["已切"])
        # 关账结清后放行
        self.assertEqual(c.post("/api/启动链/1/缺口/A/关账", json={"note": "现场清包"}).status_code, 200)
        self.assertTrue(c.get("/api/启动链/1/探活").json()["allowed"])
        self.assertTrue(c.get("/api/启动链/1/对账").json()["ok"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
