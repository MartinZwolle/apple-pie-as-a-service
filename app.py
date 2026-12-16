import os, sqlite3, secrets, urllib.request, json
from contextlib import closing
from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from html import escape

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
DB = os.getenv("DB_PATH", "/data/pies.db")
ORIGIN = os.environ["PUBLIC_ORIGIN"].rstrip("/")
WEBHOOK = os.environ["HA_WEBHOOK_URL"]
NAME = os.getenv("RECIPIENT_NAME", "Appeltaartliefhebber")
os.makedirs(os.path.dirname(DB) or ".", exist_ok=True)
with closing(sqlite3.connect(DB)) as db:
    db.execute("CREATE TABLE IF NOT EXISTS orders (id INTEGER PRIMARY KEY, kind TEXT NOT NULL, created TEXT DEFAULT CURRENT_TIMESTAMP, delivered INTEGER DEFAULT 0, notified INTEGER DEFAULT 0)")
    if "slack_notified" not in [r[1] for r in db.execute("PRAGMA table_info(orders)")]:
        db.execute("ALTER TABLE orders ADD COLUMN slack_notified INTEGER DEFAULT 0")
    db.commit()

def authorize(request):
    user = request.headers.get("X-Authentik-Username", "")
    if not user or user not in os.environ["ALLOWED_USERS"].split(","):
        raise HTTPException(403)
    return user

def check_post(request):
    authorize(request)
    if request.headers.get("origin") != ORIGIN:
        raise HTTPException(403)

@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    user = authorize(request)
    with closing(sqlite3.connect(DB)) as db:
        rows = db.execute("SELECT id,kind,created,delivered,notified,slack_notified FROM orders ORDER BY id DESC").fetchall()
    used = sum(r[1]=="pie" for r in rows)
    tests = sum(r[1]=="test" for r in rows)
    stamps = "".join(f'<span class="stamp {"used" if i<used else ""}">{"✓" if i<used else i+1}</span>' for i in range(10))
    history = ""
    for i,k,d,done,sent,slack_sent in rows:
        status = "Test" if k=="test" else ("Gebakken" if done else "Aangevraagd")
        action = f'<form method="post" action="/deliver/{i}"><button>Gebakken!</button></form>' if user==os.getenv("BAKER_USER") and k=="pie" and not done else ""
        history += f'<li>PIE-{i:03d} · {status} · {escape(d)} UTC {"· Alarm niet bevestigd" if not sent else ""}{"· Slack niet bevestigd" if not slack_sent else ""}{action}</li>'
    piebutton = '<form method="post" action="/request/pie" onsubmit="return confirm(\'Een appeltaart bestellen?\')"><button>Ik wil appeltaart!</button></form>' if used<10 else '<p>Alle appeltaarten zijn besteld!</p>'
    testbutton = f'<form method="post" action="/request/test"><button class="secondary">Test het appeltaartalarm ({2-tests})</button></form>' if tests<2 else ""
    return f"""<!doctype html><html lang="nl"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Appeltaartcentrale</title><link rel="manifest" href="/manifest.webmanifest"><link rel="icon" href="/pie-192.png" type="image/png"><meta name="theme-color" content="#486b20"><style>
    *{{box-sizing:border-box}}body{{margin:0;padding:24px 12px;background:repeating-conic-gradient(#f4c9c4 0% 25%,#fff5ed 0% 50%) 0 0/36px 36px;color:#513322;font-family:Georgia,serif}}main{{max-width:520px;margin:auto;background:#fff9e9;border:2px solid #a76b43;border-radius:20px;padding:24px;text-align:center;box-shadow:0 8px 30px #6334}}h1{{font-size:2rem}}.pie{{font-size:100px}}.credits{{display:grid;grid-template-columns:repeat(5,1fr);gap:8px;margin:20px 0}}.stamp{{border:2px dashed #718b32;border-radius:8px;padding:14px 0;font-weight:bold}}.used{{background:#ddd;color:#777;text-decoration:line-through}}button{{width:100%;padding:16px;border:0;border-radius:10px;background:#486b20;color:white;font:bold 18px Georgia;cursor:pointer;margin:6px 0}}.secondary{{background:#eee3cc;color:#513322;font-size:15px}}li{{text-align:left;margin:10px 0}}footer{{font-size:13px;margin-top:24px}}</style><main><h1>{escape(NAME)}’s Appeltaartcentrale</h1><div class="pie" role="img" aria-label="Appeltaart">🥧</div><p>Tien appeltaarten. On demand. Met liefde gebakken.</p><h2>{10-used} van 10 strippen over</h2><div class="credits">{stamps}</div>{piebutton}{testbutton}<button id="install" class="secondary" hidden>Installeer de app</button><h3>Incidenthistorie</h3><ul>{history}</ul><footer>Powered by love. Backed by infrastructure.</footer></main><script>if('serviceWorker' in navigator) navigator.serviceWorker.register('/sw.js').catch(console.error); let installEvent; const installButton=document.getElementById('install'); window.addEventListener('beforeinstallprompt',e=>{{e.preventDefault();installEvent=e;installButton.hidden=false;}});installButton.addEventListener('click',async()=>{{if(installEvent){{await installEvent.prompt();installEvent=null;installButton.hidden=true;}}}});window.addEventListener('appinstalled',()=>{{installButton.hidden=true;}});</script></html>"""

@app.post("/request/{kind}")
def order(kind: str, request: Request):
    check_post(request)
    if kind not in ("pie","test"):
        raise HTTPException(404)
    with closing(sqlite3.connect(DB, timeout=15)) as db:
        db.execute("BEGIN IMMEDIATE")
        count = db.execute("SELECT COUNT(*) FROM orders WHERE kind=?", (kind,)).fetchone()[0]
        if count >= (10 if kind=="pie" else 2):
            raise HTTPException(409, "Geen credits meer")
        i = db.execute("INSERT INTO orders(kind) VALUES (?)", (kind,)).lastrowid
        remaining = 10-db.execute("SELECT COUNT(*) FROM orders WHERE kind='pie'").fetchone()[0]
        db.commit()
        payload = json.dumps({"incident":f"PIE-{i:03d}","test":kind=="test","remaining":remaining}).encode()
        try:
            with urllib.request.urlopen(urllib.request.Request(WEBHOOK,data=payload,headers={"Content-Type":"application/json"}),timeout=10) as response:
                if 200 <= response.status < 300:
                    db.execute("UPDATE orders SET notified=1 WHERE id=?", (i,))
                    db.commit()
        except Exception:
            pass
        try:
            label = "TEST – " if kind == "test" else ""
            message = f"🚨 {label}P1 – CRITICAL APPLE PIE SHORTAGE\nIncident: PIE-{i:03d}\nRemaining credits: {remaining}/10\n" + ("No actual apple pie is required to resolve this incident." if kind == "test" else "Required action: Bake apple pie. SLA: As soon as humanly possible.")
            slack_payload = json.dumps({"text": message}).encode()
            with urllib.request.urlopen(urllib.request.Request(os.environ["SLACK_WEBHOOK_URL"], data=slack_payload, headers={"Content-Type":"application/json"}), timeout=10) as response:
                if 200 <= response.status < 300:
                    db.execute("UPDATE orders SET slack_notified=1 WHERE id=?", (i,))
                    db.commit()
        except Exception:
            pass
    return RedirectResponse("/",303)

@app.post("/deliver/{i}")
def deliver(i: int, request: Request):
    check_post(request)
    if authorize(request)!=os.getenv("BAKER_USER"):
        raise HTTPException(403)
    with closing(sqlite3.connect(DB)) as db:
        db.execute("UPDATE orders SET delivered=1 WHERE id=? AND kind='pie'",(i,))
        db.commit()
    return RedirectResponse("/",303)

@app.get("/manifest.webmanifest")
def manifest(request: Request):
    return Response(json.dumps({"id":"/","name":"Appeltaartcentrale","short_name":"Appeltaart","start_url":"/","scope":"/","display":"standalone","background_color":"#fff9e9","theme_color":"#486b20","icons":[{"src":"/pie-192.png","sizes":"192x192","type":"image/png","purpose":"any"},{"src":"/pie-512.png","sizes":"512x512","type":"image/png","purpose":"any maskable"}]}),media_type="application/manifest+json")

@app.get("/pie-icon.svg")
@app.get("/pie-maskable.svg")
def icon(request: Request):
    return Response("""<svg xmlns="http://www.w3.org/2000/svg" width="512" height="512" viewBox="0 0 512 512"><rect width="512" height="512" fill="#fff1d5"/><g stroke="#85471e" stroke-width="9" stroke-linejoin="round"><path d="M105 260 L135 355 Q256 400 377 355 L407 260Z" fill="#b86b2e"/><ellipse cx="256" cy="254" rx="153" ry="92" fill="#eab15d"/><ellipse cx="256" cy="254" rx="130" ry="72" fill="#a95c28"/><g stroke="#f4c578" stroke-width="22"><path d="M154 220L280 322 M205 188L348 301 M275 185L381 260 M133 263L239 187 M169 306L322 190 M238 326L376 229"/></g></g></svg>""",media_type="image/svg+xml")

@app.get("/sw.js")
def worker():
    return Response("self.addEventListener('install',()=>self.skipWaiting());self.addEventListener('activate',e=>e.waitUntil(self.clients.claim()));self.addEventListener('fetch',()=>{});",media_type="application/javascript",headers={"Cache-Control":"no-cache"})

@app.get("/pie-{size}.png")
def png_icon(size: int):
    import struct, zlib, math
    if size not in (192,512):
        raise HTTPException(404)
    def pixel(x,y):
        x,y=x*512/size,y*512/size
        dx,dy=x-256,y-245
        if (dx/151)**2+((y-292)/88)**2<=1 and y>=245:
            color=(184,107,46)
        else:
            color=(255,241,213)
        if (dx/153)**2+(dy/92)**2<=1:
            color=(234,177,93)
            if (dx/130)**2+(dy/72)**2<=1:
                color=(169,92,40)
                if min((x+y)%65,65-(x+y)%65,(x-y)%65,65-(x-y)%65)<10:
                    color=(244,197,120)
        return bytes(color)
    raw=b"".join(b"\x00"+b"".join(pixel(x,y) for x in range(size)) for y in range(size))
    def chunk(tag,data):
        return struct.pack(">I",len(data))+tag+data+struct.pack(">I",zlib.crc32(tag+data)&0xffffffff)
    png=b"\x89PNG\r\n\x1a\n"+chunk(b"IHDR",struct.pack(">IIBBBBB",size,size,8,2,0,0,0))+chunk(b"IDAT",zlib.compress(raw))+chunk(b"IEND",b"")
    return Response(png,media_type="image/png",headers={"Cache-Control":"public, max-age=3600"})
