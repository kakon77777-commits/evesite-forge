"""K13 loopback-only, authenticated read-only operator console.

Run on a trusted local host. Separate dashboard key, no AI or provider access.
"""
from __future__ import annotations

import argparse
import base64
import binascii
import hashlib
import hmac
import html
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import re
import sys
from urllib.parse import parse_qs, urlencode, urlsplit

from core.console import views
from core.manifest.contract import load_json

CSS = """*{box-sizing:border-box}body{margin:0;background:#f1f4f6;color:#243545;font:15px/1.55 system-ui,sans-serif}
header{background:#17334b;color:#fff;padding:22px max(20px,calc((100vw - 1240px)/2));display:flex;justify-content:space-between;gap:20px;flex-wrap:wrap}
header h1{margin:0;font-size:1.5rem}header small{color:#d0e3ee}nav{display:flex;gap:14px;flex-wrap:wrap;padding-top:7px}nav a{color:#fff}
main{max-width:1280px;margin:auto;padding:20px}section{margin:0 0 22px;background:white;border:1px solid #d9e0e6;border-radius:10px;padding:20px}
h2{font-size:1.2rem;margin:0 0 14px}h3{font-size:1rem;margin:18px 0 8px}.hint{color:#536778;font-size:.88rem}
.metrics{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:12px}.metric{background:#eef3f6;border-radius:7px;padding:12px}.metric b{display:block;font-size:1.65rem}
form{display:flex;gap:10px;flex-wrap:wrap;margin-bottom:16px;align-items:end}label{display:grid;gap:3px;font-size:.87rem}input,select,button{font:inherit;padding:8px;border:1px solid #b9c8d1;border-radius:5px;background:#fff;color:inherit}button{background:#245375;color:white;cursor:pointer}
.table-wrap{overflow:auto}table{width:100%;border-collapse:collapse;text-align:left}th,td{padding:9px 10px;border-bottom:1px solid #e0e6eb;vertical-align:top;overflow-wrap:anywhere}th{background:#f5f7f8;font-size:.86rem}
a{color:#205d82}a:focus-visible,button:focus-visible,input:focus-visible,select:focus-visible{outline:3px solid #b2682b}
code{font-size:.83rem;overflow-wrap:anywhere}.status{font-weight:600}.hold{color:#945521}.unknown{color:#536778}
footer{max-width:1280px;margin:auto;padding:10px 20px 28px;color:#536778;font-size:.85rem}
@media(max-width:650px){main{padding:10px}section{padding:14px}header{padding:16px}th,td{padding:7px}}
"""

LABELS = {"not-configured":"未設定", "unavailable":"無法讀取或資料不相容",
          "registry-unobserved":"尚無資產清冊", "select-site":"請先選擇網站",
          "not-implemented":"尚未實作", "recorded":"已登錄",
          "fresh":"新鮮觀測", "stale":"資料過期", "unobserved":"尚未觀測",
          "scope-inactive":"監測範圍未生效", "planned-hold":"計畫已登錄／HOLD",
          "unknown":"未知", "due-soon":"即將到期", "expired":"已到期",
          "not-due":"尚未到期", "not-yet-valid":"尚未生效",
          "match":"符合", "drift":"漂移", "needs-review":"待審查"}


def esc(value):
    if value is None:
        return "未知"
    if isinstance(value,bool):
        return "是" if value else "否"
    return html.escape(str(value),quote=True)


def label(value):
    return esc(LABELS.get(value,value) if isinstance(value,str) else value)


def short(value):
    return esc(value[:12]+"…" if isinstance(value,str) and len(value)>12 else value)


def table(headers, rows):
    head="".join(f"<th scope=\"col\">{esc(h)}</th>" for h in headers)
    body="".join("<tr>"+"".join(f"<td>{cell}</td>" for cell in row)+"</tr>" for row in rows)
    if not body:
        body=f'<tr><td colspan="{len(headers)}" class="hint">此範圍沒有已登錄項目。</td></tr>'
    return f'<div class="table-wrap"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def block(ident,title,content):
    return f'<section id="{ident}"><h2>{esc(title)}</h2>{content}</section>'


def state_view(section):
    return f'<p class="hint">{label(section["state"])}；不推定為零或正常。</p>'


def opts(items, current):
    return '<option value="">全部</option>'+"".join(
        f'<option value="{esc(x)}"'+(' selected' if x==current else '')+f'>{esc(x)}</option>' for x in items)


def site_link(sid):
    return f'<a href="/?{esc(urlencode({"site":sid}))}">{esc(sid)}</a>'


def render(data):
    stat=data["statistics"]
    counts=stat["counts"] if stat else {}
    dims=(("websites","邏輯網站"),("endpoints","網站端點"),("hostnames","主機名稱"),
          ("registered_domains","登錄網域"),("repositories","來源倉庫"),("deployment_instances","部署實例"))
    metrics="".join(f'<div class="metric">{title}<b>{esc(counts.get(key))}</b></div>' for key,title in dims)
    overview=block("overview","資產總覽",f'<div class="metrics">{metrics}</div>'
        f'<p class="hint">清冊 revision {data["registry_revision"]}｜{esc(data["as_of"])}｜僅限已登錄資料；實際上線數量未知。</p>')
    f=data["filters"]
    form=(f'<form method="get" action="/"><label>搜尋網站<input name="q" maxlength="120" value="{esc(f["q"])}"></label>'
          f'<label>類型<select name="type">{opts(data["site_types"],f["site_type"])}</select></label>'
          f'<label>生命週期<select name="lifecycle">{opts(data["lifecycles"],f["lifecycle"])}</select></label>'
          '<button type="submit">查詢</button><a href="/">清除</a></form>')
    site_rows=[[site_link(row["site_id"]),esc(row["title"]),esc(row["site_type"]),esc(row["lifecycle"]),
                esc(row["audience"]),esc(len(row["endpoints"]))] for row in data["sites"]]
    sites=block("sites","網站清冊",form+f'<p class="hint">符合 {data["matched_sites"]} 筆，最多顯示 {data["site_limit"]} 筆。</p>'
                +table(["網站 ID","名稱","類型","生命週期（宣告）","受眾","端點"],site_rows))
    selected=data["selected_site"]
    if selected:
        content=(f'<h3>{esc(selected["title"])}</h3><p>網站 ID：{esc(selected["site_id"])}　來源：{esc(selected["source_kind"])}'
                 f'　版本：<code>{esc(selected["source_revision"])}</code></p>'
                 +table(["已登錄網址"],[[esc(url)] for url in selected["endpoints"]]))
    else:
        content='<p class="hint">從網站清冊選擇網站以查看歷史預覽版本。</p>'
    prev=data["preview"]
    if prev["data"] is not None:
        current=prev["data"]["current"]
        if current:
            content+=(f'<p>目前私人預覽 Generation {current["generation"]}｜Build <code>{short(current["build_id"])}</code>'
                       f'｜產物 <code>{short(current["artifact_sha256"])}</code>｜未部署</p>')
        else:
            content+='<p class="hint">尚無預覽紀錄。</p>'
        content+=table(["Generation","Build ID"],[[esc(x["generation"]),short(x["build_id"])] for x in prev["data"]["history"]])
    else:
        content+=state_view(prev)
    versions=block("versions","網站與預覽版本",content)
    candidate_rows=[[esc(x["candidate_id"]),esc(x["repository"]),esc(len(x["urls"])),
                     label(x["review_status"]),esc(x["decision_registry_stale"]),esc(x["conflict_count"])]
                    for x in data["candidates"]["items"]]
    candidates=block("candidates","候選資產與審查紀錄",
        f'<p class="hint">共 {data["candidates"]["total"]} 筆候選群組，最多顯示 {data["candidates"]["limit"]} 筆；未經獨立證實。</p>'
        +table(["候選 ID","來源","網址數","審查","決策過期","衝突"],candidate_rows))
    rel=data["release"]
    content=state_view(rel)
    if rel["data"] is not None:
        content='<p class="hint">以下為發布計畫與未經獨立驗證的回執聲稱；正式上線版本未知。</p>'
        content+=table(["網站","版本","平台／目標","環境","發布狀態","回執聲稱","演練 Generation"],[
            [site_link(x["site_id"]),esc(x["version"]),esc(x["provider"]+" / "+x["target_id"]),esc(x["environment"]),
             label(x["status"]),esc(x["latest_receipt_claim"]["outcome"] if x["latest_receipt_claim"] else None),
             esc(x["rehearsal_head"]["generation"] if x["rehearsal_head"] else None)] for x in rel["data"]["releases"]])
    releases=block("releases","發布版本與回執",content)
    health=data["health"]
    content=state_view(health)
    if health["data"] is not None:
        item=health["data"]
        content=f'<p class="hint">監測範圍 {item["scope_endpoints"]} 個端點；觀測結果不等於完整功能健康。</p>'
        content+=table(["網站","端點","觀測時效","結果","HTTP"],[[site_link(x["site_id"]),esc(x["url"]),
            label(x["freshness"]),esc(x["outcome"]),esc(x["http_status"])] for x in item["endpoints"]])
    monitor=block("health","健康觀測",content)
    resources=data["resources"]
    content=state_view(resources)
    if resources["data"] is not None:
        item=resources["data"]
        if item["revision"]==0:
            content='<p class="hint">尚無資源快照；營運成本未知。</p>'
        else:
            content='<p class="hint">匯入資源證據未經獨立證實；不代表付款授權或實際帳單。</p><h3>網域期限</h3>'
            content+=table(["網域","時效","到期狀態"],[[esc(x["domain_name"]),label(x["freshness"]),label(x["current_expiry_status"])] for x in item["domains"]])
            content+='<h3>TLS 憑證</h3>'+table(["主機","時效","到期狀態"],[[esc(x["hostname"]),label(x["freshness"]),label(x["current_expiry_status"])] for x in item["tls"]])
            content+='<h3>DNS 漂移</h3>'+table(["主機","類型","時效","比較"],[[esc(x["hostname"]),esc(x["record_type"]),label(x["freshness"]),label(x["current_comparison"])] for x in item["dns"]])
            def minor_ratio(v,digits):
                # Exact rational monetary units, not floating-point billed amount.
                from fractions import Fraction
                f=Fraction(v["numerator_minor"],v["denominator"]*10**digits)
                return str(f.numerator) if f.denominator==1 else f"{f.numerator}/{f.denominator}"
            def minor_amount(v,digits):
                return minor_ratio({"numerator_minor":v,"denominator":1},digits)
            content+='<h3>各幣別費用（精確等效金額）</h3>'+table(
                ["幣別","固定月均","估算月均","固定一次性","估算一次性","未知項","過期項"],[
                [esc(currency),esc(minor_ratio(x["fixed_monthly_equivalent"],x["minor_unit_digits"])),
                 esc(minor_ratio(x["estimated_monthly_equivalent"],x["minor_unit_digits"])),
                 esc(minor_amount(x["fixed_one_time_minor"],x["minor_unit_digits"])),
                 esc(minor_amount(x["estimated_one_time_minor"],x["minor_unit_digits"])),
                 esc(x["unknown_fresh_items"]),esc(x["stale_items"])] for currency,x in item["cost_by_currency"].items()])
            content+='<p class="hint">未合併幣別；總實際成本與完整性未知。</p>'
    resource_panel=block("resources","網域、DNS、TLS 與成本",content)
    audit=data["audit"]
    content=state_view(audit)
    if audit["data"] is not None:
        content=table(["時間","事件","原因","管理身份","執行器"],[
            [esc(x["at"]),esc(x["event"]),esc(x["reason"]),esc(x["principal_id"]),esc(x["executor_id"])]
            for x in audit["data"]["events"]])
    governance=block("governance","權限稽核（唯讀）",content)
    task_view=data["tasks"]
    content=state_view(task_view)
    if task_view["data"] is not None:
        item=task_view["data"]
        budget=item["budget"]
        concurrency=item["concurrency"]
        content=(f'<p>已登錄任務：{esc(item["total"])}｜UTC {esc(budget["day_utc"])} 嘗試預算：'
                 f'{esc(budget["attempts_spent"])} / {esc(budget["attempt_limit"])}'
                 f'｜執行中：{esc(concurrency["running"])} / {esc(concurrency["max_parallel_sites"])}</p>'
                 +table(["狀態","數量"],[[esc(k),esc(v)] for k,v in item["counts"].items()])
                 +'<h3>隔離網站</h3>'+table(["網站 ID"],[[esc(x)] for x in concurrency["quarantined_site_ids"]])
                 +'<h3>近期任務</h3>'+table(["網站","意圖","狀態","嘗試次數","原因"],[
                     [esc(x["site_id"]),esc(x["intent"]),esc(x["state"]),esc(x["attempts"]),esc(x["reason"])]
                     for x in item["items"]]))
    content+='<p class="hint">K16/K18 任務帳本唯讀；無背景執行、無任務核准或發布操作。</p>'
    tasks=block("tasks","任務管理",content)
    nav="".join(f'<a href="#{i}">{title}</a>' for i,title in (
        ("overview","總覽"),("sites","網站"),("versions","版本"),("candidates","候選"),
        ("releases","發布"),("health","健康"),("resources","資源"),("governance","治理"),("tasks","任務")))
    return ('<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1"><title>EveSite Forge | Operator Console</title>'
            '<link rel="stylesheet" href="/style.css"></head><body><header><div><h1>EveSite Forge</h1>'
            '<small>私人營運控制台 · 唯讀 · Production HOLD</small></div><nav aria-label="管理區域">'+nav+
            '</nav></header><main>'+overview+sites+versions+candidates+releases+monitor+resource_panel+governance+tasks+
            '</main><footer>本機人工管理者介面｜不包含正式部署、付款、DNS 寫入或 AI 執行權。</footer></body></html>')


def key_bytes(path):
    raw=views.private_file(path).read_bytes()
    # 256-bit random key expressed as exactly 64 lowercase hex characters.
    views.check(re.fullmatch(rb"[0-9a-f]{64}",raw) is not None,"invalid console key format")
    return raw


def query(path):
    views.check(len(path)<=2048 and path.startswith("/") and not path.startswith("//")
                and not any(ord(c)<32 or ord(c)==127 for c in path),"invalid request target")
    parts=urlsplit(path)
    views.check(not parts.scheme and not parts.netloc and not parts.fragment,"invalid request target")
    if parts.path=="/style.css":
        views.check(not parts.query,"unexpected CSS query")
        return parts.path,{}
    if parts.path not in ("/","/api/overview"):
        return parts.path,{}
    values=parse_qs(parts.query,keep_blank_values=True,strict_parsing=True,max_num_fields=4,
                    encoding="utf-8",errors="strict")
    views.check(set(values)<={"q","type","lifecycle","site"} and all(len(v)==1 for v in values.values()),
                "unknown or repeated query field")
    val=lambda k: values.get(k,[""])[0]
    options=views.query_options(val("q"),val("type"),val("lifecycle"),val("site") or None)
    return parts.path,options


class ConsoleServer(HTTPServer):
    allow_reuse_address=False

    def __init__(self,dashboard,key,port=8765):
        views.check(isinstance(key,bytes) and re.fullmatch(rb"[0-9a-f]{64}",key) is not None,
                    "invalid console key")
        views.check(type(port) is int and 0<=port<=65535,"invalid port")
        self.dashboard=dashboard
        # Keep only digest of complete expected Basic credential.
        self.auth_digest=hashlib.sha256(b"operator:"+key).digest()
        super().__init__(("127.0.0.1",port),Handler)

    @property
    def host_header(self):
        return f"127.0.0.1:{self.server_port}"

    @property
    def origin(self):
        return "http://"+self.host_header


class Handler(BaseHTTPRequestHandler):
    server_version="EveSiteForge"
    sys_version=""
    protocol_version="HTTP/1.0"

    def setup(self):
        super().setup()
        self.connection.settimeout(8)

    def log_message(self,*args):
        # Do not log request targets, Authorization, private URLs or errors.
        pass

    def send_error(self,code,message=None,explain=None):
        self.reply(code,b"Request rejected","text/plain; charset=utf-8")

    def reply(self,status,body,content_type,*,challenge=False):
        self.send_response(status)
        self.send_header("Content-Type",content_type)
        self.send_header("Content-Length",str(len(body)))
        self.send_header("Cache-Control","no-store")
        self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("X-Frame-Options","DENY")
        self.send_header("Referrer-Policy","no-referrer")
        self.send_header("Content-Security-Policy","default-src 'none'; style-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
        self.send_header("Connection","close")
        if challenge:
            self.send_header("WWW-Authenticate",'Basic realm="EveSite Forge operator", charset="UTF-8"')
        if status==405:
            self.send_header("Allow","GET")
        self.end_headers()
        if self.command!="HEAD":
            self.wfile.write(body)
        self.close_connection=True

    def boundary(self):
        if self.headers.get_all("Host") != [self.server.host_header]:
            self.reply(400,b"Invalid host","text/plain; charset=utf-8")
            return False
        origin=self.headers.get_all("Origin")
        fetch=self.headers.get_all("Sec-Fetch-Site")
        if (origin is not None and origin!=[self.server.origin]) or (fetch is not None and fetch not in (["same-origin"],["none"])):
            self.reply(403,b"Cross-origin request refused","text/plain; charset=utf-8")
            return False
        if self.headers.get_all("Transfer-Encoding") is not None or self.headers.get_all("Content-Length") not in (None,["0"]):
            self.reply(400,b"Request body refused","text/plain; charset=utf-8")
            return False
        auth=self.headers.get_all("Authorization")
        valid=False
        if auth is not None and len(auth)==1 and len(auth[0])<=256 and auth[0].startswith("Basic "):
            try:
                decoded=base64.b64decode(auth[0][6:],validate=True)
                valid=hmac.compare_digest(hashlib.sha256(decoded).digest(),self.server.auth_digest)
            except (ValueError,binascii.Error):
                pass
        if not valid:
            self.reply(401,b"Operator authentication required","text/plain; charset=utf-8",challenge=True)
            return False
        return True

    def do_GET(self):
        if not self.boundary():
            return
        try:
            route,options=query(self.path)
        except (ValueError,TypeError,UnicodeError):
            self.reply(400,b"Invalid query","text/plain; charset=utf-8")
            return
        if route=="/style.css":
            self.reply(200,CSS.encode("utf-8"),"text/css; charset=utf-8")
            return
        if route not in ("/","/api/overview"):
            self.reply(404,b"Not found","text/plain; charset=utf-8")
            return
        try:
            data=self.server.dashboard.overview(**options)
            if route=="/api/overview":
                raw=json.dumps(data,ensure_ascii=True,sort_keys=True,separators=(",",":")).encode("utf-8")
                content="application/json; charset=utf-8"
            else:
                raw=render(data).encode("utf-8")
                content="text/html; charset=utf-8"
        except views.EXPECTED_ERRORS:
            self.reply(503,b"Console data unavailable","text/plain; charset=utf-8")
            return
        self.reply(200,raw,content)

    def refuse_method(self):
        if self.boundary():
            self.reply(405,b"Read-only console","text/plain; charset=utf-8")

    do_POST=do_PUT=do_PATCH=do_DELETE=do_HEAD=do_OPTIONS=refuse_method


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config",required=True,type=Path)
    parser.add_argument("--key-file",required=True,type=Path)
    parser.add_argument("--port",type=int,default=8765)
    args=parser.parse_args(argv)
    try:
        dashboard=views.Dashboard(load_json(views.private_file(args.config)))
        with ConsoleServer(dashboard,key_bytes(args.key_file),args.port) as server:
            print("Private operator console: "+server.origin,flush=True)
            server.serve_forever()
    except KeyboardInterrupt:
        return 0
    except views.EXPECTED_ERRORS as exc:
        print(f"console start rejected ({type(exc).__name__})",file=sys.stderr)
        return 1
    return 0


if __name__=="__main__":
    raise SystemExit(main())
