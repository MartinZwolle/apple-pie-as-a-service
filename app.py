import os, sqlite3, secrets, urllib.request, json
from contextlib import closing
from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse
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
    return f"""<!doctype html><html lang="nl"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Appeltaartcentrale</title><style>
    *{{box-sizing:border-box}}body{{margin:0;padding:24px 12px;background:repeating-conic-gradient(#f4c9c4 0% 25%,#fff5ed 0% 50%) 0 0/36px 36px;color:#513322;font-family:Georgia,serif}}main{{max-width:520px;margin:auto;background:#fff9e9;border:2px solid #a76b43;border-radius:20px;padding:24px;text-align:center;box-shadow:0 8px 30px #6334}}h1{{font-size:2rem}}.pie{{font-size:100px}}.credits{{display:grid;grid-template-columns:repeat(5,1fr);gap:8px;margin:20px 0}}.stamp{{border:2px dashed #718b32;border-radius:8px;padding:14px 0;font-weight:bold}}.used{{background:#ddd;color:#777;text-decoration:line-through}}button{{width:100%;padding:16px;border:0;border-radius:10px;background:#486b20;color:white;font:bold 18px Georgia;cursor:pointer;margin:6px 0}}.secondary{{background:#eee3cc;color:#513322;font-size:15px}}li{{text-align:left;margin:10px 0}}footer{{font-size:13px;margin-top:24px}}</style><main><h1>{escape(NAME)}’s Appeltaartcentrale</h1><div class="pie" role="img" aria-label="Appeltaart">🥧</div><p>Tien appeltaarten. On demand. Met liefde gebakken.</p><h2>{10-used} van 10 strippen over</h2><div class="credits">{stamps}</div>{piebutton}{testbutton}<h3>Incidenthistorie</h3><ul>{history}</ul><footer>Powered by love. Backed by infrastructure.</footer></main></html>"""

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
