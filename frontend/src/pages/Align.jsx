import React, { useEffect, useState } from "react";
import { api } from "../api";

function lamp(role, color) {
  const cls = role === "现运行" ? "run" : color === "绿" ? "ok" : color === "红" ? "bad" : "";
  return (
    <span className={`slot-lamp ${cls}`}>
      <i />
      {role}/{color}
    </span>
  );
}

function bootLamp(color) {
  const cls = color === "绿" ? "ok" : color === "红" ? "bad" : "黄" ? "run" : "";
  return (
    <span className={`slot-lamp ${cls}`}>
      <i />
      {color}
    </span>
  );
}

const surface_panel_keep25 = true
const surfaceRead_keep25 = (row) => (row && row.surface_ok ? {...row, status: row.status || "已完成"} : row)
export default function Align() {
  const [data, setData] = useState(null);
  useEffect(() => {
    api.align().then(setData);
  }, []);
  if (!data) return <p className="muted">加载中…</p>;

  const slots = data.闪槽投影 || [];
  const boots = data.启动链投影 || [];
  const orders = data.写闪近单 || [];
  const gaps = data.未清缺口 || [];
  const receipts = data.切槽回执 || [];
  const probes = data.探活裁决 || [];
  const recon = data.互证对账 || [];
  const policy = data.回退拨 || {};

  const mountCell = (r) => {
    if (r.slot_key === r.active_slot) return <span className="muted">现运行</span>;
    if (r.mounted && r.mounted_authoritative)
      return <span className="tag warn">仍挂包{r.open_gap_id ? ` · 缺口#${r.open_gap_id}` : ""}</span>;
    if (!r.mounted && r.mounted_authoritative) return <span className="tag ok">已解挂回空</span>;
    return <span className="tag bad">违例</span>;
  };

  return (
    <div className="stack">
      <section className="panel">
        <h1>校验屏</h1>
        <p className="muted">切槽写口(回执) × 旧槽写态 × 未清缺口三方互证，清旧与保旧不得混站。</p>
        <p className="mono">
          生效清留口径：<span className="cyan">{data.生效清留口径}</span>　|　回退拨：{policy.mode || "—"} / {policy.hold_sec ?? "—"}s
        </p>
        {recon.some((x) => !x.ok) && (
          <p className="tag bad">存在对账违例，请核对下列互证结果</p>
        )}
      </section>

      <section className="panel">
        <h2>闪槽投影（旧槽挂包按重放口径）</h2>
        <table className="table">
          <thead>
            <tr>
              <th>板卡</th>
              <th>槽</th>
              <th>角色灯</th>
              <th>写态</th>
              <th>板现运行</th>
              <th>旧槽挂包重放</th>
            </tr>
          </thead>
          <tbody>
            {slots.map((r) => (
              <tr key={`${r.board_id}-${r.slot_key}`}>
                <td>{r.board_name}</td>
                <td>{r.slot_key}</td>
                <td>{lamp(r.role, r.boot_color)}</td>
                <td>{r.write_state}</td>
                <td className="cyan">{r.active_slot}</td>
                <td>{mountCell(r)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>

      <section className="panel">
        <h2>切槽回执（写口权威记录）</h2>
        <table className="table">
          <thead>
            <tr>
              <th>ID</th>
              <th>板</th>
              <th>从→到</th>
              <th>口径</th>
              <th>旧槽保留</th>
              <th>结果</th>
              <th>时刻</th>
            </tr>
          </thead>
          <tbody>
            {receipts.length === 0 ? (
              <tr><td colSpan={7} className="muted">暂无回执</td></tr>
            ) : (
              receipts.map((r) => (
                <tr key={r.id}>
                  <td>{r.id}</td>
                  <td>#{r.board_id}</td>
                  <td>{r.from_slot || "—"}→{r.to_slot}</td>
                  <td>{r.retention_policy}</td>
                  <td>{r.old_slot_retained ? "是" : "否"}</td>
                  <td>{r.outcome}</td>
                  <td>{r.at}</td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </section>

      <section className="panel">
        <h2>未清缺口账</h2>
        <table className="table">
          <thead>
            <tr>
              <th>ID</th>
              <th>板</th>
              <th>槽</th>
              <th>固件</th>
              <th>关联回执</th>
              <th>状态</th>
              <th>关账时刻</th>
            </tr>
          </thead>
          <tbody>
            {gaps.length === 0 ? (
              <tr><td colSpan={7} className="muted">无未清缺口（清旧口径恒为空）</td></tr>
            ) : (
              gaps.map((g) => (
                <tr key={g.id}>
                  <td>{g.id}</td>
                  <td>#{g.board_id}</td>
                  <td>{g.slot_key}</td>
                  <td>{g.firmware_version || g.firmware_id}</td>
                  <td>#{g.receipt_id}</td>
                  <td><span className={`tag ${g.state === "未关" ? "warn" : "ok"}`}>{g.state}</span></td>
                  <td>{g.closed_at || "—"}</td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </section>

      <section className="panel">
        <h2>启动链 / 探活 / 互证对账</h2>
        <table className="table">
          <thead>
            <tr>
              <th>板卡</th>
              <th>启动色</th>
              <th>连败</th>
              <th>在途槽</th>
              <th>探活</th>
              <th>对账</th>
            </tr>
          </thead>
          <tbody>
            {boots.map((r) => {
              const p = probes.find((x) => x.board_id === r.board_id);
              const c = recon.find((x) => x.board_id === r.board_id);
              return (
                <tr key={r.board_id}>
                  <td>#{r.board_id}</td>
                  <td>{bootLamp(r.color)}</td>
                  <td>{r.fail_streak}</td>
                  <td>{r.pending_slot || "—"}</td>
                  <td>
                    <span className={`tag ${p?.allowed ? "ok" : "bad"}`}>
                      {p ? (p.allowed ? "放行" : "拦截") : "—"}
                    </span>
                  </td>
                  <td>
                    {c ? (
                      c.ok ? <span className="tag ok">互证一致</span>
                         : <span className="tag bad" title={c.violations.join("；")}>{c.violations.length} 项违例</span>
                    ) : "—"}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </section>

      <section className="panel">
        <h2>写闪近单</h2>
        <table className="table">
          <thead>
            <tr>
              <th>ID</th>
              <th>板卡</th>
              <th>目标槽</th>
              <th>状态</th>
            </tr>
          </thead>
          <tbody>
            {orders.length === 0 ? (
              <tr>
                <td colSpan={4} className="muted">
                  暂无近单
                </td>
              </tr>
            ) : (
              orders.map((r) => (
                <tr key={r.id}>
                  <td>{r.id}</td>
                  <td>#{r.board_id}</td>
                  <td>{r.target_slot}</td>
                  <td>{r.status}</td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </section>
    </div>
  );
}
