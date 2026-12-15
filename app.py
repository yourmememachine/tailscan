"""TailScan server (stdlib only).

Serves the dashboard and the JSON API the dashboard runs on. The
CoinGecko key stays server-side; every payload carries its data source
and fetch time so nothing on screen can pretend to be fresher than it is.

Usage: python3 app.py [--port 8790]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from tailscan.client import Client
from tailscan.model import parse_pools, parse_pool
from tailscan.risk import assess

CLIENT = Client()
CACHE_LOCK = threading.Lock()


def _now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def slippage_hint(pool):
    """Plain-language price-impact caution for the trade handoff."""
    if pool.reserve_usd is None or pool.reserve_usd < 5_000:
        return ("Very thin pool (under $5k reserve): any trade moves the "
                "price hard — small size and a strict slippage cap.")
    if pool.change_h1 is not None and abs(pool.change_h1) > 75:
        return ("Extreme 1h volatility: spreads are likely wide — check "
                "the live quote impact before signing anything.")
    if pool.reserve_usd < 50_000:
        return ("Thin pool: expect visible price impact on modest sizes — "
                "check the live quote before confirming.")
    return "Depth is workable for this tier; still confirm the live quote."


def verdict_for(report):
    """One plain-language line: the band, then the signals driving it.

    The weakest signals (by share of their weight earned) lead, because
    for a risk screener the drag is the story; a clean pool instead names
    its strongest evidence. Deterministic — same report, same line, on
    the dashboard, the API and the MCP payload alike.
    """
    if not report.signals:
        return f"{report.band} — no signal data available for this pool"
    ranked = sorted(report.signals,
                    key=lambda s: (s.points / s.weight if s.weight else 1.0,
                                   s.weight))
    weak = [s for s in ranked if s.points < 0.6 * s.weight][:2]
    if weak:
        drivers = "; ".join(s.note for s in weak)
        return f"{report.band} — {drivers}"
    best = ranked[-1]
    return f"{report.band} — no weak signal; strongest: {best.name.lower()} " \
           f"({best.value})"


def report_dict(pool, report):
    return {
        "pool": pool.address,
        "name": pool.name,
        "dex": pool.dex,
        "verdict": verdict_for(report),
        "token": pool.base_token,
        "price_usd": pool.price_usd,
        "liquidity_usd": pool.reserve_usd,
        "fdv_usd": pool.fdv_usd,
        "market_cap_usd": pool.market_cap_usd,
        "volume_h24": pool.volume_h24,
        "change_h1": pool.change_h1,
        "change_h24": pool.change_h24,
        "age_hours": (round(pool.age_hours(), 1)
                      if pool.age_hours() is not None else None),
        "score": report.score,
        "band": report.band,
        "coverage": report.coverage,
        "signals_present": len(report.signals),
        "slippage_hint": slippage_hint(pool),
        "signals": [
            {"name": s.name, "value": s.value, "points": s.points,
             "weight": s.weight, "note": s.note}
            for s in report.signals
        ],
        "missing": list(report.missing),
        "links": {
            "jupiter": (f"https://jup.ag/swap/SOL-{pool.base_token}"
                        if pool.base_token else None),
            "solscan": (f"https://solscan.io/token/{pool.base_token}"
                        if pool.base_token else None),
        },
    }


def fetch_view(view):
    """Return (reports, skipped) for a discovery view."""
    if view == "trending":
        pools, skipped = parse_pools(CLIENT.trending_pools())
    elif view == "new":
        pools, skipped = parse_pools(CLIENT.new_pools())
    elif view in ("gainers", "graduating"):
        pools, skipped = [], 0
        for payload in (CLIENT.trending_pools(), CLIENT.new_pools()):
            ps, sk = parse_pools(payload)
            pools.extend(ps)
            skipped += sk
        seen, merged = set(), []
        for p in pools:
            if p.address not in seen:
                seen.add(p.address)
                merged.append(p)
        pools = merged
    else:
        raise ValueError(f"unknown view {view!r}")
    out = []
    for p in pools:
        r = assess(p)
        if view == "graduating":
            age = p.age_hours()
            if not (p.reserve_usd and p.reserve_usd >= 50_000
                    and age is not None and age <= 24 * 7
                    and r.band != "High-risk"):
                continue
        out.append(report_dict(p, r))
    if view == "gainers":
        out.sort(key=lambda d: (d["change_h24"] is not None,
                                d["change_h24"] or 0), reverse=True)
    elif view == "graduating":
        out.sort(key=lambda d: d["liquidity_usd"] or 0, reverse=True)
    else:
        out.sort(key=lambda d: d["score"], reverse=True)
    return out, skipped


def mcp_token_report(pool_address, token_address):
    """The exact payload the MCP server's token_report tool returns."""
    payload = CLIENT._get(
        f"/onchain/networks/solana/pools/{pool_address}", "token")
    pool = parse_pool(payload["data"])
    report = assess(pool)
    body = report_dict(pool, report)
    return {
        "tool": "token_report",
        "arguments": {"pool": pool_address, "token": token_address},
        "result": body,
        "source": CLIENT.source,
        "fetched_at": _now_iso(),
    }


def token_detail(pool_address, token_address):
    detail = mcp_token_report(pool_address, token_address)
    result = {"report": detail["result"], "mcp_payload": detail,
              "source": CLIENT.source, "fetched_at": _now_iso(),
              "ohlcv": None, "holders": None, "trades": None,
              "token_info": None, "concentration_warning": None}
    try:
        raw = CLIENT.pool_ohlcv(pool_address)
        attrs = ((raw.get("data") or {}).get("attributes") or {})
        result["ohlcv"] = attrs.get("ohlcv_list")
    except Exception:
        result["ohlcv"] = None
    if token_address:
        try:
            raw = CLIENT.top_holders(token_address)
            rows = raw.get("data") or []
            top = []
            total_share = 0.0
            for row in rows[:10]:
                a = row.get("attributes") or {}
                share = a.get("percentage")
                if share is not None:
                    total_share += float(share)
                top.append({"address": a.get("address"),
                            "percentage": share,
                            "tag": a.get("wallet_tag")})
            result["holders"] = {"top10_share_pct": round(total_share, 2),
                                 "top": top}
            if total_share >= 50.0:
                result["concentration_warning"] = (
                    f"Top-10 holders control {total_share:.0f}% of supply — "
                    "a small group can move or exit this market at once.")
        except Exception:
            result["holders"] = None
    try:
        raw = CLIENT.pool_trades(pool_address)
        rows = raw.get("data") or []
        vols, makers = [], set()
        for row in rows:
            a = row.get("attributes") or {}
            v = a.get("volume_in_usd")
            if v is not None:
                vols.append(float(v))
            m = a.get("tx_from_address")
            if m:
                makers.add(m)
        if vols:
            total = sum(vols)
            result["trades"] = {
                "sampled": len(vols),
                "largest_trade_share_pct": (
                    round(100.0 * max(vols) / total, 1) if total else None),
                "unique_makers": len(makers) if makers else None,
            }
    except Exception:
        result["trades"] = None
    if token_address:
        try:
            raw = CLIENT.token_info(token_address)
            attrs = ((raw.get("data") or {}).get("attributes") or {})
            result["token_info"] = {
                "name": attrs.get("name"),
                "symbol": attrs.get("symbol"),
                "gt_score": attrs.get("gt_score"),
            }
        except Exception:
            result["token_info"] = None
    return result


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _json(self, obj, status=200):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        try:
            if u.path == "/":
                body = PAGE.encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif u.path == "/health":
                self._json({"ok": True, "source": CLIENT.source,
                            "time": _now_iso()})
            elif u.path == "/api/pools":
                view = q.get("view", ["trending"])[0]
                rows, skipped = fetch_view(view)
                self._json({"view": view, "pools": rows, "skipped": skipped,
                            "source": CLIENT.source, "fetched_at": _now_iso()})
            elif u.path == "/api/mcp_screen":
                view = q.get("view", ["trending"])[0]
                rows, skipped = fetch_view(view)
                self._json({"tool": "screen_pools",
                            "arguments": {"view": view},
                            "result": {"pools": rows, "skipped": skipped},
                            "source": CLIENT.source,
                            "fetched_at": _now_iso()})
            elif u.path == "/api/calibration":
                from tailscan.calibration import case_studies
                self._json(case_studies())
            elif u.path == "/api/token":
                pool = q.get("pool", [None])[0]
                token = q.get("token", [None])[0]
                if not pool:
                    self._json({"error": "pool parameter required"}, 400)
                    return
                self._json(token_detail(pool, token))
            else:
                self._json({"error": "not found"}, 404)
        except ValueError as exc:
            self._json({"error": str(exc)}, 400)
        except Exception as exc:  # upstream API failure etc.
            self._json({"error": f"upstream: {exc}"}, 502)


PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>TailScan — Solana long-tail token screener</title>
<script src="https://unpkg.com/lightweight-charts@4.2.0/dist/lightweight-charts.standalone.production.js"></script>
<style>
:root{color-scheme:dark}
body{margin:0;font-family:ui-sans-serif,system-ui,sans-serif;background:#0b0e13;color:#e6e9ee}
header{padding:20px 24px 8px}
h1{margin:0;font-size:26px}
.sub{color:#9aa4b2;margin-top:4px}
main{padding:12px 24px 32px}
.tabs{display:flex;gap:8px;flex-wrap:wrap;margin:12px 0}
.tabs button,.filters button{background:#161b24;color:#e6e9ee;border:1px solid #2a3242;border-radius:8px;padding:7px 14px;cursor:pointer}
.tabs button.on{border-color:#f5b942;color:#f5b942}
.filters{display:flex;gap:16px;flex-wrap:wrap;align-items:center;color:#9aa4b2;font-size:13px;margin-bottom:12px}
table{width:100%;border-collapse:collapse;font-size:14px}
th,td{padding:8px 10px;border-bottom:1px solid #1d232e;text-align:right}
th:first-child,td:first-child{text-align:left}
tr.row{cursor:pointer}
tr.row:hover{background:#12161f}
.badge{border-radius:6px;padding:2px 8px;font-size:12px;font-weight:600}
.Established{background:#12351f;color:#4ade80}
.Watch{background:#3a2f10;color:#f5b942}
.High-risk{background:#3d1620;color:#fb7185}
a{color:#7dd3fc}
.meta{color:#9aa4b2;font-size:12px;margin-top:10px}
#detail{margin-top:20px;background:#10141c;border:1px solid #232b3a;border-radius:12px;padding:16px;display:none}
.sig{width:100%}
.sig td{text-align:left}
pre{background:#0b0e13;border:1px solid #232b3a;border-radius:8px;padding:10px;overflow:auto;font-size:12px;max-height:300px}
.err{color:#fb7185}
</style></head><body>
<header>
<h1>TailScan</h1>
<div class="sub">See which new Solana tokens are real — every risk claim shows its numbers.</div>
</header>
<main>
<div class="tabs" id="tabs">
<button data-view="trending" class="on">Trending</button>
<button data-view="new">New pools</button>
<button data-view="gainers">Top gainers</button>
<button data-view="graduating">Graduating</button>
<button id="calib">Calibration</button>
</div>
<div id="calibration" style="display:none"></div>
<div class="filters">
<label>Min liquidity $<input id="minliq" type="number" value="0" step="5000" style="width:90px"></label>
<label>Max |24h change| %<input id="maxchg" type="number" value="10000" step="50" style="width:80px"></label>
<label>Band <select id="band"><option value="">All</option><option>Established</option><option>Watch</option><option>High-risk</option></select></label>
<label><input type="checkbox" id="nopara"> Hide parabolic (&gt;+500% 24h)</label>
<button id="apply">Apply filters</button>
<button id="clearf">Clear filters</button>
</div>
<div id="pinned" class="meta"></div>
<div id="summary" style="font-size:15px;margin-top:10px"></div>
<div id="status" class="meta"></div>
<table><thead><tr><th>Pool</th><th>Price</th><th data-sort="liquidity_usd" style="cursor:pointer">Liquidity ⇅</th><th data-sort="volume_h24" style="cursor:pointer">Vol 24h ⇅</th><th data-sort="change_h24" style="cursor:pointer">24h ⇅</th><th>Age</th><th data-sort="score" style="cursor:pointer">Score ⇅</th><th>Band</th><th>Trade</th></tr></thead>
<tbody id="rows"></tbody></table>
<div id="detail"></div>
<div class="meta">Scores are transparent heuristics from disclosed constants in the public repo — not financial advice. Data by CoinGecko API.</div>
</main>
<script>
let POOLS=[];
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const fmt$=v=>v==null?'—':'$'+Number(v).toLocaleString(undefined,{maximumFractionDigits:0});
const fmtP=v=>v==null?'—':'$'+Number(v).toPrecision(3);
async function load(view){
  document.getElementById('status').textContent='Loading live pools from CoinGecko… if the demo was idle, the first load can take up to a minute while the server wakes.';
  const r=await fetch('/api/pools?view='+view); const d=await r.json();
  if(d.error){document.getElementById('status').innerHTML='<span class="err">'+esc(d.error)+'</span>';return}
  POOLS=d.pools; render();
  const counts={}; POOLS.forEach(p=>counts[p.band]=(counts[p.band]||0)+1);
  const scores=POOLS.map(p=>p.score);
  document.getElementById('summary').innerHTML=POOLS.length?('<strong>'+POOLS.length+' pools screened</strong> · '
    +['Established','Watch','High-risk'].filter(b=>counts[b]).map(b=>counts[b]+' <span class="badge '+b+'">'+b+'</span>').join(' · ')
    +' · scores run '+Math.min(...scores)+'–'+Math.max(...scores)+' of 100'):'';
  document.getElementById('status').textContent=d.pools.length+' pools · source: '+d.source+' · fetched '+d.fetched_at+(d.skipped?' · '+d.skipped+' malformed records skipped':'');
}
let PINNED=new Set(JSON.parse(localStorage.getItem('tailscan_pinned')||'[]'));
function savePins(){localStorage.setItem('tailscan_pinned',JSON.stringify([...PINNED]))}
function renderPins(){
  document.getElementById('pinned').innerHTML=PINNED.size?('Pinned for comparison: '+[...PINNED].map(a=>{const p=POOLS.find(x=>x.pool===a);return p?(esc(p.name)+' — score '+p.score+' '+esc(p.band)+', liq '+fmt$(p.liquidity_usd)+', 24h '+(p.change_h24==null?'—':p.change_h24.toFixed(0)+'%')+', coverage '+p.signals_present+'/6'):esc(a)}).join(' &nbsp;|&nbsp; ')):'';
}
let SORT={key:null,asc:false};
function clearFilters(){document.getElementById('minliq').value=0;document.getElementById('maxchg').value=10000;document.getElementById('band').value='';document.getElementById('nopara').checked=false;render()}
function render(){
  const minliq=Number(document.getElementById('minliq').value)||0;
  const maxchg=Number(document.getElementById('maxchg').value)||1e9;
  const band=document.getElementById('band').value;
  const nopara=document.getElementById('nopara').checked;
  let rows=POOLS.filter(p=>(p.liquidity_usd||0)>=minliq && Math.abs(p.change_h24||0)<=maxchg && (!band||p.band===band) && (!nopara||(p.change_h24||0)<=500));
  if(SORT.key){rows=rows.slice().sort((a,b)=>{const x=a[SORT.key],y=b[SORT.key];if(x==null&&y==null)return 0;if(x==null)return 1;if(y==null)return -1;return SORT.asc?x-y:y-x})}
  if(!rows.length){document.getElementById('rows').innerHTML='<tr><td colspan="9" style="text-align:left">No pools match these filters. <button id="resetf">Reset filters</button></td></tr>';document.getElementById('resetf').onclick=clearFilters;renderPins();return}
  document.getElementById('rows').innerHTML=rows.map(p=>'<tr class="row" data-i="'+POOLS.indexOf(p)+'"><td><button class="pin" data-pool="'+esc(p.pool)+'" title="Pin for comparison">'+(PINNED.has(p.pool)?'★':'☆')+'</button> '+esc(p.name)+(p.verdict?'<div class="meta" style="margin:2px 0 0">'+esc(p.verdict)+'</div>':'')+'</td><td>'+fmtP(p.price_usd)+'</td><td>'+fmt$(p.liquidity_usd)+'</td><td>'+fmt$(p.volume_h24)+'</td><td>'+(p.change_h24==null?'—':p.change_h24.toFixed(0)+'%')+'</td><td>'+(p.age_hours==null?'—':p.age_hours<48?p.age_hours.toFixed(1)+'h':(p.age_hours/24).toFixed(1)+'d')+'</td><td>'+p.score+'</td><td><span class="badge '+esc(p.band)+'">'+esc(p.band)+'</span></td><td>'+(p.links.jupiter?'<a href="'+esc(p.links.jupiter)+'" target="_blank" rel="noopener">Jupiter</a>':'')+'</td></tr>').join('');
  document.querySelectorAll('tr.row').forEach(tr=>tr.onclick=()=>showDetail(POOLS[Number(tr.dataset.i)]));
  document.querySelectorAll('button.pin').forEach(b=>b.onclick=e=>{e.stopPropagation();const a=b.dataset.pool;PINNED.has(a)?PINNED.delete(a):PINNED.add(a);savePins();render()});
  renderPins();
}
async function showDetail(p){
  const d=document.getElementById('detail'); d.style.display='block';
  d.innerHTML='<h2>'+esc(p.name)+' — '+esc(p.band)+' ('+p.score+'/100)</h2><div class="meta">Loading evidence…</div>';
  const r=await fetch('/api/token?pool='+encodeURIComponent(p.pool)+'&token='+encodeURIComponent(p.token||'')); const t=await r.json();
  if(t.error){d.innerHTML='<span class="err">'+esc(t.error)+'</span>';return}
  const sig=t.report.signals.map(s=>'<tr><td>'+esc(s.name)+'</td><td>'+esc(s.value)+'</td><td>'+s.points+'/'+s.weight+'</td><td>'+esc(s.note)+'</td></tr>').join('');
  let holders='';
  if(t.holders){holders='<p>Top-10 holders control '+t.holders.top10_share_pct+'% of supply.</p>'}
  if(t.concentration_warning){holders+='<p class="err">'+esc(t.concentration_warning)+'</p>'}
  let trades='';
  if(t.trades){trades='<p class="meta">Recent trades sampled: '+t.trades.sampled+(t.trades.largest_trade_share_pct!=null?' · largest single trade is '+t.trades.largest_trade_share_pct+'% of sampled volume':'')+(t.trades.unique_makers!=null?' · '+t.trades.unique_makers+' distinct wallets':'')+'</p>'}
  let cov='<p class="meta">Signal coverage: '+p.signals_present+'/6 ('+Math.round(p.coverage*100)+'%)'+(p.signals_present<4?' — with fewer than 4 signals the score is scaled down, so thin data cannot inflate it':'')+'</p>';
  let tinfo='';
  if(t.token_info&&(t.token_info.name||t.token_info.symbol)){tinfo='<p class="meta">CoinGecko token record: '+esc(t.token_info.name||'')+(t.token_info.symbol?' ('+esc(t.token_info.symbol)+')':'')+(t.token_info.gt_score!=null?' · GT score '+t.token_info.gt_score:'')+'</p>'}
  d.innerHTML='<h2>'+esc(p.name)+' — '+esc(p.band)+' ('+p.score+'/100)</h2>'
    +(p.verdict?'<p style="margin:4px 0 10px">'+esc(p.verdict)+'</p>':'')
    +'<div id="chart" style="height:220px"></div>'
    +'<table class="sig"><thead><tr><th>Signal</th><th>Evidence</th><th>Points</th><th>Why</th></tr></thead><tbody>'+sig+'</tbody></table>'
    +holders+trades+cov+tinfo
    +(t.report.missing.length?'<p class="meta">Not available for this pool: '+esc(t.report.missing.join(', '))+'</p>':'')
    +'<p class="meta">Before trading: '+esc(p.slippage_hint||'')+'</p>'
    +'<p><a href="'+esc(p.links.jupiter||'#')+'" target="_blank" rel="noopener">Trade on Jupiter</a> · <a href="'+esc(p.links.solscan||'#')+'" target="_blank" rel="noopener">Inspect on Solscan</a></p>'
    +'<h3>What an AI agent sees (MCP) <button id="mcpT">token_report</button> <button id="mcpS">screen_pools</button></h3><pre id="mcpjson">'+esc(JSON.stringify(t.mcp_payload,null,2))+'</pre>'
    +'<div class="meta">Source: '+esc(t.source)+' · fetched '+esc(t.fetched_at)+'</div>';
  document.getElementById('mcpT').onclick=()=>{document.getElementById('mcpjson').textContent=JSON.stringify(t.mcp_payload,null,2)};
  document.getElementById('mcpS').onclick=async()=>{const r=await fetch('/api/mcp_screen?view=trending');const s=await r.json();document.getElementById('mcpjson').textContent=JSON.stringify(s,null,2)};
  if(t.ohlcv&&t.ohlcv.length){
    const chart=LightweightCharts.createChart(document.getElementById('chart'),{layout:{background:{color:'#10141c'},textColor:'#e6e9ee'},width:document.getElementById('chart').clientWidth,height:220});
    const s=chart.addCandlestickSeries();
    s.setData(t.ohlcv.map(c=>({time:c[0],open:c[1],high:c[2],low:c[3],close:c[4]})));
  }
}
document.querySelectorAll('#tabs button[data-view]').forEach(b=>b.onclick=()=>{document.querySelectorAll('#tabs button').forEach(x=>x.classList.remove('on'));b.classList.add('on');document.getElementById('calibration').style.display='none';load(b.dataset.view)});
document.getElementById('calib').onclick=async()=>{
  document.querySelectorAll('#tabs button').forEach(x=>x.classList.remove('on'));
  document.getElementById('calib').classList.add('on');
  const box=document.getElementById('calibration'); box.style.display='block'; box.innerHTML='Loading…';
  const r=await fetch('/api/calibration'); const d=await r.json();
  const card=c=>'<h3>'+esc(c.name)+' — '+c.score+'/100 <span class="badge '+esc(c.band)+'">'+esc(c.band)+'</span></h3><table class="sig"><tbody>'+c.signals.map(s=>'<tr><td>'+esc(s.name)+'</td><td>'+esc(s.value)+'</td><td>'+s.points+'/'+s.weight+'</td><td>'+esc(s.note)+'</td></tr>').join('')+'</tbody></table>';
  box.innerHTML='<h2>Calibration — real pools, captured '+esc(d.captured_at)+'</h2><p class="meta">Real long-tail pools captured from the live API and scored by this exact engine as of the capture moment. The same constants produce both ends.</p><h2>Strongest</h2>'+d.strongest.map(card).join('')+'<h2>Weakest</h2>'+d.weakest.map(card).join('');
};
document.getElementById('apply').onclick=render;
document.getElementById('clearf').onclick=clearFilters;
document.querySelectorAll('th[data-sort]').forEach(th=>th.onclick=()=>{const k=th.dataset.sort;if(SORT.key===k){SORT.asc=!SORT.asc}else{SORT={key:k,asc:false}}render()});
load('trending');
</script>
</body></html>
"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int,
                    default=int(os.environ.get("PORT", "8790")))
    args = ap.parse_args()
    server = ThreadingHTTPServer(("0.0.0.0", args.port), Handler)
    print(f"listening {server.server_address[1]}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
