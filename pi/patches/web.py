"""Flask UI: scan page with live preview, a library of books, and a page view per book.

Run:  bookscanner web   then open http://<pi-ip>:8080
Three screens:
  /            Scan: live preview, the book being scanned, capture button, recent pages
  /library     Library: every book with cover, status, page count, search and filters
  /book/<id>   One book: edit its details, review and delete pages, resume scanning
"""
from __future__ import annotations

import io
import json
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Optional

import cv2
from flask import Flask, Response, abort, jsonify, redirect, render_template, request, send_file, url_for
from jinja2 import DictLoader

from . import cloud
from .camera.lensless import assess_frame, enhance_pinhole
from .export import export_books_csv, export_json, export_pages_csv
from .scanner import Scanner

BASE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{% block title %}Book scanner{% endblock %} · Crayons</title>
<style>
:root{--bg:#f6f3ee;--card:#fff;--ink:#1f2937;--muted:#6b7280;--line:#e5e1da;--accent:#e2574c;--accent-dark:#c3463c;--soft:#fde8e5;--ok:#16a34a;--warn:#b45309;--r:14px;--shadow:0 1px 2px rgba(0,0,0,.05),0 8px 24px rgba(31,41,55,.08)}
*{box-sizing:border-box}body{margin:0;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif;background:var(--bg);color:var(--ink);line-height:1.45}
a{color:inherit}
header.top{position:sticky;top:0;z-index:5;background:var(--card);border-bottom:1px solid var(--line);display:flex;align-items:center;gap:12px;padding:10px 16px;flex-wrap:wrap}
header.top .brand{font-weight:700;text-decoration:none}header.top .brand small{display:block;font-weight:400;color:var(--muted);font-size:12px;line-height:1.1}
nav.tabs{display:flex;gap:4px;margin-left:8px}nav.tabs a{text-decoration:none;padding:7px 12px;border-radius:999px;font-weight:600;font-size:14px;color:var(--muted)}nav.tabs a.on{background:var(--soft);color:var(--accent-dark)}
.cam{margin-left:auto;font-size:12px;color:var(--muted);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:100%}.cam .dot{display:inline-block;width:8px;height:8px;border-radius:50%;background:#9ca3af;margin-right:5px;vertical-align:middle}.cam.ok .dot{background:var(--ok)}.cam.warn .dot{background:var(--warn)}
main{max-width:1080px;margin:0 auto;padding:16px;display:grid;gap:16px}
.card{background:var(--card);border-radius:var(--r);box-shadow:var(--shadow);overflow:hidden}
.btn{display:inline-flex;align-items:center;justify-content:center;gap:6px;border:1px solid var(--line);background:var(--card);color:var(--ink);padding:10px 16px;border-radius:12px;cursor:pointer;font:inherit;font-weight:600;font-size:15px;text-decoration:none}
.btn:hover{background:#faf8f4}.btn.primary{background:var(--accent);border-color:var(--accent);color:#fff}.btn.primary:hover{background:var(--accent-dark)}.btn.danger{color:#b42318}.btn.small{padding:6px 10px;font-size:13px;border-radius:9px}.btn:disabled{opacity:.45;cursor:not-allowed}
.muted{color:var(--muted)}.chip{display:inline-block;font-size:12px;font-weight:600;padding:2px 9px;border-radius:999px;background:#eef2f7;color:#374151}.chip.scanning{background:#fff3c4;color:#7a5a00}.chip.done{background:#dcfce7;color:#166534}
input,select,textarea{font:inherit;padding:9px 10px;border:1px solid var(--line);border-radius:10px;background:#fff;width:100%}textarea{min-height:70px}
label.f{display:grid;gap:4px;font-size:13px;color:var(--muted);font-weight:600}
.toast{position:fixed;left:50%;bottom:24px;transform:translateX(-50%);background:var(--ink);color:#fff;padding:10px 16px;border-radius:999px;font-size:14px;opacity:0;transition:opacity .2s;z-index:30;pointer-events:none;max-width:90vw}.toast.show{opacity:1}
/* scan */
.scan{display:grid;grid-template-columns:3fr 2fr;gap:16px}@media(max-width:760px){.scan{grid-template-columns:1fr}}
.view{background:#111;aspect-ratio:4/3;position:relative}.view img{width:100%;height:100%;object-fit:contain;display:block}
.view .meter{position:absolute;left:10px;top:10px;background:rgba(0,0,0,.6);color:#fff;font-size:12px;padding:4px 9px;border-radius:999px}
.bar{display:flex;flex-wrap:wrap;gap:8px;padding:12px 16px;align-items:center}
.shutter{width:64px;height:64px;border-radius:50%;border:4px solid var(--ink);background:#fff;padding:4px;cursor:pointer}.shutter span{display:block;width:100%;height:100%;border-radius:50%;background:var(--accent)}.shutter:active span{transform:scale(.9)}.shutter:disabled{opacity:.4}
.book{padding:16px;display:grid;gap:12px;align-content:start}.book .head{display:flex;gap:12px;align-items:flex-start}.cover{width:72px;height:96px;border-radius:8px;object-fit:cover;background:#eee;border:1px solid var(--line);flex:none}.cover.empty{display:flex;align-items:center;justify-content:center;color:var(--muted);font-size:28px}
.book h2{margin:0;font-size:18px;line-height:1.25}.kv{font-size:13px;color:var(--muted)}.actions{display:flex;flex-wrap:wrap;gap:8px;align-items:center}
.strip{display:grid;grid-template-columns:repeat(auto-fill,minmax(84px,1fr));gap:8px}.strip .p{position:relative}.strip img{width:100%;aspect-ratio:3/4;object-fit:cover;border-radius:8px;border:1px solid var(--line);background:#fff;display:block}.strip .n{position:absolute;top:4px;left:4px;background:var(--ink);color:#fff;font-size:11px;font-weight:700;padding:1px 6px;border-radius:999px}
.empty{padding:28px 16px;text-align:center;color:var(--muted)}
/* library */
.tiles{display:grid;grid-template-columns:repeat(3,1fr);gap:12px}.tile{background:var(--card);border-radius:var(--r);box-shadow:var(--shadow);padding:14px 16px}.tile b{display:block;font-size:26px;line-height:1.1}.tile span{font-size:13px;color:var(--muted)}
.tools{display:flex;flex-wrap:wrap;gap:8px;align-items:center}.tools form{display:flex;gap:8px;flex:1;min-width:220px}.tools input{flex:1}
.filters{display:flex;gap:6px}.filters a{text-decoration:none;font-size:13px;font-weight:600;padding:6px 12px;border-radius:999px;color:var(--muted);background:var(--card);border:1px solid var(--line)}.filters a.on{background:var(--ink);color:#fff;border-color:var(--ink)}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(230px,1fr));gap:12px}
.bk{display:flex;gap:12px;padding:12px;text-decoration:none}.bk .cover{width:64px;height:86px}.bk .t{font-weight:700;line-height:1.2}.bk .s{font-size:13px;color:var(--muted);margin-top:2px}.bk .m{margin-top:auto;display:flex;flex-wrap:wrap;gap:6px;align-items:center;font-size:12px;color:var(--muted);padding-top:6px}
/* book page */
.detail{display:grid;grid-template-columns:2fr 3fr;gap:16px}@media(max-width:760px){.detail{grid-template-columns:1fr}}
.form{padding:16px;display:grid;gap:10px}.form .row{display:grid;grid-template-columns:1fr 1fr;gap:10px}
.pages{padding:16px}.pages h3{margin:0 0 10px;font-size:16px}
.pg{display:grid;grid-template-columns:repeat(auto-fill,minmax(130px,1fr));gap:10px}.pg .p{background:var(--bg);border-radius:10px;padding:6px;display:grid;gap:4px;font-size:12px}.pg img{width:100%;aspect-ratio:3/4;object-fit:cover;border-radius:7px;border:1px solid var(--line);background:#fff;display:block}.pg .row{display:flex;justify-content:space-between;align-items:center}.pg .row form{margin:0}.pg .ocr{display:none;white-space:pre-wrap;max-height:120px;overflow:auto;background:#fff;border-radius:6px;padding:6px;font-size:11px}.pg .p.open .ocr{display:block}
footer{padding:24px;text-align:center;font-size:12px;color:var(--muted)}
</style></head><body>
<header class="top"><a class="brand" href="/">Crayons<small>Book scanner</small></a>
<nav class="tabs"><a href="/" class="{{'on' if tab=='scan' else ''}}">Scan</a><a href="/library" class="{{'on' if tab=='library' else ''}}">Library</a></nav>
<span class="cam {{'warn' if camera=='mock' else 'ok'}}" id="cam"><span class="dot"></span>{{'PRACTICE MODE, no camera' if camera=='mock' else 'camera: '+camera}}</span></header>
<main>{% block body %}{% endblock %}</main>
<footer>Crayons Reader · book scanner on the Raspberry Pi</footer>
<div class="toast" id="toast"></div>
<script>
function toast(m){const t=document.getElementById('toast');t.textContent=m;t.classList.add('show');clearTimeout(t._t);t._t=setTimeout(()=>t.classList.remove('show'),2600);}
async function post(u,body){const r=await fetch(u,{method:'POST',headers:body?{'Content-Type':'application/json'}:{},body:body?JSON.stringify(body):null});const j=await r.json().catch(()=>({}));if(!r.ok)throw new Error(j.error||r.statusText);return j;}
</script>{% block script %}{% endblock %}</body></html>"""

SCAN = """{% extends 'base.html' %}{% block title %}Scan{% endblock %}{% block body %}
<div class="scan">
<section class="card">
  <div class="view"><img id="stream" src="{{url_for('stream')}}" alt="Live camera"><span class="meter" id="meter">…</span></div>
  <div class="bar">
    <button class="btn" onclick="identify()" id="bIdent">🔍 Identify book</button>
    <button class="shutter" id="bCap" title="Capture page (Space)" onclick="capture()" {{'disabled' if not book}}><span></span></button>
    <span class="muted" id="hint">{{'Press the shutter or Space to capture a page' if book else 'Identify a book first, or start one without a barcode'}}</span>
    <label style="margin-left:auto;font-size:12px;color:var(--muted)"><input type="checkbox" style="width:auto" id="enh" {% if mode=='pinhole' %}checked{% endif %} onchange="fetch('/api/enhance?on='+(this.checked?1:0))"> pinhole enhance</label>
  </div>
</section>
<section class="card book">
{% if book %}
  <div class="head">
    {% if book.cover_page_id %}<img class="cover" src="/thumb/{{book.cover_page_id}}" alt="">{% else %}<div class="cover empty">📘</div>{% endif %}
    <div style="flex:1;min-width:0">
      <span class="chip {{book.status}}">{{'scanning' if book.status=='scanning' else 'done'}}</span>
      <h2>{{book.title or 'Untitled book'}}</h2>
      <div class="kv">{{authors}}{% if book.isbn13 %} · ISBN {{book.isbn13}}{% endif %}</div>
      <div class="kv">{% if book.grade %}Grade {{book.grade}} · {% endif %}{% if book.subject %}{{book.subject}} · {% endif %}<b id="count">{{book.page_count}}</b> page{{'' if book.page_count==1 else 's'}} scanned</div>
    </div>
  </div>
  <div class="actions">
    <a class="btn small" href="/book/{{book.id}}">✏️ Details and pages</a>
    <button class="btn small" onclick="finish()">✅ Done with this book</button>
    <button class="btn small" onclick="startNew()">＋ Start another</button>
  </div>
  <div class="strip" id="strip">{% for p in recent %}<div class="p"><a href="/image/{{p.id}}" target="_blank"><img src="/thumb/{{p.id}}" alt=""></a><span class="n">{{p.page_number}}</span></div>{% endfor %}</div>
  {% if not recent %}<p class="empty" id="noPages">No pages yet. Put the first page under the camera and press the shutter.</p>{% endif %}
{% else %}
  <div class="empty" style="padding-top:8px"><div style="font-size:40px">📚</div><b>No book selected</b><br><span>Put the back cover barcode under the camera and press Identify book.</span></div>
  <div class="actions" style="justify-content:center">
    <button class="btn primary" onclick="identify()">🔍 Identify book</button>
  </div>
  <div style="display:flex;gap:8px;align-items:center"><input id="newTitle" placeholder="Or type a title for a book without a barcode"><button class="btn" onclick="startNew()">Start</button></div>
  {% if last %}<div class="kv" style="text-align:center">Last scanned: <a href="/book/{{last.id}}">{{last.title or 'Untitled book'}}</a> · <a href="#" onclick="selectBook({{last.id}});return false">resume</a></div>{% endif %}
{% endif %}
</section>
</div>
{% endblock %}{% block script %}<script>
const BOOK={{book.id if book else 'null'}};
async function meter(){try{const j=await (await fetch('/api/meter')).json();const m=document.getElementById('meter');m.textContent=`sharpness ${j.laplacian_var.toFixed(0)} · ${j.verdict}`;m.style.background=j.verdict==='image'?'rgba(22,163,74,.75)':'rgba(180,83,9,.8)';}catch(e){}}
setInterval(meter,1500);meter();
async function identify(){const b=document.getElementById('bIdent');b.disabled=true;toast('Reading barcode…');try{const j=await post('/api/identify');toast(j.book&&j.book.title?('Found: '+j.book.title):'No barcode found, started an untitled book');setTimeout(()=>location.reload(),600);}catch(e){toast('Identify failed: '+e.message);}finally{b.disabled=false;}}
async function startNew(){const t=document.getElementById('newTitle');try{await post('/api/new_book',{title:t?t.value:''});location.reload();}catch(e){toast(e.message);}}
async function finish(){try{await post('/api/finish_book');location.reload();}catch(e){toast(e.message);}}
async function selectBook(id){try{await post('/api/select_book/'+id);location.reload();}catch(e){toast(e.message);}}
let busy=false;
async function capture(){if(busy||BOOK===null)return;busy=true;const b=document.getElementById('bCap');b.disabled=true;toast('Capturing…');try{const j=await post('/api/capture');const strip=document.getElementById('strip');const d=document.createElement('div');d.className='p';d.innerHTML=`<a href="/image/${j.page_id}" target="_blank"><img src="/thumb/${j.page_id}" alt=""></a><span class="n">${j.page_number}</span>`;strip.prepend(d);while(strip.children.length>8)strip.lastChild.remove();const np=document.getElementById('noPages');if(np)np.remove();document.getElementById('count').textContent=j.page_count;let msg=`Page ${j.page_number} saved`;if(j.ocr_conf)msg+=` · OCR ${Math.round(j.ocr_conf)}%`;if(j.warnings&&j.warnings.length)msg+=' · '+j.warnings[0];toast(msg);}catch(e){toast('Capture failed: '+e.message);}finally{busy=false;b.disabled=false;}}
document.addEventListener('keydown',e=>{if(e.code==='Space'&&!['INPUT','TEXTAREA'].includes(document.activeElement.tagName)){e.preventDefault();capture();}});
</script>{% endblock %}"""

LIBRARY = """{% extends 'base.html' %}{% block title %}Library{% endblock %}{% block body %}
<div class="tiles"><div class="tile"><b>{{stats.books}}</b><span>books</span></div><div class="tile"><b>{{stats.pages}}</b><span>pages scanned</span></div><div class="tile"><b>{{stats.today}}</b><span>pages today</span></div></div>
<div class="tools">
  <form method="get" action="/library"><input name="q" value="{{q}}" placeholder="Search title, author, ISBN, subject, grade"><input type="hidden" name="status" value="{{status}}"><button class="btn">Search</button></form>
  <div class="filters"><a href="/library?q={{q}}" class="{{'on' if not status}}">All</a><a href="/library?q={{q}}&status=scanning" class="{{'on' if status=='scanning'}}">Scanning</a><a href="/library?q={{q}}&status=done" class="{{'on' if status=='done'}}">Done</a></div>
  <div style="margin-left:auto;display:flex;gap:6px"><a class="btn small" href="/export/books.csv">Books CSV</a><a class="btn small" href="/export/pages.csv">Pages CSV</a><a class="btn small" href="/export/library.json">JSON</a></div>
</div>
<section class="card" id="cloud" style="padding:14px 16px;display:flex;flex-wrap:wrap;gap:10px;align-items:center">
  <div style="flex:1;min-width:220px">
    <b>☁️ myccspro.com</b>
    <div class="muted" id="cloudText">{% if sync.connected %}Connected as {{sync.name}}. {% if sync.pending.pages %}{{sync.pending.pages}} page{{'' if sync.pending.pages==1 else 's'}} waiting to upload.{% else %}Everything is uploaded.{% endif %}{% if sync.last_error %} Last problem: {{sync.last_error}}{% endif %}{% else %}Not connected. On myccspro.com open Tutor → Admin → Library, press Connect a scanner, and enter the code here.{% endif %}</div>
  </div>
  {% if sync.connected %}
  <button class="btn small" id="syncNow" onclick="syncNow()">Upload now</button>
  <button class="btn small" onclick="cloudDisconnect()">Disconnect</button>
  {% else %}
  <form onsubmit="cloudConnect(event)" style="display:flex;gap:6px"><input id="pairCode" inputmode="numeric" placeholder="8-digit code" style="width:150px" required><button class="btn primary small">Connect</button></form>
  {% endif %}
</section>
{% if books %}<div class="grid">{% for b in books %}
<a class="card bk" href="/book/{{b.id}}">
  {% if b.cover_page_id %}<img class="cover" src="/thumb/{{b.cover_page_id}}" alt="">{% else %}<div class="cover empty">📘</div>{% endif %}
  <div style="display:flex;flex-direction:column;min-width:0;flex:1">
    <div class="t">{{b.title or 'Untitled book'}}</div>
    <div class="s">{{b.authors_text}}{% if b.grade %} · Grade {{b.grade}}{% endif %}{% if b.subject %} · {{b.subject}}{% endif %}</div>
    <div class="m"><span class="chip {{b.status}}">{{b.status}}</span><span>{{b.page_count}} page{{'' if b.page_count==1 else 's'}}</span>{% if b.id==current %}<span class="chip" style="background:var(--soft);color:var(--accent-dark)">now scanning</span>{% endif %}</div>
  </div>
</a>{% endfor %}</div>
{% else %}<div class="card empty">{% if q or status %}No books match.{% else %}No books yet. Go to <a href="/">Scan</a> and identify your first book.{% endif %}</div>{% endif %}
{% endblock %}{% block script %}<script>
async function cloudConnect(e){e.preventDefault();const code=document.getElementById('pairCode').value.replace(/\\D/g,'');try{const j=await post('/api/cloud/connect',{code});toast('Connected as '+j.name);setTimeout(()=>location.reload(),800);}catch(err){toast('Could not connect: '+err.message);}}
async function cloudDisconnect(){if(!confirm('Disconnect this Pi from myccspro.com? Books already uploaded stay there.'))return;await post('/api/cloud/disconnect');location.reload();}
async function syncNow(){const b=document.getElementById('syncNow');b.disabled=true;toast('Uploading…');try{const j=await post('/api/sync/now');toast(`Sent ${j.pages} page${j.pages===1?'':'s'}`+(j.failed?`, ${j.failed} failed`:''));setTimeout(()=>location.reload(),800);}catch(err){toast('Upload failed: '+err.message);}finally{b.disabled=false;}}
</script>{% endblock %}"""

BOOK = """{% extends 'base.html' %}{% block title %}{{book.title or 'Untitled book'}}{% endblock %}{% block body %}
<div class="detail">
<section class="card">
  <form class="form" method="post" action="/book/{{book.id}}/edit">
    <div style="display:flex;gap:12px;align-items:flex-start">
      {% if book.cover_page_id %}<img class="cover" src="/thumb/{{book.cover_page_id}}" alt="">{% else %}<div class="cover empty">📘</div>{% endif %}
      <div style="flex:1"><span class="chip {{book.status}}">{{book.status}}</span><h2 style="margin:4px 0 0;font-size:18px">{{book.title or 'Untitled book'}}</h2><div class="kv">{{book.page_count}} page{{'' if book.page_count==1 else 's'}}{% if book.last_captured_at %} · last {{book.last_captured_at[:10]}}{% endif %}</div></div>
    </div>
    <label class="f">Title<input name="title" value="{{book.title or ''}}"></label>
    <label class="f">Authors (separate with ;)<input name="authors" value="{{authors}}"></label>
    <div class="row"><label class="f">ISBN<input name="isbn13" value="{{book.isbn13 or ''}}"></label><label class="f">Pages in book<input name="pages" value="{{book.pages or ''}}" inputmode="numeric"></label></div>
    <div class="row"><label class="f">Grade<input name="grade" value="{{book.grade or ''}}" placeholder="e.g. 4"></label><label class="f">Subject<input name="subject" value="{{book.subject or ''}}" placeholder="e.g. Math"></label></div>
    <div class="row"><label class="f">Publisher<input name="publisher" value="{{book.publisher or ''}}"></label><label class="f">Year<input name="publish_date" value="{{book.publish_date or ''}}"></label></div>
    <label class="f">Status<select name="status"><option value="scanning" {{'selected' if book.status=='scanning'}}>Scanning</option><option value="done" {{'selected' if book.status=='done'}}>Done</option></select></label>
    <label class="f">Notes<textarea name="notes">{{book.notes or ''}}</textarea></label>
    <div class="actions"><button class="btn primary">Save</button><button class="btn" formaction="/api/select_book/{{book.id}}?next=/">📷 Resume scanning</button></div>
  </form>
  <form method="post" action="/book/{{book.id}}/delete" onsubmit="return confirm('Delete this book and all {{book.page_count}} scanned pages from the Pi? This cannot be undone.')" style="padding:0 16px 16px"><button class="btn danger small">🗑 Delete book and its pages</button></form>
</section>
<section class="card pages">
  <h3>Pages</h3>
  {% if pages %}<div class="pg">{% for p in pages %}
  <div class="p" id="p{{p.id}}">
    <a href="/image/{{p.id}}" target="_blank"><img src="/thumb/{{p.id}}" alt="Page {{p.page_number}}" loading="lazy"></a>
    <div class="row"><b>Page {{p.page_number}}</b><span class="muted">{{'sharp' if (p.sharpness or 0)>100 else 'soft'}}{% if p.ocr_conf %} · OCR {{p.ocr_conf|round|int}}%{% endif %}</span></div>
    <div class="row"><button type="button" class="btn small" onclick="document.getElementById('p{{p.id}}').classList.toggle('open')">Text</button><form method="post" action="/page/{{p.id}}/delete" onsubmit="return confirm('Delete page {{p.page_number}}?')"><button class="btn small danger">Delete</button></form></div>
    <div class="ocr">{{p.ocr_text or '(no text read)'}}</div>
  </div>{% endfor %}</div>
  {% else %}<p class="empty">No pages yet. <a href="#" onclick="document.querySelector('[formaction]').click();return false">Resume scanning</a> to add some.</p>{% endif %}
</section>
</div>
{% endblock %}"""


def _authors_text(row) -> str:
    try:
        return "; ".join(json.loads(row["authors"] or "[]"))
    except (TypeError, ValueError):
        return row["authors"] or ""


def _remove_files(paths) -> None:
    for p in paths:
        try:
            os.remove(p)
        except OSError:
            pass


def create_app(scanner: Scanner) -> Flask:
    app = Flask(__name__)
    app.jinja_loader = DictLoader({"base.html": BASE, "scan.html": SCAN, "library.html": LIBRARY, "book.html": BOOK})
    db = scanner.db
    state = {"enhance": scanner.pinhole, "last": None}
    lock = threading.Lock()
    thumb_dir = Path(scanner.config.images_dir).parent / "thumbs"
    thumb_dir.mkdir(parents=True, exist_ok=True)
    sync = cloud.SyncWorker(db, interval=60)

    @app.context_processor
    def _globals():
        return {"camera": scanner.camera.name, "mode": "pinhole" if scanner.pinhole else "normal"}

    def latest_preview():
        with lock:
            frame = scanner.camera.preview()
            if state["enhance"]:
                frame = enhance_pinhole(frame)
            state["last"] = frame
            return frame

    # ------------------------------------------------------------------ screens
    @app.route("/")
    def index():
        book = db.get_book_with_counts(scanner.current_book_id) if scanner.current_book_id else None
        if scanner.current_book_id and not book:
            scanner.current_book_id = None
        recent = db.recent_pages(book["id"], 8) if book else []
        last = None
        if not book:
            books = db.list_books()
            last = books[0] if books else None
        return render_template("scan.html", tab="scan", book=book, recent=recent, last=last,
                               authors=_authors_text(book) if book else "")

    @app.route("/library")
    def library():
        q = request.args.get("q", "").strip()
        status = request.args.get("status", "").strip() or None
        rows = db.list_books(query=q or None, status=status)
        books = []
        for r in rows:
            d = dict(r)
            d["authors_text"] = _authors_text(r)
            books.append(d)
        st = db.stats()
        stats = {"books": st["books"], "pages": st["pages"], "today": db.pages_today()}
        return render_template("library.html", tab="library", books=books, q=q, status=status or "", stats=stats,
                               current=scanner.current_book_id, sync=sync.state())

    @app.route("/book/<int:book_id>")
    def book_page(book_id: int):
        book = db.get_book_with_counts(book_id)
        if not book:
            abort(404)
        return render_template("book.html", tab="library", book=book, authors=_authors_text(book), pages=db.pages_for_book(book_id))

    @app.route("/book/<int:book_id>/edit", methods=["POST"])
    def book_edit(book_id: int):
        if not db.get_book(book_id):
            abort(404)
        fields = {k: (request.form.get(k) or "").strip() or None for k in
                  ("title", "authors", "isbn13", "pages", "grade", "subject", "publisher", "publish_date", "notes")}
        fields["authors"] = request.form.get("authors", "")
        fields["status"] = "done" if request.form.get("status") == "done" else "scanning"
        db.update_book(book_id, **fields)
        sync.kick()  # details changed: the library on myccspro.com fills in what it was missing
        return redirect(url_for("book_page", book_id=book_id))

    @app.route("/book/<int:book_id>/delete", methods=["POST"])
    def book_delete(book_id: int):
        paths = db.delete_book(book_id)
        _remove_files(paths)
        if scanner.current_book_id == book_id:
            scanner.current_book_id = None
        return redirect(url_for("library"))

    @app.route("/page/<int:page_id>/delete", methods=["POST"])
    def page_delete(page_id: int):
        row = db.get_page(page_id)
        if not row:
            abort(404)
        path = db.delete_page(page_id)
        _remove_files([path, str(thumb_dir / f"{page_id}.jpg")])
        return redirect(url_for("book_page", book_id=row["book_id"]) if row["book_id"] else url_for("library"))

    # ------------------------------------------------------------------ images
    @app.route("/stream")
    def stream():
        def gen():
            while True:
                frame = latest_preview()
                ok, jpg = cv2.imencode(".jpg", cv2.cvtColor(frame, cv2.COLOR_RGB2BGR), [cv2.IMWRITE_JPEG_QUALITY, 80])
                if ok:
                    yield b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + jpg.tobytes() + b"\r\n"
                time.sleep(0.05)

        return Response(gen(), mimetype="multipart/x-mixed-replace; boundary=frame")

    @app.route("/image/<int:page_id>")
    def image(page_id: int):
        row = db.get_page(page_id)
        if not row or not os.path.exists(row["image_path"]):
            abort(404)
        return send_file(row["image_path"])

    @app.route("/thumb/<int:page_id>")
    def thumb(page_id: int):
        cached = thumb_dir / f"{page_id}.jpg"
        if not cached.exists():
            row = db.get_page(page_id)
            if not row:
                abort(404)
            img = cv2.imread(row["image_path"])
            if img is None:
                abort(404)
            h, w = img.shape[:2]
            scale = 360 / max(w, 1)
            small = cv2.resize(img, (360, max(1, int(h * scale))), interpolation=cv2.INTER_AREA) if w > 360 else img
            cv2.imwrite(str(cached), small, [cv2.IMWRITE_JPEG_QUALITY, 78])
        return send_file(str(cached), max_age=86400)

    # ------------------------------------------------------------------ actions
    @app.route("/api/meter")
    def meter():
        frame = state["last"] if state["last"] is not None else latest_preview()
        return jsonify(assess_frame(frame).as_dict())

    @app.route("/api/enhance")
    def enhance():
        state["enhance"] = request.args.get("on") == "1"
        return jsonify({"enhance": state["enhance"]})

    @app.route("/api/identify", methods=["POST"])
    def identify():
        with lock:
            book_id = scanner.identify_book()
        book = db.get_book(book_id) if book_id else None
        return jsonify({"book_id": book_id, "book": dict(book) if book else None})

    @app.route("/api/new_book", methods=["POST"])
    def new_book():
        data = request.get_json(silent=True) or {}
        title = (data.get("title") or "").strip() or None
        scanner.current_book_id = db.add_untitled_book(title)
        return jsonify({"book_id": scanner.current_book_id})

    @app.route("/api/select_book/<int:book_id>", methods=["POST"])
    def select_book(book_id: int):
        if not db.get_book(book_id):
            abort(404)
        scanner.current_book_id = book_id
        db.update_book(book_id, status="scanning")
        nxt = request.args.get("next")
        if nxt:
            return redirect(nxt)
        return jsonify({"book_id": book_id})

    @app.route("/api/finish_book", methods=["POST"])
    def finish_book():
        if scanner.current_book_id:
            db.update_book(scanner.current_book_id, status="done")
        scanner.current_book_id = None
        return jsonify({"ok": True})

    @app.route("/api/capture", methods=["POST"])
    def capture():
        if scanner.current_book_id is None:
            return jsonify({"error": "identify or start a book first"}), 400
        with lock:
            res = scanner.scan_page()
        page = db.get_page(res.page_id)
        book = db.get_book_with_counts(res.book_id) if res.book_id else None
        sync.kick()
        return jsonify({
            "page_id": res.page_id, "book_id": res.book_id, "page_number": page["page_number"] if page else None,
            "page_count": book["page_count"] if book else None, "ocr_conf": res.ocr_conf, "sharpness": res.sharpness,
            "verdict": res.verdict, "warnings": res.warnings, "ocr_text": res.ocr_text[:400],
        })

    @app.route("/api/books")
    def books():
        return Response(json.dumps([dict(b) for b in db.list_books()]), mimetype="application/json")

    # ------------------------------------------------------------------ cloud sync
    @app.route("/api/cloud/connect", methods=["POST"])
    def cloud_connect():
        data = request.get_json(silent=True) or {}
        code = str(data.get("code") or "").strip()
        if len(code) < 6:
            return jsonify({"error": "enter the 8-digit code from the Library screen"}), 400
        try:
            res = cloud.connect(code, url=data.get("url") or None)
        except cloud.CloudError as e:
            return jsonify({"error": str(e)}), 400
        sync.kick()
        return jsonify({"name": res.get("name"), "scannerId": res.get("scannerId")})

    @app.route("/api/cloud/disconnect", methods=["POST"])
    def cloud_disconnect():
        cloud.disconnect()
        return jsonify({"ok": True})

    @app.route("/api/sync/status")
    def sync_status():
        return jsonify(sync.state())

    @app.route("/api/sync/now", methods=["POST"])
    def sync_now():
        try:
            res = cloud.sync_once(db)
        except cloud.CloudError as e:
            return jsonify({"error": str(e)}), 400
        return jsonify(res)

    # ------------------------------------------------------------------ exports
    def _export(fn, name, mimetype):
        tmp = Path(tempfile.mkdtemp()) / name
        fn(db, tmp)
        return send_file(str(tmp), mimetype=mimetype, as_attachment=True, download_name=name)

    @app.route("/export/books.csv")
    def export_books():
        return _export(export_books_csv, "books.csv", "text/csv")

    @app.route("/export/pages.csv")
    def export_pages():
        return _export(export_pages_csv, "pages.csv", "text/csv")

    @app.route("/export/library.json")
    def export_library():
        return _export(export_json, "library.json", "application/json")

    return app
