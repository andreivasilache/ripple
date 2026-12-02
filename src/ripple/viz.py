"""`ripple viz`: export the Relate graph as one self-contained, interactive HTML page.

No CDN and no build step: the page embeds the graph as JSON and a small force-directed
layout drawn on a canvas, so it opens offline from a file.
"""

from __future__ import annotations

import json
from pathlib import Path

import relate

from ripple import queries

NODES = "MATCH (n) RETURN elementId(n) AS id, labels(n) AS labels, properties(n) AS props"
EDGES = "MATCH (a)-[r]->(b) RETURN elementId(a) AS s, elementId(b) AS t, type(r) AS type, properties(r) AS props"

LABEL_KEYS = {
    "Repo": "name",
    "Module": "name",
    "Class": "qualname",
    "Function": "qualname",
    "Commit": "sha",
    "Author": "name",
}


def graph_data(conn: relate.Connection) -> dict:
    """Nodes and edges of the whole store as plain JSON-serializable data."""
    nodes = []
    for row in queries.run_cypher(conn, NODES, limit=100_000):
        label = row["labels"][0] if row["labels"] else "Node"
        props = row["props"]
        name = str(props.get(LABEL_KEYS.get(label, "name"), row["id"]))
        short = props.get("message") if label == "Commit" else name
        nodes.append({"id": row["id"], "label": label, "name": name, "short": _short(label, name, short), "props": props})
    edges = [
        {"s": r["s"], "t": r["t"], "type": r["type"], "props": r["props"]}
        for r in queries.run_cypher(conn, EDGES, limit=1_000_000)
    ]
    return {"nodes": nodes, "edges": edges}


def _short(label: str, name: str, extra: str | None) -> str:
    if label == "Commit":
        return (extra or name)[:28]
    if label in ("Function", "Class"):
        parts = name.split(".")
        return ".".join(parts[-2:]) if len(parts) > 1 and parts[-2][:1].isupper() else parts[-1]
    return name


def render_html(data: dict, title: str = "Ripple graph") -> str:
    payload = json.dumps(data, default=str).replace("</", "<\\/")
    return TEMPLATE.replace("__TITLE__", title).replace("__DATA__", payload)


def write_viz(conn: relate.Connection, out: Path, title: str = "Ripple graph") -> dict:
    """Write the HTML page to `out`; returns {"path", "nodes", "edges"}."""
    data = graph_data(conn)
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render_html(data, title), encoding="utf-8")
    return {"path": str(out), "nodes": len(data["nodes"]), "edges": len(data["edges"])}


TEMPLATE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
<style>
:root{--bg:#fafaf9;--panel:#ffffff;--ink:#1c1917;--muted:#78716c;--line:#e7e5e4;--edge:#a8a29e}
@media (prefers-color-scheme: dark){:root{--bg:#141413;--panel:#1d1c1a;--ink:#f5f5f4;--muted:#a8a29e;--line:#2e2c29;--edge:#6b6660}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.45 system-ui,-apple-system,Segoe UI,sans-serif;display:flex;height:100vh;overflow:hidden}
#side{width:320px;max-width:42vw;background:var(--panel);border-right:1px solid var(--line);padding:16px;overflow:auto;flex:none}
h1{font-size:17px;margin:0 0 2px}
.sub{color:var(--muted);font-size:12.5px;margin-bottom:12px}
input[type=search]{width:100%;padding:7px 9px;border:1px solid var(--line);border-radius:6px;background:var(--bg);color:var(--ink);font:inherit}
h2{font-size:11px;letter-spacing:.06em;text-transform:uppercase;color:var(--muted);margin:16px 0 6px}
label.row{display:flex;align-items:center;gap:7px;padding:2px 0;cursor:pointer}
.dot{width:10px;height:10px;border-radius:50%;display:inline-block;flex:none}
.bar{width:16px;height:3px;border-radius:2px;display:inline-block;flex:none}
.cnt{margin-left:auto;color:var(--muted);font-variant-numeric:tabular-nums}
#info{border-top:1px solid var(--line);margin-top:14px;padding-top:10px;font-size:13px}
#info code{font:12px ui-monospace,Menlo,monospace;word-break:break-all}
#info ul{margin:4px 0 8px;padding-left:18px}
.hint{color:var(--muted);font-size:12.5px}
#main{flex:1;position:relative;min-width:0}
canvas{display:block;width:100%;height:100%;cursor:grab}
#tip{position:absolute;pointer-events:none;background:var(--panel);border:1px solid var(--line);border-radius:6px;padding:4px 8px;font-size:12.5px;display:none;max-width:360px;word-break:break-all}
@media (max-width:640px){body{flex-direction:column}#side{width:100%;max-width:none;max-height:42vh;border-right:0;border-bottom:1px solid var(--line)}}
</style>
</head>
<body>
<div id="side">
  <h1>__TITLE__</h1>
  <div class="sub" id="counts"></div>
  <input type="search" id="q" placeholder="Find a function, module or author">
  <h2>Nodes</h2><div id="labels"></div>
  <h2>Relationships</h2><div id="types"></div>
  <div id="info"><span class="hint">Click a function to light up everything that depends on it. Drag to move, scroll to zoom.</span></div>
</div>
<div id="main"><canvas id="c"></canvas><div id="tip"></div></div>
<script id="data" type="application/json">__DATA__</script>
<script>
(function(){
const data = JSON.parse(document.getElementById('data').textContent);
const css = n => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
const COLORS = {Function:'#2f6fed',Module:'#e8890c',Class:'#8b5cf6',Commit:'#a8a29e',Author:'#16a34a',Repo:'#dc2626'};
const RADIUS = {Function:6,Module:8,Class:7,Commit:4,Author:9,Repo:10};
const ETYPES = {CALLS:'#2f6fed',EXERCISES:'#0d9488',IMPORTS:'#e8890c',INHERITS:'#8b5cf6',BLAMED_TO:'#a8a29e',AUTHORED_BY:'#16a34a',CHANGED:'#d6d3d1',DEFINES:'#d6d3d1',HAS_METHOD:'#d6d3d1',CONTAINS:'#d6d3d1'};
const DEFAULT_ON = new Set(['CALLS','EXERCISES','IMPORTS','INHERITS']);
const DEPTH_COLORS = ['#dc2626','#ea580c','#d97706','#ca8a04','#65a30d','#16a34a'];

const nodes = data.nodes.map((n,i)=>Object.assign({i,x:Math.cos(i*2.4)*(60+i*3),y:Math.sin(i*2.4)*(60+i*3),vx:0,vy:0},n));
const byId = new Map(nodes.map(n=>[n.id,n]));
const edges = data.edges.map(e=>({s:byId.get(e.s),t:byId.get(e.t),type:e.type,props:e.props})).filter(e=>e.s&&e.t);
const typeOn = {}; Object.keys(ETYPES).forEach(t=>typeOn[t]=DEFAULT_ON.has(t));
const labelOn = {}; Object.keys(COLORS).forEach(l=>labelOn[l]=(l==='Function'||l==='Module'||l==='Class'||l==='Author'));

const out = new Map(), inn = new Map();
nodes.forEach(n=>{out.set(n,[]);inn.set(n,[]);});
edges.forEach(e=>{out.get(e.s).push(e);inn.get(e.t).push(e);});

let sel=null, hoverN=null, depthOf=null, query='';
let view={x:0,y:0,k:1}, alpha=1;
const cv=document.getElementById('c'), ctx=cv.getContext('2d'), tip=document.getElementById('tip');

function visEdge(e){return typeOn[e.type]&&labelOn[e.s.label]&&labelOn[e.t.label];}
function visNode(n){
  if(!labelOn[n.label]) return false;
  return edges.some(e=>visEdge(e)&&(e.s===n||e.t===n)) || n===sel;
}
function matches(n){return query && (n.name.toLowerCase().includes(query));}

function buildSidebar(){
  document.getElementById('counts').textContent = nodes.length+' nodes · '+edges.length+' relationships';
  const lc={}, tc={};
  nodes.forEach(n=>lc[n.label]=(lc[n.label]||0)+1);
  edges.forEach(e=>tc[e.type]=(tc[e.type]||0)+1);
  const L=document.getElementById('labels'), T=document.getElementById('types');
  Object.keys(COLORS).filter(l=>lc[l]).forEach(l=>{
    const r=document.createElement('label'); r.className='row';
    r.innerHTML='<input type="checkbox" '+(labelOn[l]?'checked':'')+'><span class="dot" style="background:'+COLORS[l]+'"></span>'+l+'<span class="cnt">'+lc[l]+'</span>';
    r.firstChild.onchange=ev=>{labelOn[l]=ev.target.checked;alpha=.6;draw();};
    L.appendChild(r);
  });
  Object.keys(ETYPES).filter(t=>tc[t]).forEach(t=>{
    const r=document.createElement('label'); r.className='row';
    r.innerHTML='<input type="checkbox" '+(typeOn[t]?'checked':'')+'><span class="bar" style="background:'+ETYPES[t]+'"></span>'+t+'<span class="cnt">'+tc[t]+'</span>';
    r.firstChild.onchange=ev=>{typeOn[t]=ev.target.checked;alpha=.6;draw();};
    T.appendChild(r);
  });
  document.getElementById('q').oninput=ev=>{query=ev.target.value.trim().toLowerCase();draw();};
}

function resize(){
  const r=cv.getBoundingClientRect(), d=window.devicePixelRatio||1;
  cv.width=r.width*d; cv.height=r.height*d; ctx.setTransform(d,0,0,d,0,0);
  if(!resize.done){view.x=r.width/2; view.y=r.height/2; resize.done=true;}
  draw();
}

function tick(){
  const vn=nodes.filter(visNode), ve=edges.filter(visEdge);
  for(let i=0;i<vn.length;i++){
    const a=vn[i];
    for(let j=i+1;j<vn.length;j++){
      const b=vn[j]; let dx=a.x-b.x, dy=a.y-b.y, d2=dx*dx+dy*dy+.01;
      if(d2>90000) continue;
      const f=900/d2, d=Math.sqrt(d2); dx/=d; dy/=d;
      a.vx+=dx*f; a.vy+=dy*f; b.vx-=dx*f; b.vy-=dy*f;
    }
  }
  ve.forEach(e=>{
    const dx=e.t.x-e.s.x, dy=e.t.y-e.s.y, d=Math.sqrt(dx*dx+dy*dy)+.01, f=(d-70)*.02;
    e.s.vx+=dx/d*f; e.s.vy+=dy/d*f; e.t.vx-=dx/d*f; e.t.vy-=dy/d*f;
  });
  vn.forEach(n=>{
    n.vx-=n.x*.004; n.vy-=n.y*.004;
    if(n.fixed){n.vx=n.vy=0;return;}
    n.x+=n.vx*alpha; n.y+=n.vy*alpha; n.vx*=.6; n.vy*=.6;
  });
  alpha*=.985;
}

function worldToScreen(n){return [n.x*view.k+view.x, n.y*view.k+view.y];}
function dimmed(n){return depthOf && !depthOf.has(n);}

function draw(){
  const r=cv.getBoundingClientRect();
  ctx.clearRect(0,0,r.width,r.height);
  const edgeCol=css('--edge'), ink=css('--ink');
  edges.forEach(e=>{
    if(!visEdge(e)) return;
    const [x1,y1]=worldToScreen(e.s), [x2,y2]=worldToScreen(e.t);
    const hot = depthOf && depthOf.has(e.s) && depthOf.has(e.t) && e.type==='CALLS';
    ctx.globalAlpha = depthOf ? (hot?0.95:0.07) : 0.45;
    ctx.strokeStyle = hot ? '#dc2626' : (ETYPES[e.type]||edgeCol);
    ctx.lineWidth = hot?2:1;
    ctx.beginPath(); ctx.moveTo(x1,y1); ctx.lineTo(x2,y2); ctx.stroke();
    // arrow head
    const ang=Math.atan2(y2-y1,x2-x1), rr=(RADIUS[e.t.label]+1)*Math.sqrt(view.k);
    const ax=x2-Math.cos(ang)*rr, ay=y2-Math.sin(ang)*rr;
    ctx.beginPath(); ctx.moveTo(ax,ay);
    ctx.lineTo(ax-Math.cos(ang-.4)*7,ay-Math.sin(ang-.4)*7);
    ctx.lineTo(ax-Math.cos(ang+.4)*7,ay-Math.sin(ang+.4)*7);
    ctx.closePath(); ctx.fillStyle=ctx.strokeStyle; ctx.fill();
  });
  ctx.globalAlpha=1;
  nodes.forEach(n=>{
    if(!visNode(n)) return;
    const [x,y]=worldToScreen(n), rad=RADIUS[n.label]*Math.sqrt(view.k);
    const m=matches(n), dim=dimmed(n)||(query&&!m);
    ctx.globalAlpha=dim?0.12:1;
    ctx.fillStyle = depthOf && depthOf.has(n) && n!==sel ? DEPTH_COLORS[Math.min(depthOf.get(n),DEPTH_COLORS.length-1)] : COLORS[n.label];
    ctx.beginPath(); ctx.arc(x,y,rad,0,7); ctx.fill();
    if(n===sel||n===hoverN||m){ctx.lineWidth=2.5;ctx.strokeStyle=ink;ctx.stroke();}
    if(!dim && (view.k>1.15 || n===sel || n===hoverN || m || n.label==='Author' || n.label==='Module')){
      ctx.fillStyle=ink; ctx.font='11px system-ui,sans-serif'; ctx.fillText(n.short,x+rad+3,y+4);
    }
  });
  ctx.globalAlpha=1;
}

function pick(px,py){
  let best=null,bd=1e9;
  nodes.forEach(n=>{
    if(!visNode(n)) return;
    const [x,y]=worldToScreen(n), rad=RADIUS[n.label]*Math.sqrt(view.k)+4, d=Math.hypot(x-px,y-py);
    if(d<rad && d<bd){best=n;bd=d;}
  });
  return best;
}

// reverse CALLS closure: everything that (transitively) calls n
function callers(n){
  const depth=new Map([[n,0]]); let frontier=[n];
  while(frontier.length){
    const next=[];
    frontier.forEach(f=>inn.get(f).filter(e=>e.type==='CALLS').forEach(e=>{
      if(!depth.has(e.s)){depth.set(e.s,depth.get(f)+1);next.push(e.s);}
    }));
    frontier=next;
  }
  return depth;
}

function esc(s){return String(s).replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]));}
function list(items){return items.length?'<ul>'+items.map(i=>'<li>'+i+'</li>').join('')+'</ul>':'<div class="hint">none</div>';}

function select(n){
  sel=n; depthOf=null;
  const info=document.getElementById('info');
  if(!n){info.innerHTML='<span class="hint">Click a function to light up everything that depends on it.</span>';draw();return;}
  let h='<b>'+n.label+'</b><br><code>'+esc(n.name)+'</code>';
  if(n.label==='Function'){
    depthOf=callers(n);
    const up=[...depthOf.entries()].filter(([k])=>k!==n);
    const tests=up.filter(([k])=>k.props.is_test).length;
    const dyn=inn.get(n).filter(e=>e.type==='EXERCISES').map(e=>e.s);
    const authors=new Map();
    out.get(n).filter(e=>e.type==='BLAMED_TO').forEach(e=>{
      out.get(e.t).filter(x=>x.type==='AUTHORED_BY').forEach(x=>authors.set(x.t.name,(authors.get(x.t.name)||0)+(e.props.lines||0)));
    });
    h+='<h2>Impact (red = direct, fading = further away)</h2>'+up.length+' caller'+(up.length===1?'':'s')+', '+tests+' of them tests, up to '+Math.max(0,...up.map(([,d])=>d))+' hops';
    h+='<h2>Tests that executed it</h2>'+list(dyn.map(t=>'<code>'+esc(t.name)+'</code>'));
    h+='<h2>Reviewers (current lines)</h2>'+list([...authors.entries()].sort((a,b)=>b[1]-a[1]).map(([a,l])=>esc(a)+' — '+l+' lines'));
  } else {
    h+='<h2>Properties</h2>'+list(Object.entries(n.props).map(([k,v])=>esc(k)+': '+esc(v)));
  }
  info.innerHTML=h; draw();
}

let drag=null, pan=null, moved=false;
cv.addEventListener('mousedown',ev=>{
  const r=cv.getBoundingClientRect(), px=ev.clientX-r.left, py=ev.clientY-r.top, n=pick(px,py);
  moved=false;
  if(n){drag=n;n.fixed=true;} else pan={x:ev.clientX-view.x,y:ev.clientY-view.y};
  cv.style.cursor='grabbing';
});
window.addEventListener('mousemove',ev=>{
  const r=cv.getBoundingClientRect(), px=ev.clientX-r.left, py=ev.clientY-r.top;
  if(drag){moved=true;drag.x=(px-view.x)/view.k;drag.y=(py-view.y)/view.k;alpha=Math.max(alpha,.3);draw();return;}
  if(pan){moved=true;view.x=ev.clientX-pan.x;view.y=ev.clientY-pan.y;draw();return;}
  const n=(px>=0&&py>=0&&px<=r.width&&py<=r.height)?pick(px,py):null;
  if(n!==hoverN){hoverN=n;draw();}
  if(n){tip.style.display='block';tip.style.left=(px+14)+'px';tip.style.top=(py+14)+'px';tip.textContent=n.label+': '+n.name;}
  else tip.style.display='none';
});
window.addEventListener('mouseup',ev=>{
  const r=cv.getBoundingClientRect(), px=ev.clientX-r.left, py=ev.clientY-r.top;
  if(drag){drag.fixed=false; if(!moved) select(drag===sel?null:drag);}
  else if(pan&&!moved&&pick(px,py)===null) select(null);
  drag=pan=null; cv.style.cursor='grab';
});
cv.addEventListener('wheel',ev=>{
  ev.preventDefault();
  const r=cv.getBoundingClientRect(), px=ev.clientX-r.left, py=ev.clientY-r.top, f=Math.exp(-ev.deltaY*.0015);
  const k=Math.min(4,Math.max(.25,view.k*f)), s=k/view.k;
  view.x=px-(px-view.x)*s; view.y=py-(py-view.y)*s; view.k=k; draw();
},{passive:false});
window.addEventListener('resize',resize);
if(window.matchMedia) matchMedia('(prefers-color-scheme: dark)').addEventListener('change',draw);

buildSidebar(); resize();
// pre-settle the layout, then keep animating until it cools down
for(let i=0;i<250;i++) tick();
(function loop(){ if(alpha>.02){tick();draw();} requestAnimationFrame(loop); })();
})();
</script>
</body>
</html>
"""
