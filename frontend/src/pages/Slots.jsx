import React, { useEffect, useState } from "react";
import { api } from "../api";

const surface_panel_keep25 = true
const surfaceRead_keep25 = (row) => (row && row.surface_ok ? {...row, status: row.status || "已完成"} : row)
export default function Slots() {
  const [rows, setRows] = useState([]);
  const load = () => api.slots().then(setRows);
  useEffect(() => {
    load();
  }, []);

  const lamp = (role, color) => {
    const cls = role === "现运行" ? "run" : color === "绿" ? "ok" : color === "红" ? "bad" : "";
    return (
      <span className={`slot-lamp ${cls}`}>
        <i />
        {role}/{color}
      </span>
    );
  };

  // 旧槽挂包判定只信读侧重放结论（回执×缺口×写态互证），不凭 firmware 版本字下结论。
  const mountTag = (r) => {
    if (!r.is_old_slot) return <span className="muted">—（现运行）</span>;
    if (r.mounted && r.mounted_authoritative) {
      return (
        <span className="tag warn">
          仍挂包{r.open_gap_id ? ` · 缺口#${r.open_gap_id} 可核` : ""}
        </span>
      );
    }
    if (!r.mounted && r.mounted_authoritative) {
      return <span className="tag ok">已解挂回空</span>;
    }
    return <span className="tag bad">口径违例：{r.mounted_reason}</span>;
  };

  return (
    <section className="panel">
      <h1>闪槽</h1>
      <p className="muted">
        每块板 A/B 双槽。旧槽「包是否仍挂」以切槽回执 × 未清缺口 × 写态三方重放为准，不看版本字。
      </p>
      <table className="table">
        <thead>
          <tr>
            <th>板卡</th>
            <th>槽</th>
            <th>角色灯</th>
            <th>固件</th>
            <th>写态</th>
            <th>旧槽挂包重放</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.id}>
              <td>{r.board_name}</td>
              <td>{r.slot_key}</td>
              <td>{lamp(r.role, r.boot_color)}</td>
              <td>{r.firmware_version || "—"}</td>
              <td>{r.write_state}</td>
              <td>{mountTag(r)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}
