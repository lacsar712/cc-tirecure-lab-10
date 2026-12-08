/* 轮胎硫化台 · 动平衡挂签（TC10 绑签附页 / 签后解绑拒写） */
(function () {
  const api = "/api/balances";
  const title = "动平衡挂签";
  let rows = [];
  let selectedId = null;

  function canWrite() { return !!(TC.me && TC.me.role === "dispatcher"); }

  function bindChip(r) {
    if (r.binding_state === "BOUND") return '<span class="chip ok">挂签 BOUND</span>';
    if (r.binding_state === "RELEASED") return '<span class="chip danger">已解绑</span>';
    return '<span class="chip muted-chip">未挂签</span>';
  }

  function lockChip(r) {
    if (r.cert_lock_state === "LOCKED") return '<span class="chip lock">签后锁</span>';
    if (r.signed) return '<span class="chip warn">已签发·待锁</span>';
    return '<span class="chip muted-chip">签未签发</span>';
  }

  async function refresh() {
    const data = await TC.get(api);
    rows = data.items || [];
    renderTable();
    const sum = await TC.get(api + "/summary");
    document.getElementById("summary-box").textContent = JSON.stringify(sum, null, 2);
  }

  function renderTable() {
    const el = document.getElementById("data-table");
    if (!rows.length) { el.innerHTML = '<p class="muted">暂无数据</p>'; return; }
    const w = canWrite();
    let html = '<table><thead><tr><th>ID</th><th>动平衡号</th><th>批号</th><th>gram·mm</th>'
      + '<th>状态</th><th>挂签</th><th>关联签号</th><th>签后锁</th><th>操作</th></tr></thead><tbody>';
    for (const r of rows) {
      const acts = [`<button type="button" class="mini btn-select" data-id="${r.id}">选中</button>`];
      if (w) {
        acts.push(`<button type="button" class="mini btn-bind" data-id="${r.id}" data-no="${TC.esc(r.bal_no || "")}">绑签</button>`);
        if (r.binding_state === "BOUND") {
          acts.push(`<button type="button" class="mini danger btn-unbind" data-id="${r.id}" data-no="${TC.esc(r.bal_no || "")}" data-cert="${TC.esc(r.cert_no || "")}">解绑</button>`);
        }
      } else {
        acts.push('<span class="chip muted-chip">只读</span>');
      }
      html += `<tr${selectedId === r.id ? ' class="row-selected"' : ""}>
        <td>${r.id}</td>
        <td><strong>${TC.esc(r.bal_no || "")}</strong></td>
        <td>${TC.esc(r.batch_no || "")}</td>
        <td>${TC.esc(r.gram_mm ?? "")}</td>
        <td>${TC.esc(r.status || "")}</td>
        <td>${bindChip(r)}</td>
        <td>${r.cert_no ? `<strong>${TC.esc(r.cert_no)}</strong>` : '<span class="muted">—</span>'}</td>
        <td>${lockChip(r)}</td>
        <td class="row-actions">${acts.join("")}</td>
      </tr>`;
    }
    html += "</tbody></table>";
    el.innerHTML = html;
    el.querySelectorAll(".btn-select").forEach((b) => {
      b.onclick = () => {
        selectedId = Number(b.dataset.id);
        const r = rows.find((x) => String(x.id) === b.dataset.id);
        if (r && r.cert_no) document.getElementById("bind-cert-ref").value = r.cert_no;
        renderTable();
      };
    });
    el.querySelectorAll(".btn-bind").forEach((b) => { b.onclick = () => bindRow(b.dataset.id); });
    el.querySelectorAll(".btn-unbind").forEach((b) => { b.onclick = () => unbindRow(b.dataset.id, b.dataset.cert); });
  }

  async function bindRow(id) {
    const certNo = document.getElementById("bind-cert-ref").value.trim();
    if (!certNo) { TC.flash("请填写签号 cert_no（默认 CERT-08）", true); return; }
    try {
      await TC.post(`${api}/${id}/bind-cert`, { cert_no: certNo, actor: TC.me ? TC.me.username : "dispatcher" });
      TC.flash(`动平衡记录 #${id} 已挂签到 ${certNo}`, false);
      await refresh();
    } catch (e) { TC.flash(e.message || "绑签被拒", true); }
  }

  async function unbindRow(id, certNo) {
    const ref = certNo || document.getElementById("bind-cert-ref").value.trim();
    if (!window.confirm(`对动平衡记录 #${id}（${ref || "未指定签"}）执行解绑？\n若签已签发并落签后锁，绑签策略将同事务拒绝，挂签不熄。`)) return;
    try {
      await TC.post(`${api}/${id}/unbind`, { cert_no: ref, reason: "动平衡挂签页发起解绑" });
      TC.flash("已解绑（正式读轨不再展示该附页）", false);
      await refresh();
    } catch (e) {
      // 409 CERT_SIGNED_LOCKED：预期拒写，挂签保持 BOUND
      TC.flash(e.message || "签后解绑被拒", true);
      await refresh();
    }
  }

  function bind() {
    TC.wireChrome();
    document.getElementById("btn-refresh").onclick = () => refresh().catch((e) => TC.flash(e, true));
    document.getElementById("btn-bind-selected").onclick = () => {
      if (!selectedId) { TC.flash("请先点行内「选中」选择一条动平衡记录", true); return; }
      bindRow(selectedId);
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
