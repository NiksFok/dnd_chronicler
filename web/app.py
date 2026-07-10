"""Летописец — веб-морда загрузки записей сессий.

FastAPI на loopback; HTTPS даёт Caddy. Авторизация — форма + подписанная куки-сессия
(работает и в браузере, и в Telegram-вебвью, в отличие от HTTP Basic). Одноразовая
саморегистрация (/setup?token=) задаёт логин+пароль, после чего закрывается навсегда.
Приём нескольких тяжёлых файлов сессии → uploads/<slug>/session-NN/ + job.json → воркер.
"""
from __future__ import annotations
import os
import json
import time
import base64
import hmac
import hashlib
import secrets
import pathlib
import datetime as _dt
import yaml
from fastapi import FastAPI, UploadFile, File, Form, Request
from fastapi.responses import HTMLResponse, Response, JSONResponse, RedirectResponse

BASE = pathlib.Path(os.environ.get("CHRONICLER_HOME") or pathlib.Path(__file__).resolve().parent.parent)
VAULT = BASE / "vault"
UPLOADS = BASE / "uploads"
JOBS = BASE / "jobs"
REGISTRY = VAULT / "registry.yaml"
AUTH_FILE = pathlib.Path(__file__).resolve().parent / "auth.json"
SETUP_TOKEN = os.environ.get("SETUP_TOKEN", "")
SESSION_SECRET = os.environ.get("SESSION_SECRET", "")
COOKIE = "chr_sess"

app = FastAPI(title="Летописец — загрузка сессий")


# ---------- учётка + сессия ----------
def _hash(pw: str, salt: bytes) -> str:
    return hashlib.pbkdf2_hmac("sha256", pw.encode(), salt, 200_000).hex()


def is_configured() -> bool:
    return AUTH_FILE.exists()


def save_creds(user: str, pw: str) -> None:
    salt = secrets.token_bytes(16)
    AUTH_FILE.write_text(
        json.dumps({"user": user, "salt": salt.hex(), "hash": _hash(pw, salt)}), encoding="utf-8"
    )
    os.chmod(AUTH_FILE, 0o600)


def verify_login(user: str, pw: str) -> bool:
    if not is_configured():
        return False
    d = json.loads(AUTH_FILE.read_text(encoding="utf-8"))
    return hmac.compare_digest(_hash(pw, bytes.fromhex(d["salt"])), d["hash"]) and hmac.compare_digest(
        user, d["user"]
    )


def _sign(payload: str) -> str:
    return hmac.new(SESSION_SECRET.encode(), payload.encode(), hashlib.sha256).hexdigest()


def make_token(user: str) -> str:
    payload = base64.urlsafe_b64encode(f"{user}|{int(time.time()) + 30 * 86400}".encode()).decode()
    return f"{payload}.{_sign(payload)}"


def valid_token(tok: str | None) -> bool:
    if not tok or not SESSION_SECRET or "." not in tok:
        return False
    payload, sig = tok.rsplit(".", 1)
    if not hmac.compare_digest(_sign(payload), sig):
        return False
    try:
        _user, exp = base64.urlsafe_b64decode(payload).decode().split("|")
        return int(exp) > time.time()
    except Exception:
        return False


def _require(request: Request) -> Response | None:
    """None = доступ есть; иначе вернуть Response (на /login или 'не настроено')."""
    if not is_configured():
        return HTMLResponse(
            "<h2>Доступ ещё не настроен</h2><p>Открой одноразовую ссылку настройки от ассистента.</p>",
            status_code=503,
        )
    if valid_token(request.cookies.get(COOKIE)):
        return None
    return RedirectResponse("/login", status_code=303)


# ---------- данные ----------
def load_campaigns() -> list[dict]:
    try:
        return (yaml.safe_load(REGISTRY.read_text(encoding="utf-8")) or {}).get("campaigns") or []
    except Exception:
        return []


def _now() -> str:
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y%m%d-%H%M%S")


def _options(selected: str = "") -> str:
    camps = load_campaigns()
    if not camps:
        return '<option value="" disabled>нет кампаний — добавь в registry.yaml</option>'
    return "".join(
        f'<option value="{c["slug"]}"{" selected" if c["slug"] == selected else ""}>'
        f'{c.get("display_name", c["slug"])}</option>'
        for c in camps
    )


_CSS = """:root{color-scheme:dark}*{box-sizing:border-box}
body{font-family:system-ui,-apple-system,sans-serif;max-width:640px;margin:0 auto;padding:20px 16px 40px;background:#15171c;color:#e7e9ee}
h1{font-size:22px;margin:.2em 0 .5em}.sub{color:#9aa0ad;font-size:14px;margin-bottom:20px;line-height:1.5}
label{display:block;margin:18px 0 7px;font-size:15px;color:#c7ccd6;font-weight:500}
select,input[type=text],input[type=number],input[type=password],textarea{width:100%;padding:15px;border-radius:12px;border:1px solid #2c3038;background:#1d2027;color:#e7e9ee;font-size:16px}
textarea{min-height:70px;resize:vertical}
.filebtn{display:block;padding:22px 16px;border:2px dashed #4a4f5c;border-radius:14px;text-align:center;color:#b9bfca;font-size:16px;font-weight:600;background:#1a1d24;cursor:pointer}
.filebtn:active{background:#22262f}
button{margin-top:22px;width:100%;padding:17px;border:0;border-radius:14px;background:#6c5ce7;color:#fff;font-size:17px;font-weight:600}
button:disabled{opacity:.6}button:active{background:#5a4bd0}
.note{margin-top:16px;font-size:13px;color:#7d8390;line-height:1.55}
.panel{margin-top:20px;padding:18px;border:1px solid #2c3038;border-radius:14px;background:#1a1d24}
.barwrap{height:14px;background:#262a33;border-radius:8px;overflow:hidden;margin:12px 0}
.bar{height:100%;width:0;background:linear-gradient(90deg,#6c5ce7,#8e7cff);transition:width .2s}
.muted{color:#9aa0ad;font-size:14px;line-height:1.5}.big{font-size:16px;margin-bottom:4px}
.flist{margin-top:10px;font-size:14px;color:#c7ccd6}.flist div{padding:3px 0}
.spin{display:inline-block;width:16px;height:16px;border:3px solid #3a3f4a;border-top-color:#8e7cff;border-radius:50%;animation:sp 1s linear infinite;vertical-align:-3px;margin-right:8px}
@keyframes sp{to{transform:rotate(360deg)}}.err{color:#ff8a8a}
a{color:#8e7cff}"""

PAGE = """<!doctype html><html lang=ru><head><meta charset=utf-8>
<meta name=viewport content="width=device-width, initial-scale=1, maximum-scale=1"><title>Летописец — загрузка</title>
<style>{css}</style></head><body>
<h1>📜 Летописец — загрузка сессии</h1>
<div class=sub>Залей записи с диктофона. Можно выбрать <b>сразу несколько файлов</b> одной сессии — транскрибация и разбор автоматически.</div>
<form id=f>
 <label>Кампания</label><select name=slug required>{options}</select>
 <label>Номер сессии</label><input name=session type=number min=1 inputmode=numeric placeholder="например, 7" required>
 <label>Кто реально был на сессии (необязательно)</label>
 <textarea name=roster placeholder="напр.: Аня, Борис, Вика; без Глеба"></textarea>
 <label>Файлы записи</label>
 <label class=filebtn for=files>📎 Выбрать файлы<br><span style="font-weight:400;font-size:13px;color:#8b91a0">можно отметить несколько разом</span></label>
 <input id=files name=files type=file multiple accept="audio/*,.txt,.md" required style="position:absolute;left:-9999px">
 <div id=flist class=flist></div>
 <button id=btn type=submit>Загрузить и разобрать</button>
</form>
<div id=upbox class=panel style="display:none">
 <div class=big id=uptitle>Загрузка…</div>
 <div class=barwrap><div id=bar class=bar></div></div>
 <div class=muted id=uptext></div>
</div>
<div id=statusbox class=panel style="display:none">
 <div class=big id=stext><span class=spin></span>Проверяю статус…</div>
 <div class=muted id=ssub></div>
</div>
<div class=note>Файлы тяжёлые — заливка может занять время. Не закрывай вкладку, пока идёт загрузка. Статус и саммари придут в Telegram.</div>
<script>
const f=document.getElementById('f'),btn=document.getElementById('btn'),filesEl=document.getElementById('files');
const flist=document.getElementById('flist');
const upbox=document.getElementById('upbox'),bar=document.getElementById('bar'),uptext=document.getElementById('uptext'),uptitle=document.getElementById('uptitle');
const sbox=document.getElementById('statusbox'),stext=document.getElementById('stext'),ssub=document.getElementById('ssub');
const MB=b=>(b/1048576).toFixed(1)+' МБ';
filesEl.addEventListener('change',()=>{ const fs=filesEl.files;
 if(!fs.length){flist.innerHTML='';return;}
 let tot=0,h='<b>Выбрано: '+fs.length+'</b>'; for(const x of fs){tot+=x.size; h+='<div>• '+x.name+' — '+MB(x.size)+'</div>';}
 h+='<div class=muted>Итого: '+MB(tot)+'</div>'; flist.innerHTML=h;
});
f.addEventListener('submit',e=>{ e.preventDefault();
 if(!filesEl.files.length){return;}
 const fd=new FormData(f); btn.disabled=true; upbox.style.display='block';
 uptitle.textContent='Загрузка '+filesEl.files.length+' файл(ов)…';
 const xhr=new XMLHttpRequest(); xhr.open('POST','/upload');
 xhr.upload.onprogress=ev=>{ if(ev.lengthComputable){ const p=Math.round(ev.loaded/ev.total*100);
   bar.style.width=p+'%'; uptext.textContent=p+'%  ('+MB(ev.loaded)+' / '+MB(ev.total)+')'; }};
 xhr.onload=()=>{ if(xhr.status===200){ const r=JSON.parse(xhr.responseText);
   uptitle.textContent='✅ Файлы загружены'; bar.style.width='100%'; uptext.textContent=r.files+' файл(ов) приняты';
   f.style.display='none'; startPoll(r.job_id);
 } else if(xhr.status===303||xhr.status===401){ location.href='/login'; }
 else { uptitle.innerHTML='<span class=err>Ошибка загрузки ('+xhr.status+')</span>'; btn.disabled=false; }};
 xhr.onerror=()=>{ uptitle.innerHTML='<span class=err>Сеть оборвалась — попробуй ещё раз (лучше по Wi-Fi)</span>'; btn.disabled=false; };
 xhr.send(fd);
});
function startPoll(id){ sbox.style.display='block'; const active=['queued','transcribing','transcribed'];
 const tick=()=>fetch('/status/'+id).then(r=>r.json()).then(j=>{ stext.innerHTML=label(j); ssub.textContent=sub(j);
   if(active.includes(j.status)) setTimeout(tick,3000);
 }).catch(()=>setTimeout(tick,5000)); tick();
}
function label(j){ const sp='<span class=spin></span>';
 if(j.status==='queued') return sp+'В очереди на транскрибацию…';
 if(j.status==='transcribing') return sp+'Транскрибирую файл '+(j.done||0)+'/'+(j.total||'?')+'…';
 if(j.status==='transcribed') return sp+'Транскрибация готова, передаю Летописцу…';
 if(j.status==='parsing') return '✅ Готово! Летописец разбирает сессию.';
 if(j.status==='error') return '<span class=err>⚠️ Ошибка транскрибации</span>';
 return j.status;
}
function sub(j){
 if(j.status==='transcribing'&&j.current) return 'Сейчас: '+j.current;
 if(j.status==='parsing') return 'Саммари и разбор по ролям придут в Telegram.';
 if(j.status==='error') return 'Загляни в Telegram — там детали.';
 return '';
}
</script></body></html>"""

LOGIN_PAGE = """<!doctype html><html lang=ru><head><meta charset=utf-8>
<meta name=viewport content="width=device-width, initial-scale=1, maximum-scale=1"><title>Летописец — вход</title>
<style>{css}</style></head><body>
<h1>📜 Летописец</h1><div class=sub>Войди, чтобы загрузить записи сессии.</div>
{flash}
<form method=post action=/login>
 <label>Логин</label><input name=username type=text required autocomplete=username autocapitalize=none>
 <label>Пароль</label><input name=password type=password required autocomplete=current-password>
 <button type=submit>Войти</button>
</form></body></html>"""

SETUP_PAGE = """<!doctype html><html lang=ru><head><meta charset=utf-8>
<meta name=viewport content="width=device-width, initial-scale=1, maximum-scale=1"><title>Летописец — настройка</title>
<style>{css}</style></head><body>
<h1>🔐 Регистрация доступа</h1>
<div class=sub>Задай свои логин и пароль. Это одноразовая настройка — после неё регистрация закроется навсегда.</div>
{flash}
<form method=post action="/setup?token={token}">
 <label>Логин</label><input name=username type=text required autocomplete=username autocapitalize=none>
 <label>Пароль</label><input name=password type=password required minlength=8 autocomplete=new-password>
 <label>Повтори пароль</label><input name=password2 type=password required minlength=8 autocomplete=new-password>
 <button type=submit>Зарегистрировать и закрыть доступ</button>
</form>
<div class=note>Пароль хранится только в виде хэша (PBKDF2). Минимум 8 символов.</div>
</body></html>"""


def _render(tpl: str, **kw) -> str:
    out = tpl.replace("{css}", _CSS)
    for k, v in kw.items():
        out = out.replace("{" + k + "}", v)
    return out


# ---------- маршруты ----------
@app.get("/", response_class=HTMLResponse)
def index(request: Request):
    if (resp := _require(request)) is not None:
        return resp
    return HTMLResponse(_render(PAGE, options=_options()))


@app.get("/login", response_class=HTMLResponse)
def login_get():
    if not is_configured():
        return HTMLResponse("<h2>Доступ ещё не настроен</h2>", status_code=503)
    return HTMLResponse(_render(LOGIN_PAGE, flash=""))


@app.post("/login")
def login_post(username: str = Form(...), password: str = Form(...)):
    if verify_login(username.strip(), password):
        resp = RedirectResponse("/", status_code=303)
        resp.set_cookie(COOKIE, make_token(username.strip()), max_age=30 * 86400,
                        httponly=True, secure=True, samesite="lax")
        return resp
    flash = '<div class=panel style="border-color:#6b2c2c;color:#ff8a8a">Неверный логин или пароль.</div>'
    return HTMLResponse(_render(LOGIN_PAGE, flash=flash), status_code=401)


@app.get("/setup", response_class=HTMLResponse)
def setup_get(token: str = ""):
    if is_configured():
        return HTMLResponse("<h2>Регистрация закрыта</h2>", status_code=410)
    if not SETUP_TOKEN or not hmac.compare_digest(token, SETUP_TOKEN):
        return HTMLResponse("<h2>Нет доступа к настройке</h2>", status_code=403)
    return HTMLResponse(_render(SETUP_PAGE, token=token, flash=""))


@app.post("/setup", response_class=HTMLResponse)
def setup_post(token: str = "", username: str = Form(...), password: str = Form(...), password2: str = Form(...)):
    if is_configured():
        return HTMLResponse("<h2>Регистрация закрыта</h2>", status_code=410)
    if not SETUP_TOKEN or not hmac.compare_digest(token, SETUP_TOKEN):
        return HTMLResponse("<h2>Нет доступа к настройке</h2>", status_code=403)
    if password != password2 or len(password) < 8 or not username.strip():
        flash = '<div class=panel style="border-color:#6b2c2c;color:#ff8a8a">Пароли не совпадают или короче 8 символов.</div>'
        return HTMLResponse(_render(SETUP_PAGE, token=token, flash=flash), status_code=400)
    save_creds(username.strip(), password)
    return HTMLResponse('<h2>✅ Готово</h2><p>Учётка создана. Открой <a href="/login">вход</a>.</p>')


@app.post("/upload")
async def upload(
    request: Request,
    slug: str = Form(...),
    session: int = Form(...),
    roster: str = Form(""),
    files: list[UploadFile] = File(...),
):
    if (resp := _require(request)) is not None:
        return resp
    sess = f"session-{int(session):02d}"
    dest = UPLOADS / slug / sess
    dest.mkdir(parents=True, exist_ok=True)
    saved = []
    for fobj in files:
        name = pathlib.Path(fobj.filename or "file").name
        out = dest / name
        with out.open("wb") as w:
            while chunk := await fobj.read(1024 * 1024):
                w.write(chunk)
        saved.append({"name": name, "bytes": out.stat().st_size})

    job = {
        "id": f"{slug}-{sess}-{_now()}", "slug": slug, "session": int(session),
        "roster": roster.strip(), "files": saved, "dir": str(dest),
        "status": "queued", "created": _now(),
    }
    JOBS.mkdir(parents=True, exist_ok=True)
    (JOBS / f"{job['id']}.json").write_text(json.dumps(job, ensure_ascii=False, indent=2), encoding="utf-8")
    return JSONResponse({"ok": True, "job_id": job["id"], "files": len(saved)})


@app.get("/status/{job_id}")
def status(request: Request, job_id: str):
    if (resp := _require(request)) is not None:
        return resp
    if "/" in job_id or ".." in job_id:
        return JSONResponse({"status": "error"}, status_code=400)
    p = JOBS / f"{job_id}.json"
    if not p.exists():
        return JSONResponse({"status": "error", "detail": "not found"}, status_code=404)
    j = json.loads(p.read_text(encoding="utf-8"))
    return JSONResponse({
        "status": j.get("status"), "done": j.get("done", 0),
        "total": j.get("total", len(j.get("files", []))), "current": j.get("current", ""),
        "session": j.get("session"), "slug": j.get("slug"),
    })


@app.get("/healthz")
def healthz() -> dict:
    return {"ok": True, "configured": is_configured(), "campaigns": len(load_campaigns())}
