#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
TC10 五页巡览（工单指定顺序）：
  出厂硫化签 /certs.html
  → 核验附页 /verify.html
  → 动平衡挂签 /balances.html
  → 温压曲线 /curves.html
  → 硫化批账实同源 /batches.html

用标准库 urllib + CookieJar 模拟浏览器登录后的整站巡览：
  - 五个页面 HTTP 200 且含 TC10 关键标记与导航互链；
  - 静态资源（tc10.css / verify.js / 各页脚本 / common.js）200；
  - 联查 API：核验灯绿、跨表对账账实相符、批号同源、签列表同显锁态；
  - 匿名访问受保护页/API 被拦（302→/login、401）。
仅依赖标准库。退出码 0=巡览通过。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
import http.cookiejar

PAGES = [
    {
        "step": 1, "name": "出厂硫化签", "path": "/certs.html",
        "markers": ["出厂硫化签", 'id="cert-detail"', "/verify.html",
                    "/static/css/tc10.css", "/static/js/pages/certs.js",
                    "CERT-08"],
        "assets": ["/static/css/tc10.css", "/static/js/pages/certs.js"],
    },
    {
        "step": 2, "name": "核验附页", "path": "/verify.html",
        "markers": ["核验附页", 'id="verify-ref"', 'id="btn-verify"',
                    'id="btn-reconcile"', "对账灯",
                    "/static/css/tc10.css", "/static/js/pages/verify.js"],
        "assets": ["/static/css/tc10.css", "/static/js/pages/verify.js"],
    },
    {
        "step": 3, "name": "动平衡挂签", "path": "/balances.html",
        "markers": ["动平衡挂签", 'id="bind-cert-ref"', 'id="btn-bind-selected"',
                    "绑签附页", "/verify.html",
                    "/static/css/tc10.css", "/static/js/pages/balances.js"],
        "assets": ["/static/css/tc10.css", "/static/js/pages/balances.js"],
    },
    {
        "step": 4, "name": "温压曲线", "path": "/curves.html",
        "markers": ["温压曲线", "/verify.html", "/static/js/pages/curves.js",
                    'href="/balances.html"'],
        "assets": ["/static/js/pages/curves.js"],
    },
    {
        "step": 5, "name": "硫化批账实同源", "path": "/batches.html",
        "markers": ["账实同源", 'id="source-ref"', 'id="btn-source"',
                    "/verify.html", "/static/css/tc10.css",
                    "/static/js/pages/batches.js"],
        "assets": ["/static/css/tc10.css", "/static/js/pages/batches.js"],
    },
]

SHARED_ASSETS = ["/static/css/tirecure.css", "/static/js/common.js"]


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


class Browser:
    def __init__(self, base: str, follow: bool = True):
        self.base = base.rstrip("/")
        self.cj = http.cookiejar.CookieJar()
        handlers = [urllib.request.HTTPCookieProcessor(self.cj)]
        if not follow:
            handlers.append(NoRedirect())
        self.opener = urllib.request.build_opener(*handlers)

    def get(self, path: str, timeout: float = 20.0):
        req = urllib.request.Request(self.base + path, method="GET")
        try:
            with self.opener.open(req, timeout=timeout) as r:
                return r.status, r.read().decode("utf-8", errors="replace"), r.geturl()
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8", errors="replace"), e.url

    def get_json(self, path: str, timeout: float = 20.0):
        st, body, _url = self.get(path, timeout=timeout)
        try:
            return st, json.loads(body)
        except (ValueError, TypeError):
            return st, {"_raw": body}

    def post_json(self, path: str, body: dict, timeout: float = 20.0):
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            self.base + path, data=data, method="POST",
            headers={"Content-Type": "application/json; charset=utf-8"})
        try:
            with self.opener.open(req, timeout=timeout) as r:
                raw = r.read().decode("utf-8", errors="replace")
                return r.status, json.loads(raw)
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", errors="replace")
            try:
                return e.code, json.loads(raw)
            except ValueError:
                return e.code, {"_raw": raw}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:14409")
    ap.add_argument("--username", default="dispatcher")
    ap.add_argument("--password", default="tirecure")
    args = ap.parse_args()
    t0 = time.perf_counter()
    failures: list[str] = []
    passes = 0

    def check(cond: bool, ok: str, bad: str):
        nonlocal passes
        if cond:
            passes += 1
            print(f"  [PASS] {ok}")
        else:
            failures.append(bad)
            print(f"  [FAIL] {bad}")

    print(f"[TOUR] 五页巡览 base={args.base}")
    b = Browser(args.base)
    st, login = b.post_json("/api/login", {"username": args.username, "password": args.password})
    check(st == 200 and login.get("token"), f"浏览器会话登录成功（{login.get('user', {}).get('role')}）",
          f"登录失败 status={st} {login}")

    # 共享静态资源
    print("[ASSET] 共享资源")
    for a in SHARED_ASSETS:
        st, body, _ = b.get(a)
        marker = "window.TC" if a.endswith("common.js") else ":root"
        check(st == 200 and marker in body, f"{a} 200（含 {marker}）",
              f"{a} 异常 status={st}")

    # 五页依次巡
    for p in PAGES:
        print(f"[PAGE {p['step']}/5] {p['name']} {p['path']}")
        st, html, final_url = b.get(p["path"])
        check(st == 200, f"{p['path']} HTTP 200（最终 {final_url}）",
              f"{p['path']} status={st}")
        for m in p["markers"]:
            check(m in html, f"标记存在：{m}", f"{p['path']} 缺少标记：{m}")
        for a in p["assets"]:
            st, body, _ = b.get(a)
            check(st == 200 and len(body) > 50, f"资源 {a} 200 ({len(body)}B)",
                  f"资源 {a} 异常 status={st}")

    # 巡览途中/之后的关键 API 联查（与页面按钮同一批写口/读口）
    print("[API] TC10 联查")
    st, me = b.get_json("/api/me")
    check(st == 200 and me.get("user", {}).get("username") == args.username,
          "/api/me 会话有效", f"/api/me 异常 {st} {me}")

    st, appx = b.get_json("/api/verify/appendix?ref=CERT-08")
    lamp = appx.get("lamp") or {}
    check(st == 200 and lamp.get("state") == "green",
          f"核验附页灯绿：{lamp.get('label')}",
          f"核验灯非绿：{lamp.get('state')} {lamp.get('reasons')}")

    st, rec = b.get_json("/api/tc10/reconcile?cert_no=CERT-08")
    c = rec.get("counts") or {}
    check(st == 200 and rec.get("accounts_match") is True
          and rec.get("dual_write_match") is True and c.get("locks") == 1
          and c.get("tickets") == c.get("edges"),
          f"跨表对账相符 counts={c} verdict={rec.get('verdict')}",
          f"对账异常 {st} {rec.get('verdict')} counts={c}")

    st, src = b.get_json("/api/tc10/source?batch_no=BATC-08")
    check(st == 200 and src.get("same_source") is True,
          f"硫化批账实同源：{src.get('verdict')}（已签 {src.get('signed_certs')}）",
          f"账实不同源：{src.get('verdict')}")

    st, certs = b.get_json("/api/certs")
    c08 = next((x for x in certs.get("items", []) if x.get("cert_no") == "CERT-08"), {})
    check(c08.get("status") == "已签发" and c08.get("lock_state") == "LOCKED"
          and bool(c08.get("reject_reason")),
          f"签列表 CERT-08 同显：已签发 / LOCKED / 拒因已留痕",
          f"签列表锁态异常：{c08}")

    st, bals = b.get_json("/api/balances")
    bal08 = next((x for x in bals.get("items", []) if x.get("bal_no") == "BAL-08"), {})
    check(bal08.get("binding_state") == "BOUND" and bal08.get("cert_no") == "CERT-08"
          and bal08.get("cert_lock_state") == "LOCKED",
          f"动平衡列表 BAL-08 同显挂签 BOUND→CERT-08 / LOCKED",
          f"动平衡列表绑签异常：{bal08}")

    # 匿名边界：裸 HTTP 请求，绝不跟随重定向
    print("[AUTH] 匿名访问边界")
    import http.client
    from urllib.parse import urlparse
    u = urlparse(args.base)
    conn = http.client.HTTPConnection(u.hostname, u.port or 80, timeout=10)
    conn.request("GET", "/verify.html", headers={"Accept": "text/html"})
    r = conn.getresponse()
    anon_page_status = r.status
    r.read()
    conn.close()
    check(anon_page_status in (302, 301), f"匿名访问 /verify.html 被重定向（{anon_page_status}）→ /login",
          f"匿名页面未被拦截 status={anon_page_status}")
    conn = http.client.HTTPConnection(u.hostname, u.port or 80, timeout=10)
    conn.request("GET", "/api/verify/appendix?ref=CERT-08", headers={"Accept": "application/json"})
    r = conn.getresponse()
    anon_api_status = r.status
    anon_api_body = r.read().decode("utf-8", errors="replace")
    conn.close()
    check(anon_api_status == 401 and "未登录" in anon_api_body,
          f"匿名 API /api/verify/appendix → 401（{json.loads(anon_api_body).get('error')}）",
          f"匿名 API 未拒 status={anon_api_status} body={anon_api_body[:120]}")

    elapsed = time.perf_counter() - t0
    print("\n" + "=" * 72)
    print(f"五页巡览自检：{passes} 通过 / {len(failures)} 失败 · 耗时 {elapsed:.2f}s")
    for f in failures:
        print(f"  - {f}")
    print("=" * 72)
    print(f"五页依次巡（签→附页→动平衡→曲线→批）：{'通过' if not failures else '未通过'}")
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
