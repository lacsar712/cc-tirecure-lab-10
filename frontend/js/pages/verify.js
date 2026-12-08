/* 轮胎硫化台 · 外发核验附页（TC10 核验对照窗 + 对账灯） */
(function () {
  const title = "核验附页";
  const refInput = document.getElementById("verify-ref");

  function refValue() {
    return (refInput.value || "").trim() || "CERT-08";
  }

  function lampHtml(lamp) {
    const cls = lamp.state === "green" ? "green" : "red";
    const reasons = (lamp.reasons || []).length
      ? `<ul class="lamp-reasons">${lamp.reasons.map((r) => `<li>${TC.esc(r)}</li>`).join("")}</ul>`
      : '<ul class="lamp-reasons"><li>正式签态=已签发；签章锁摘要一致；动平衡绑签 BOUND。</li></ul>';
    return `<div class="tc-lamp ${cls}">
      <span class="lamp-dot"></span>
      <span class="lamp-label">${TC.esc(lamp.label)}</span>
      <span class="chip">读轨：${TC.esc(lamp.basis || "formal_signed_set")}</span>
      <span class="chip ${lamp.fake_green_blocked ? "ok" : "warn"}">假绿防护：${lamp.fake_green_blocked ? "已启用" : "未启用"}</span>
      ${reasons}
    </div>`;
  }

  function renderCert(appx) {
    const box = document.getElementById("cert-box");
    if (!appx.cert) { box.innerHTML = '<span class="chip danger">未找到签</span>'; return; }
    const c = appx.cert, lock = appx.lock;
    box.innerHTML = `
      <div class="detail-grid">
        <div><div class="k">核验签号（正式表）</div><strong>${TC.esc(c.cert_no)}</strong></div>
        <div><div class="k">批号</div>${TC.esc(c.batch_no)}</div>
        <div><div class="k">正式态</div><span class="chip ${c.status === "已签发" ? "lock" : "danger"}">${TC.esc(c.status)}</span></div>
        <div><div class="k">已签快照态（外发认旧签）</div><span class="chip ok">${TC.esc((appx.signed_cert || {}).status || "—")}</span></div>
        <div><div class="k">签章锁</div>${lock ? `<span class="chip lock">${TC.esc(lock.lock_state)}</span> · ${TC.esc(lock.signed_by || "")} · ${TC.esc(lock.signed_at || "")}` : '<span class="chip danger">无</span>'}</div>
        <div><div class="k">摘要校验</div>${appx.digest_match ? '<span class="chip ok">一致</span>' : '<span class="chip danger">不符</span>'}
          ｜正式表↔快照 ${appx.formal_matches_snapshot ? '<span class="chip ok">一致</span>' : '<span class="chip danger">漂移</span>'}</div>
      </div>`;
  }

  function renderAppendix(appx) {
    const box = document.getElementById("appendix-box");
    const items = appx.appendix || [];
    if (!items.length) { box.innerHTML = '<p class="muted">无绑签附页边。</p>'; return; }
    box.innerHTML = `<table><thead><tr><th>类型</th><th>附页编号</th><th>批号</th><th>绑边状态</th><th>来源记录状态</th><th>挂签时间</th></tr></thead><tbody>`
      + items.map((a) => `<tr>
          <td>${TC.esc(a.bind_kind === "balance" ? "动平衡挂签" : "均匀席读签")}</td>
          <td>${TC.esc(a.ref_no)}</td>
          <td>${TC.esc(a.batch_no)}</td>
          <td><span class="chip ${a.state === "BOUND" ? "ok" : "danger"}">${TC.esc(a.state)}</span></td>
          <td>${TC.esc(a.source_status || "—")}</td>
          <td>${TC.esc(a.bound_at || "")}</td>
        </tr>`).join("") + "</tbody></table>";
  }

  function renderReconcile(rec) {
    const box = document.getElementById("reconcile-box");
    const c = rec.counts || {};
    const chip = (ok, t) => `<span class="chip ${ok ? "ok" : "danger"}">${t}: ${ok ? "相符" : "不符"}</span>`;
    box.innerHTML = `
      <div style="margin-bottom:8px">
        <span class="tc-stat chip">已签锁 ${c.locks ?? 0}</span>
        <span class="tc-stat chip">回改票 ${c.tickets ?? 0}</span>
        <span class="tc-stat chip">影子边 ${c.edges ?? 0}</span>
        <span class="tc-stat chip">BOUND 附页 ${c.bound ?? 0}</span>
      </div>
      <p><strong>${TC.esc(rec.verdict || "")}</strong></p>
      <p>${chip(rec.dual_write_match, "票↔影子边双写")}
         ${chip(rec.lock_present, "签章锁边")}
         ${chip(rec.formal_intact, "正式签↔锁快照")}
         ${chip(rec.bindings_intact, "绑签附页")}
         ${chip(rec.accounts_match, "总账实")}</p>
      <details><summary class="muted">联查明细（票 / 边）</summary>
        <table class="tc-ledger"><thead><tr><th>票号</th><th>裁决</th><th>影子态</th><th>会话</th><th>时间</th></tr></thead><tbody>
        ${(rec.tickets || []).map((t) => `<tr><td>${TC.esc(t.ticket_no)}</td><td>${TC.esc(t.formal_verdict)}</td><td>${TC.esc(t.shadow_state)}</td><td>${TC.esc(t.session_id || "")}</td><td>${TC.esc(t.created_at || "")}</td></tr>`).join("")}
        </tbody></table>
      </details>`;
  }

  function renderShadow(appx) {
    const box = document.getElementById("shadow-box");
    const tickets = appx.shadow_tickets || [];
    if (!tickets.length) { box.innerHTML = '<p class="muted">暂无回改意图；对已签发签发起回拨后，意图将在此不可变归档（正式签不受影响）。</p>'; return; }
    box.innerHTML = `<p class="muted">影子轨只读归档 ${tickets.length} 条；任何一条都不改变正式签态，也不参与对账绿灯。</p>
      <table class="tc-ledger"><thead><tr><th>票号</th><th>目标态</th><th>原因</th><th>正式裁决</th><th>归档态</th><th>会话</th><th>时间</th></tr></thead><tbody>
      ${tickets.map((t) => `<tr><td>${TC.esc(t.ticket_no)}</td><td>${TC.esc(t.target_status)}</td><td class="reject-cell">${TC.esc(t.reason || "")}</td><td>${TC.esc(t.formal_verdict)}</td><td>${TC.esc(t.shadow_state)}</td><td>${TC.esc(t.session_id || "")}</td><td>${TC.esc(t.created_at || "")}</td></tr>`).join("")}
      </tbody></table>`;
  }

  async function runVerify() {
    const ref = refValue();
    const appx = await TC.get("/api/verify/appendix?ref=" + encodeURIComponent(ref));
    document.getElementById("lamp-box").innerHTML = lampHtml(appx.lamp);
    renderCert(appx);
    renderAppendix(appx);
    renderShadow(appx);
    return appx;
  }

  async function runReconcile() {
    const ref = refValue();
    const rec = await TC.get("/api/tc10/reconcile?cert_no=" + encodeURIComponent(ref));
    renderReconcile(rec);
  }

  function bind() {
    TC.wireChrome();
    document.getElementById("btn-verify").onclick = () => runVerify().catch((e) => TC.flash(e, true));
    document.getElementById("btn-reconcile").onclick = () => runReconcile().catch((e) => TC.flash(e, true));
    refInput.addEventListener("keydown", (e) => { if (e.key === "Enter") runVerify().catch((x) => TC.flash(x, true)); });
  }

  function start() {
    bind();
    const q = new URLSearchParams(location.search).get("ref");
    if (q) refInput.value = q;
    setTimeout(async () => {
      try {
        await TC.boot(title);
        await runVerify();
        await runReconcile();
      } catch (e) { TC.flash(e, true); }
    }, 50);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();
