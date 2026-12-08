/* 轮胎硫化台 · 出厂硫化签（TC10 签后锁 / 回拨闸 / 拒因详情） */
(function () {
  const api = "/api/certs";
  const title = "出厂硫化签";
  let rows = [];
  let currentDetailId = null;

  function canWrite() { return !!(TC.me && TC.me.role === "dispatcher"); }

  async function refresh() {
    const data = await TC.get(api);
    rows = data.items || [];
    renderCerts();
    const sum = await TC.get(api + "/summary");
    document.getElementById("summary-box").textContent = JSON.stringify(sum, null, 2);
    if (currentDetailId) await loadDetail(currentDetailId, true);
  }

  function lockChip(r) {
    if (r.lock_state === "LOCKED") return '<span class="chip lock">已签锁</span>';
    if (r.status === "已签发") return '<span class="chip warn">已签发·待落锁</span>';
    return '<span class="chip muted-chip">草稿</span>';
  }

  function renderCerts() {
    const el = document.getElementById("data-table");
    if (!rows.length) { el.innerHTML = '<p class="muted">暂无数据</p>'; return; }
    const w = canWrite();
    let html = '<table><thead><tr><th>ID</th><th>签号</th><th>批号</th><th>等级</th>'
      + '<th>状态</th><th>签后锁</th><th>最新拒因</th><th>操作</th></tr></thead><tbody>';
    for (const r of rows) {
      const signed = r.status === "已签发";
      const acts = [`<button type="button" class="mini btn-detail" data-id="${r.id}">签详情</button>`];
      if (w && !signed) acts.push(`<button type="button" class="mini btn-sign" data-id="${r.id}">签发</button>`);
      if (w && signed) acts.push(`<button type="button" class="mini danger btn-rollback" data-id="${r.id}" data-no="${TC.esc(r.cert_no)}">回草稿</button>`);
      if (!w && signed) acts.push('<span class="chip muted-chip">只读</span>');
      html += `<tr>
        <td>${r.id}</td>
        <td><strong>${TC.esc(r.cert_no)}</strong></td>
        <td>${TC.esc(r.batch_no)}</td>
        <td>${TC.esc(r.sign_grade)}</td>
        <td>${TC.esc(r.status)}</td>
        <td>${lockChip(r)}</td>
        <td class="reject-cell">${TC.esc(r.reject_reason || "")}</td>
        <td class="row-actions">${acts.join("")}</td>
      </tr>`;
    }
    html += "</tbody></table>";
    el.innerHTML = html;
    el.querySelectorAll(".btn-detail").forEach((b) => { b.onclick = () => loadDetail(b.dataset.id); });
    el.querySelectorAll(".btn-sign").forEach((b) => { b.onclick = () => signCert(b.dataset.id); });
    el.querySelectorAll(".btn-rollback").forEach((b) => {
      b.onclick = () => rollbackCert(b.dataset.id, b.dataset.no);
    });
  }

  function renderDetail(d) {
    const box = document.getElementById("cert-detail");
    const c = d.cert || {};
    const lock = d.lock;
    const rej = d.latest_rejection;
    const binds = (d.bindings || []).map((b) =>
      `<li><span class="chip ${b.state === "BOUND" ? "ok" : "danger"}">${TC.esc(b.bind_kind)}</span> `
      + `${TC.esc(b.ref_no)} · ${TC.esc(b.batch_no)} · ${TC.esc(b.state)}</li>`).join("")
      || "<li class='muted'>无绑签附页</li>";
    const tickets = (d.tickets || []).slice(0, 5).map((t) =>
      `<tr><td>${TC.esc(t.ticket_no)}</td><td>${TC.esc(t.formal_verdict)}</td>`
      + `<td>${TC.esc(t.shadow_state)}</td><td>${TC.esc(t.session_id || "")}</td>`
      + `<td>${TC.esc(t.created_at || "")}</td></tr>`).join("");
    box.innerHTML = `
      <div class="detail-grid">
        <div><div class="k">签号</div><strong>${TC.esc(c.cert_no)}</strong></div>
        <div><div class="k">批号</div>${TC.esc(c.batch_no)}</div>
        <div><div class="k">当前正式态</div><span class="chip ${c.status === "已签发" ? "lock" : "warn"}">${TC.esc(c.status)}</span></div>
        <div><div class="k">签发等级</div>${TC.esc(c.sign_grade)}</div>
        <div><div class="k">签章锁</div>${lock ? `<span class="chip lock">${TC.esc(lock.lock_state)}</span> · ${TC.esc(lock.signed_by || "")} · ${TC.esc(lock.signed_at || "")}` : '<span class="chip warn">无锁边</span>'}</div>
        <div><div class="k">摘要</div><span class="mono">${lock ? TC.esc((lock.sign_digest || "").slice(0, 16)) + "…" : "—"}</span></div>
      </div>
      <div><h3 style="margin:8px 0 4px">绑签附页（动平衡挂签 / 均匀席读签）</h3><ul>${binds}</ul></div>
      ${rej ? `<div class="reject-box"><h3>回拨拒因（签详情留痕 · ${TC.esc(rej.code)}）</h3>
        <div>${TC.esc(rej.reason)}</div>
        <div class="muted" style="margin-top:4px">票 ${TC.esc(rej.ticket_no)} · ${TC.esc(rej.actor || "")} · ${TC.esc(rej.created_at || "")} · 正式裁决 ${TC.esc(rej.formal_verdict)} / 影子 ${TC.esc(rej.shadow_state)}</div>
      </div>` : '<p class="muted">暂无回拨拒记。对已签发签点「回草稿」，闸口拒因会显示在这里。</p>'}
      <div class="archive-box">
        <h3>影子回改票（不可变快照 · 只读归档，不进正式读轨）</h3>
        ${tickets ? `<table class="tc-ledger"><thead><tr><th>票号</th><th>正式裁决</th><th>影子态</th><th>会话</th><th>时间</th></tr></thead><tbody>${tickets}</tbody></table>`
          : '<span class="muted">无回改意图票</span>'}
        <p style="margin:8px 0 0"><a href="/verify.html?ref=${encodeURIComponent(c.cert_no || "")}">打开核验附页对账灯 →</a></p>
      </div>`;
  }

  async function loadDetail(id, silent) {
    currentDetailId = id;
    try {
      const d = await TC.get(`${api}/${id}/detail`);
      renderDetail(d);
    } catch (e) {
      if (!silent) TC.flash(e, true);
    }
  }

  async function signCert(id) {
    try {
      await TC.post(`${api}/${id}/sign`, { reason: "出厂硫化签页签发外发" });
      TC.flash("已签发：正式态置已签发，签章锁与绑签附页已落", false);
      await refresh();
      await loadDetail(id);
    } catch (e) { TC.flash(e, true); }
  }

  async function rollbackCert(id, no) {
    if (!window.confirm(`对已签发 ${no} 发起「回拨草稿」？\n签后锁定，回改写口将同事务拒绝，拒因写入签详情并留影子回改票。`)) return;
    try {
      await TC.post(`${api}/${id}/rollback`, { reason: "出厂硫化签页点击回草稿", session_id: "certs-page" });
      TC.flash("回拨请求已处理", false);
    } catch (e) {
      // 409 是闸口的预期拒写：把拒因亮在闪条与签详情
      TC.flash(e.message || "回拨被拒", true);
    } finally {
      await refresh();
      await loadDetail(id);
    }
  }

  function bind() {
    TC.wireChrome();
    document.getElementById("btn-refresh").onclick = () => refresh().catch((e) => TC.flash(e, true));
    document.getElementById("btn-detail-refresh").onclick = () => {
      if (currentDetailId) loadDetail(currentDetailId);
      else TC.flash("请先选择一条签的「签详情」", true);
    };
    document.getElementById("action-form").onsubmit = async (e) => {
      e.preventDefault();
      try {
        const fd = new FormData(e.target);
        const body = {};
        fd.forEach((v, k) => { body[k] = v; });
        await TC.post(api, body);
        TC.flash(title + "已写入", false);
        e.target.reset();
        await refresh();
      } catch (ex) { TC.flash(ex, true); }
    };
    document.getElementById("btn-cross").onclick = async () => {
      try {
        const ref = document.getElementById("cross-ref").value.trim();
        const out = await TC.get("/api/gate/snapshot?ref=" + encodeURIComponent(ref));
        document.getElementById("cross-out").textContent = JSON.stringify(out, null, 2);
        TC.renderReadiness(document.getElementById("readiness-box"), out.readiness);
      } catch (ex) { TC.flash(ex, true); }
    };
  }

  function start() {
    bind();
    setTimeout(async () => {
      try { await TC.boot(title); await refresh(); }
      catch (e) { TC.flash(e, true); }
    }, 50);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();
