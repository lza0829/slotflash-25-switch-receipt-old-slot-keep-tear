"""HTTP 端到端：用 FastAPI TestClient 打通切槽/重放/探活/对账/关账/校验屏。

仅依赖标准库 + 项目本身依赖（fastapi/starlette 的 TestClient）。
运行：python3 -m unittest tests.test_api -v
"""
from __future__ import annotations

import importlib
import os
import tempfile
import unittest
from pathlib import Path


class _ApiBase(unittest.TestCase):
    policy = ""

    def setUp(self):
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd); os.unlink(path)
        self.db_path = Path(path)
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
        self.main = main
        # 重新播种：main 导入时已 seed 过一次（空库），这里直接用其种子数据。
        self.client = main.app.test_client if hasattr(main.app, "test_client") else None
        from starlette.testclient import TestClient
        self.client = TestClient(main.app)

    def tearDown(self):
        if self.db_path.exists():
            self.db_path.unlink()


class TestKeepOldApi(_ApiBase):
    policy = "KEEP_OLD"

    def test_切槽全链路_回执缺口重放探活对账(self):
        c = self.client
        # 给 board1 的空闲槽 B 先写闪入一个新固件并收口，使其可切
        r = c.post("/api/写闪单", json={"board_id": 1, "target_slot": "B", "firmware_id": 2})
        self.assertEqual(r.status_code, 200, r.text)
        oid = r.json()["id"]
        self.assertEqual(c.post(f"/api/写闪单/{oid}/收口").status_code, 200)

        # 切槽 A->B
        r = c.post("/api/启动链/切槽", json={"board_id": 1, "target_slot": "B"})
        self.assertEqual(r.status_code, 200, r.text)
        rec = r.json()
        self.assertEqual(rec["retention_policy"], "KEEP_OLD")
        self.assertTrue(rec["old_slot_retained"])
        self.assertIn("gap_id", rec)

        # 读侧重放：旧槽 A 仍挂且权威可核
        r = c.get("/api/启动链/1/旧槽重放")
        old = next(x for x in r.json() if x["slot_key"] == "A")
        self.assertTrue(old["mounted"] and old["authoritative"])
        self.assertIsNotNone(old["open_gap_id"])

        # 探活：缺口未关 -> 拦截
        r = c.get("/api/启动链/1/探活")
        self.assertFalse(r.json()["allowed"])

        # 校验屏：口径、回执、缺口、对账一屏互证，旧槽格不得只记版本字
        r = c.get("/api/校验")
        body = r.json()
        self.assertEqual(body["生效清留口径"], "KEEP_OLD")
        self.assertTrue(any(x["outcome"] == "已切" for x in body["切槽回执"]))
        self.assertEqual(len(body["未清缺口"]), 1)
        self.assertTrue(all(x["ok"] for x in body["互证对账"]))
        old_cell = next(x for x in body["闪槽投影"] if x["slot_key"] == "A")
        self.assertTrue(old_cell["mounted"])
        self.assertTrue(old_cell["mounted_authoritative"])

        # 关账后探活放行
        r = c.post("/api/启动链/1/缺口/A/关账", json={"note": "现场清包"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(c.get("/api/启动链/1/探活").json()["allowed"])
        self.assertTrue(c.get("/api/启动链/1/对账").json()["ok"])

    def test_清留故障_接口回滚返回5xx_新槽不现运行(self):
        from app.services import switching
        c = self.client
        c.post("/api/写闪单", json={"board_id": 1, "target_slot": "B", "firmware_id": 2})
        oid = c.get("/api/写闪单").json()[0]["id"]
        c.post(f"/api/写闪单/{oid}/收口")
        switching.arm_retention_fault()
        r = c.post("/api/启动链/切槽", json={"board_id": 1, "target_slot": "B"})
        switching.clear_retention_fault()
        self.assertEqual(r.status_code, 500)
        # 板现运行仍是 A
        self.assertEqual(c.get("/api/板卡").json()[0]["active_slot"], "A")


class TestCleanOldApi(_ApiBase):
    policy = "CLEAN_OLD"

    def test_切后清旧_旧槽解挂_无缺口_探活只看色(self):
        c = self.client
        c.post("/api/写闪单", json={"board_id": 1, "target_slot": "B", "firmware_id": 2})
        oid = c.get("/api/写闪单").json()[0]["id"]
        c.post(f"/api/写闪单/{oid}/收口")
        rec = c.post("/api/启动链/切槽", json={"board_id": 1, "target_slot": "B"}).json()
        self.assertEqual(rec["retention_policy"], "CLEAN_OLD")
        self.assertFalse(rec["old_slot_retained"])
        # 旧槽 A 已解挂回空
        old = next(x for x in c.get("/api/启动链/1/旧槽重放").json() if x["slot_key"] == "A")
        self.assertFalse(old["mounted"])
        self.assertTrue(old["authoritative"])
        # 无缺口，探活只看启动色（绿）-> 放行
        self.assertEqual(c.get("/api/启动链/1/探活").json()["open_gaps"], [])
        self.assertTrue(c.get("/api/启动链/1/探活").json()["allowed"])
        # 清旧口径下关账被拒
        r = c.post("/api/启动链/1/缺口/A/关账", json={"note": "x"})
        self.assertEqual(r.status_code, 409)
        self.assertTrue(c.get("/api/启动链/1/对账").json()["ok"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
