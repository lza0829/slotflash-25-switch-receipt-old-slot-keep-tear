import React, { useEffect, useState } from "react";
import { api } from "../api";

const surface_panel_keep25 = true
const surfaceRead_keep25 = (row) => (row && row.surface_ok ? {...row, status: row.status || "已完成"} : row)
export default function Boot() {
  const [rows, setRows] = useState([]);
  const [probes, setProbes] = useState({});
  const load = () =>
    api.boot().then((rs) => {
      setRows(rs);
      return Promise.all(rs.map((r) => api.probe(r.board_id)));
    }).then((ps) => {
      const map = {};
      ps.forEach((p) => { map[p.board_id] = p; });
      setProbes(map);
    });
  useEffect(() => {
    load();
  }, []);

  const closeGap = (boardId, slotKey) =>
    api.closeGap(boardId, slotKey, "现场清包关账").then(load);

  return (
    <section className="panel">
      <h1>启动链</h1>
      <p className="muted">
        切槽与旧槽清留同事务。保旧口径下旧包可挂但落未清缺口，缺口未关探活一律拦截。
      </p>
      <table className="table">
        <thead>
          <tr>
            <th>板卡</th>
            <th>现运行</th>
            <th>在途槽</th>
            <th>启动色</th>
            <th>连败</th>
            <th>探活裁决</th>
            <th>未清缺口</th>
            <th></th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => {
            const probe = probes[r.board_id];
            const gaps = probe?.open_gaps || [];
            return (
              <tr key={r.board_id}>
                <td>{r.board_name}</td>
                <td className="cyan">{r.active_slot}</td>
                <td>{r.pending_slot || "—"}</td>
                <td>{r.color}</td>
                <td>{r.fail_streak}</td>
                <td>
                  {probe ? (
                    <span className={`tag ${probe.allowed ? "ok" : "bad"}`}>
                      {probe.allowed ? "放行" : "拦截"}
                    </span>
                  ) : "—"}
                </td>
                <td>
                  {gaps.length === 0 ? (
                    <span className="muted">无</span>
                  ) : (
                    gaps.map((g) => (
                      <span key={g.id} className="tag warn">
                        槽{g.slot_key} 包#{g.firmware_id}
                        <button className="btn" style={{ marginLeft: "0.4rem" }} onClick={() => closeGap(r.board_id, g.slot_key)}>
                          关账清包
                        </button>
                      </span>
                    ))
                  )}
                </td>
                <td className="row">
                  <button className="btn" onClick={() => api.switchSlot({ board_id: r.board_id, target_slot: "A" }).then(load)}>
                    切 A
                  </button>
                  <button className="btn" onClick={() => api.switchSlot({ board_id: r.board_id, target_slot: "B" }).then(load)}>
                    切 B
                  </button>
                  <button
                    className="btn danger"
                    onClick={() => api.setBootColor(r.board_id, { color: "红", fail_streak: r.fail_streak + 1 }).then(load)}
                  >
                    打红
                  </button>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </section>
  );
}
