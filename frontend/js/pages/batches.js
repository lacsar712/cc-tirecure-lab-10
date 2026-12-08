/* 轮胎硫化台 · 硫化批（TC10 账实同源跨表联查） */
(function () {
  const api = "/api/batches";
  const title = "硫化批账实同源";

  const TABLE_LABELS = {
    greens: "生胎入模（按模Lot）",
    curves: "温压曲线",
    rheos: "硫变仪读点",
    cools: "出模冷却",
    unifys: "均匀性测",
    balances: "动平衡复检",
    certs: "出厂硫化签",
  };

  async function refresh() {
    const rows = await TC.get(api);
    TC.renderTable(document.getElementById("data-table"), rows.items || [], ["id", "batch_no", "mold_lot", "charge_pcs", "status", "note"]);
    const sum = await TC.get(api + "/summary");
    document.getElementById("summary-box").textContent = JSON.stringify(sum, null, 2);
  }

  function renderSource(s) {
    const box = document.getElementById("source-box");
    const lampCls = s.same_source ? "green" : "red";
    const rowsHtml = Object.keys(TABLE_LABELS).map((k) => {
      const list = s.tables[k] || [];
      const preview = list.slice(0, 3).map((r) => {
        const key = r.cert_no || r.bal_no || r.uni_no || r.curve_no || r.point_no || r.cool_no || r.green_no || r.mold_lot || ("#" + r.id);
        const st = r.status ? ` · ${r.status}` : "";
        return `<span class="chip muted-chip">${TC.esc(String(key))}${TC.esc(st)}</span>`;
      }).join(" ");
      return `<tr><td>${TABLE_LABELS[k]}</td><td><strong>${list.length}</strong></td><td>${preview || '<span class="muted">—</span>'}</td></tr>`;
    }).join("");
    box.innerHTML = `
      <div class="tc-lamp ${lampCls}">
        <span class="lamp-dot"></span>
        <span class="lamp-label">${TC.esc(s.verdict || "")}</span>
        <span class="chip ${s.same_source ? "ok" : "danger"}">same_source=${s.same_source}</span>
        <span class="chip">模Lot：${TC.esc((s.mold_lots || []).join("、") || "—")}</span>
        <span class="chip">已签发签：${TC.esc((s.signed_certs || []).join("、") || "无")}</span>
      </div>
      <table><thead><tr><th>主链表</th><th>同批号记录数</th><th>样例</th></tr></thead><tbody>${rowsHtml}</tbody></table>
      <p class="muted" style="margin-top:6px">说明：账实同源只认正式表与已签发集合；回拨草稿的影子票不入此账。</p>`;
  }

  async function runSource() {
    const ref = (document.getElementById("source-ref").value || "").trim() || "BATC-08";
    const s = await TC.get("/api/tc10/source?batch_no=" + encodeURIComponent(ref));
    renderSource(s);
  }

  function bind() {
    TC.wireChrome();
    document.getElementById("btn-refresh").onclick = () => refresh().catch((e) => TC.flash(e, true));
    document.getElementById("btn-source").onclick = () => runSource().catch((e) => TC.flash(e, true));
    document.getElementById("source-ref").addEventListener("keydown", (e) => {
      if (e.key === "Enter") runSource().catch((x) => TC.flash(x, true));
    });
    document.getElementById("action-form").onsubmit = async (e) => {
      e.preventDefault();
      try {
        const fd = new FormData(e.target);
        const body = {};
        fd.forEach((v, k) => { body[k] = v; });
        body.charge_pcs = Number(body.charge_pcs);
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
      try { await TC.boot(title); await refresh(); await runSource(); }
      catch (e) { TC.flash(e, true); }
    }, 50);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();
