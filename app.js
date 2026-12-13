/* Crayons Reader · Book Scanner
   Everything here runs in the browser. Pages are stored in IndexedDB on the device.
   No uploads, no third-party scripts, no network needed after first load. */
(() => {
  'use strict';

  const $ = (id) => document.getElementById(id);
  const video = $('video');
  const work = $('work');
  const captureBtn = $('capture-btn');
  const startBtn = $('start-btn');
  const switchBtn = $('switch-btn');
  const torchBtn = $('torch-btn');
  const cameraMsg = $('camera-msg');
  const flash = $('flash');
  const importInput = $('import-input');
  const pageGrid = $('page-grid');
  const emptyMsg = $('empty-msg');
  const pageCount = $('page-count');
  const docTitle = $('doc-title');
  const pdfBtn = $('pdf-btn');
  const shareBtn = $('share-btn');
  const jpgBtn = $('jpg-btn');
  const clearBtn = $('clear-btn');
  const lightbox = $('lightbox');
  const lightboxImg = $('lightbox-img');
  const offlineBadge = $('offline-badge');
  const installBtn = $('install-btn');

  const MAX_SIDE = 2400;      // longest edge of a stored page, in pixels
  const JPEG_QUALITY = 0.86;

  let stream = null;
  let devices = [];
  let deviceIndex = -1;
  let torchOn = false;
  let pages = [];             // [{id, order, blob, w, h}]
  const thumbUrls = new Map();

  /* ---------- storage (IndexedDB) ---------- */
  const DB_NAME = 'crayonsreader';
  const STORE = 'pages';
  let dbPromise = null;

  function db() {
    if (!dbPromise) {
      dbPromise = new Promise((resolve, reject) => {
        const req = indexedDB.open(DB_NAME, 1);
        req.onupgradeneeded = () => {
          const s = req.result.createObjectStore(STORE, { keyPath: 'id', autoIncrement: true });
          s.createIndex('order', 'order');
        };
        req.onsuccess = () => resolve(req.result);
        req.onerror = () => reject(req.error);
      });
    }
    return dbPromise;
  }
  function tx(mode, fn) {
    return db().then((d) => new Promise((resolve, reject) => {
      const t = d.transaction(STORE, mode);
      const out = fn(t.objectStore(STORE));
      t.oncomplete = () => resolve(out && out.result !== undefined ? out.result : out);
      t.onerror = () => reject(t.error);
      t.onabort = () => reject(t.error);
    }));
  }
  const loadPages = () => tx('readonly', (s) => s.getAll()).then((rows) => (rows || []).sort((a, b) => a.order - b.order));
  const putPage = (p) => tx('readwrite', (s) => s.put(p));
  const deletePage = (id) => tx('readwrite', (s) => s.delete(id));
  const clearPages = () => tx('readwrite', (s) => s.clear());
  const saveOrder = () => tx('readwrite', (s) => { pages.forEach((p, i) => { p.order = i; s.put(p); }); });

  const TITLE_KEY = 'crayonsreader.title';
  docTitle.value = localStorage.getItem(TITLE_KEY) || 'My scan';
  docTitle.addEventListener('input', () => localStorage.setItem(TITLE_KEY, docTitle.value));

  /* ---------- camera ---------- */
  const hasCamera = !!(navigator.mediaDevices && navigator.mediaDevices.getUserMedia);

  async function listDevices() {
    try {
      const all = await navigator.mediaDevices.enumerateDevices();
      devices = all.filter((d) => d.kind === 'videoinput');
    } catch (_) { devices = []; }
    switchBtn.hidden = devices.length < 2;
  }

  async function startCamera(deviceId) {
    stopCamera();
    const videoCfg = deviceId
      ? { deviceId: { exact: deviceId } }
      : { facingMode: { ideal: 'environment' } };
    Object.assign(videoCfg, { width: { ideal: 4096 }, height: { ideal: 3072 } });
    try {
      stream = await navigator.mediaDevices.getUserMedia({ video: videoCfg, audio: false });
    } catch (err) {
      showCameraError(err);
      return;
    }
    video.srcObject = stream;
    try { await video.play(); } catch (_) { /* autoplay policies; the video still renders once playing */ }
    cameraMsg.hidden = true;
    captureBtn.disabled = false;
    await listDevices();
    const track = stream.getVideoTracks()[0];
    if (deviceIndex < 0 && track) {
      const settings = track.getSettings ? track.getSettings() : {};
      deviceIndex = Math.max(0, devices.findIndex((d) => d.deviceId === settings.deviceId));
    }
    const caps = track && track.getCapabilities ? track.getCapabilities() : {};
    torchBtn.hidden = !caps.torch;
    torchOn = false;
    torchBtn.classList.remove('active');
  }

  function stopCamera() {
    if (stream) { stream.getTracks().forEach((t) => t.stop()); stream = null; }
    video.srcObject = null;
    captureBtn.disabled = true;
  }

  function showCameraError(err) {
    const denied = err && (err.name === 'NotAllowedError' || err.name === 'SecurityError');
    cameraMsg.hidden = false;
    cameraMsg.innerHTML = denied
      ? '<p><strong>Camera access was blocked.</strong></p><p>Allow the camera in your browser settings for this site, or use <em>Import photos</em> below to scan pictures you already took.</p>'
      : '<p><strong>No camera found.</strong></p><p>You can still use <em>Import photos</em> below to turn pictures into a PDF.</p>';
    const b = document.createElement('button');
    b.className = 'btn primary'; b.textContent = 'Try again';
    b.addEventListener('click', () => startCamera());
    cameraMsg.appendChild(b);
  }

  startBtn.addEventListener('click', () => startCamera());
  switchBtn.addEventListener('click', async () => {
    if (devices.length < 2) return;
    deviceIndex = (deviceIndex + 1) % devices.length;
    await startCamera(devices[deviceIndex].deviceId);
  });
  torchBtn.addEventListener('click', async () => {
    const track = stream && stream.getVideoTracks()[0];
    if (!track) return;
    torchOn = !torchOn;
    try { await track.applyConstraints({ advanced: [{ torch: torchOn }] }); torchBtn.classList.toggle('active', torchOn); }
    catch (_) { torchOn = false; torchBtn.hidden = true; }
  });
  let resumeCamera = false;
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) { resumeCamera = !!stream; stopCamera(); }
    else if (resumeCamera && !stream && hasCamera) { resumeCamera = false; startCamera(devices[deviceIndex] && devices[deviceIndex].deviceId); }
  });

  if (!hasCamera) {
    showCameraError({ name: 'NotFoundError' });
  }

  /* ---------- image processing ---------- */
  function currentMode() {
    const r = document.querySelector('input[name="mode"]:checked');
    return r ? r.value : 'color';
  }

  function fitSize(w, h) {
    const s = Math.min(1, MAX_SIDE / Math.max(w, h));
    return { w: Math.round(w * s), h: Math.round(h * s) };
  }

  // Draw a source (video frame or image) into the work canvas, apply the chosen mode, return a JPEG blob.
  function processSource(src, sw, sh, mode) {
    const { w, h } = fitSize(sw, sh);
    work.width = w; work.height = h;
    const ctx = work.getContext('2d', { willReadFrequently: true });
    ctx.drawImage(src, 0, 0, w, h);
    if (mode === 'gray') enhanceGray(ctx, w, h);
    else if (mode === 'bw') blackAndWhite(ctx, w, h);
    return new Promise((resolve) => work.toBlob((b) => resolve({ blob: b, w, h }), 'image/jpeg', JPEG_QUALITY));
  }

  function toLuma(data) {
    const n = data.length / 4;
    const g = new Uint8ClampedArray(n);
    for (let i = 0, j = 0; i < n; i++, j += 4) {
      g[i] = (data[j] * 77 + data[j + 1] * 151 + data[j + 2] * 28) >> 8;
    }
    return g;
  }

  // Grayscale with a contrast stretch between the 1st and 99th percentile: cleans up grey, dim textbook photos.
  function enhanceGray(ctx, w, h) {
    const img = ctx.getImageData(0, 0, w, h);
    const d = img.data;
    const g = toLuma(d);
    const hist = new Uint32Array(256);
    for (let i = 0; i < g.length; i++) hist[g[i]]++;
    const total = g.length;
    let lo = 0, hi = 255, acc = 0;
    for (let v = 0; v < 256; v++) { acc += hist[v]; if (acc > total * 0.01) { lo = v; break; } }
    acc = 0;
    for (let v = 255; v >= 0; v--) { acc += hist[v]; if (acc > total * 0.01) { hi = v; break; } }
    if (hi - lo < 20) { lo = 0; hi = 255; }
    const lut = new Uint8ClampedArray(256);
    for (let v = 0; v < 256; v++) {
      let t = (v - lo) / (hi - lo);
      t = Math.min(1, Math.max(0, t));
      // mild S-curve so paper goes white and ink goes dark without posterizing
      t = t < 0.5 ? 2 * t * t : 1 - Math.pow(-2 * t + 2, 2) / 2;
      lut[v] = Math.round(t * 255);
    }
    for (let i = 0, j = 0; i < g.length; i++, j += 4) {
      const v = lut[g[i]];
      d[j] = d[j + 1] = d[j + 2] = v;
    }
    ctx.putImageData(img, 0, 0);
  }

  // Adaptive threshold against a blurred, downscaled background estimate. Handles uneven lighting and shadows.
  function blackAndWhite(ctx, w, h) {
    const img = ctx.getImageData(0, 0, w, h);
    const d = img.data;
    const g = toLuma(d);
    const S = 8;
    const sw = Math.ceil(w / S), sh = Math.ceil(h / S);
    let small = new Float32Array(sw * sh);
    const cnt = new Uint16Array(sw * sh);
    for (let y = 0; y < h; y++) {
      const sy = (y / S) | 0;
      for (let x = 0; x < w; x++) {
        const k = sy * sw + ((x / S) | 0);
        small[k] += g[y * w + x]; cnt[k]++;
      }
    }
    for (let k = 0; k < small.length; k++) small[k] /= cnt[k] || 1;
    // three box-blur passes (radius 3) approximate a wide gaussian
    let tmp = new Float32Array(sw * sh);
    const R = 3;
    for (let pass = 0; pass < 3; pass++) {
      for (let y = 0; y < sh; y++) for (let x = 0; x < sw; x++) {
        let s = 0, n = 0;
        for (let dx = -R; dx <= R; dx++) { const xx = x + dx; if (xx >= 0 && xx < sw) { s += small[y * sw + xx]; n++; } }
        tmp[y * sw + x] = s / n;
      }
      for (let y = 0; y < sh; y++) for (let x = 0; x < sw; x++) {
        let s = 0, n = 0;
        for (let dy = -R; dy <= R; dy++) { const yy = y + dy; if (yy >= 0 && yy < sh) { s += tmp[yy * sw + x]; n++; } }
        small[y * sw + x] = s / n;
      }
    }
    const K = 0.82; // pixel is ink when darker than 82% of the local background
    for (let y = 0; y < h; y++) {
      const row = ((y / S) | 0) * sw;
      for (let x = 0; x < w; x++) {
        const i = y * w + x;
        const bg = small[row + ((x / S) | 0)];
        const v = g[i] < bg * K ? 0 : 255;
        const j = i * 4;
        d[j] = d[j + 1] = d[j + 2] = v;
      }
    }
    ctx.putImageData(img, 0, 0);
  }

  /* ---------- capture & import ---------- */
  async function addPage(blob, w, h) {
    const p = { order: pages.length, blob, w, h, createdAt: Date.now() };
    p.id = await putPage(p);
    pages.push(p);
    renderPages();
  }

  captureBtn.addEventListener('click', async () => {
    if (!stream || !video.videoWidth) return;
    captureBtn.disabled = true;
    flash.classList.add('on'); setTimeout(() => flash.classList.remove('on'), 60);
    try {
      const { blob, w, h } = await processSource(video, video.videoWidth, video.videoHeight, currentMode());
      await addPage(blob, w, h);
      if (navigator.vibrate) navigator.vibrate(30);
    } catch (err) {
      toast('Could not capture that page. Try again.');
      console.error(err);
    } finally {
      captureBtn.disabled = !stream;
    }
  });

  importInput.addEventListener('change', async () => {
    const files = Array.from(importInput.files || []);
    importInput.value = '';
    if (!files.length) return;
    toast(`Adding ${files.length} photo${files.length > 1 ? 's' : ''}…`);
    for (const f of files) {
      try {
        const bmp = await loadImage(f);
        const { blob, w, h } = await processSource(bmp, bmp.width, bmp.height, currentMode());
        if (bmp.close) bmp.close();
        await addPage(blob, w, h);
      } catch (err) { console.error(err); toast(`Skipped ${f.name}: not a readable image.`); }
    }
  });

  function loadImage(fileOrBlob) {
    if (window.createImageBitmap) {
      return createImageBitmap(fileOrBlob, { imageOrientation: 'from-image' }).catch(() => loadViaImg(fileOrBlob));
    }
    return loadViaImg(fileOrBlob);
  }
  function loadViaImg(blob) {
    return new Promise((resolve, reject) => {
      const url = URL.createObjectURL(blob);
      const im = new Image();
      im.onload = () => { URL.revokeObjectURL(url); resolve(im); };
      im.onerror = () => { URL.revokeObjectURL(url); reject(new Error('bad image')); };
      im.src = url;
    });
  }

  /* ---------- page list ---------- */
  function thumbUrl(p) {
    if (!thumbUrls.has(p.id)) thumbUrls.set(p.id, URL.createObjectURL(p.blob));
    return thumbUrls.get(p.id);
  }
  function dropThumb(id) {
    const u = thumbUrls.get(id);
    if (u) { URL.revokeObjectURL(u); thumbUrls.delete(id); }
  }

  function renderPages() {
    pageGrid.textContent = '';
    pages.forEach((p, i) => {
      const el = document.createElement('div');
      el.className = 'page';
      el.innerHTML = `
        <div class="thumb"><img alt="Page ${i + 1}"><span class="num">${i + 1}</span></div>
        <div class="tools">
          <button data-act="left" title="Move earlier" aria-label="Move page ${i + 1} earlier" ${i === 0 ? 'disabled' : ''}>←</button>
          <button data-act="rotate" title="Rotate" aria-label="Rotate page ${i + 1}">⟳</button>
          <button data-act="delete" title="Delete" aria-label="Delete page ${i + 1}">🗑</button>
          <button data-act="right" title="Move later" aria-label="Move page ${i + 1} later" ${i === pages.length - 1 ? 'disabled' : ''}>→</button>
        </div>`;
      el.querySelector('img').src = thumbUrl(p);
      el.querySelector('.thumb').addEventListener('click', () => openLightbox(p));
      el.querySelectorAll('button').forEach((b) => b.addEventListener('click', () => pageAction(b.dataset.act, p)));
      pageGrid.appendChild(el);
    });
    const n = pages.length;
    pageCount.textContent = `${n} page${n === 1 ? '' : 's'}`;
    emptyMsg.hidden = n > 0;
    pdfBtn.disabled = jpgBtn.disabled = clearBtn.disabled = shareBtn.disabled = n === 0;
  }

  async function pageAction(act, p) {
    const i = pages.indexOf(p);
    if (i < 0) return;
    if (act === 'delete') {
      pages.splice(i, 1); dropThumb(p.id);
      await deletePage(p.id); await saveOrder();
    } else if (act === 'left' && i > 0) {
      [pages[i - 1], pages[i]] = [pages[i], pages[i - 1]]; await saveOrder();
    } else if (act === 'right' && i < pages.length - 1) {
      [pages[i + 1], pages[i]] = [pages[i], pages[i + 1]]; await saveOrder();
    } else if (act === 'rotate') {
      const bmp = await loadImage(p.blob);
      work.width = p.h; work.height = p.w;
      const ctx = work.getContext('2d');
      ctx.translate(p.h, 0); ctx.rotate(Math.PI / 2);
      ctx.drawImage(bmp, 0, 0, p.w, p.h);
      if (bmp.close) bmp.close();
      const blob = await new Promise((r) => work.toBlob(r, 'image/jpeg', JPEG_QUALITY));
      p.blob = blob; [p.w, p.h] = [p.h, p.w];
      dropThumb(p.id);
      await putPage(p);
    }
    renderPages();
  }

  clearBtn.addEventListener('click', async () => {
    if (!pages.length) return;
    if (!confirm(`Delete all ${pages.length} page${pages.length === 1 ? '' : 's'}? This cannot be undone.`)) return;
    pages.forEach((p) => dropThumb(p.id));
    pages = [];
    await clearPages();
    renderPages();
  });

  function openLightbox(p) { lightboxImg.src = thumbUrl(p); lightbox.hidden = false; }
  $('lightbox-close').addEventListener('click', () => { lightbox.hidden = true; });
  lightbox.addEventListener('click', (e) => { if (e.target === lightbox) lightbox.hidden = true; });
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape') lightbox.hidden = true; });

  /* ---------- export ---------- */
  function safeName() {
    return (docTitle.value || 'scan').trim().replace(/[\\/:*?"<>|]+/g, '-').slice(0, 80) || 'scan';
  }

  // Minimal PDF writer: one JPEG per page, page sized to the image, fitted to a US Letter width.
  async function buildPdf() {
    const enc = new TextEncoder();
    const parts = [];
    const offsets = [];
    let length = 0;
    const push = (chunk) => { const b = typeof chunk === 'string' ? enc.encode(chunk) : chunk; parts.push(b); length += b.byteLength; };
    const obj = (num, body) => { offsets[num] = length; push(`${num} 0 obj\n`); if (typeof body === 'string') push(body); else body(); push('\nendobj\n'); };

    const n = pages.length;
    const total = 3 + n * 3; // catalog, pages, info + (page, image, content) per page
    push('%PDF-1.4\n%\xE2\xE3\xCF\xD3\n');
    const pageIds = [];
    for (let i = 0; i < n; i++) {
      const base = 4 + i * 3;
      pageIds.push(base);
    }
    obj(1, '<< /Type /Catalog /Pages 2 0 R >>');
    obj(2, `<< /Type /Pages /Kids [${pageIds.map((k) => `${k} 0 R`).join(' ')}] /Count ${n} >>`);
    const title = safeName().replace(/[()\\]/g, '');
    obj(3, `<< /Title (${title}) /Producer (Crayons Reader) /Creator (Crayons Reader Book Scanner) >>`);

    for (let i = 0; i < n; i++) {
      const p = pages[i];
      const buf = new Uint8Array(await p.blob.arrayBuffer());
      const base = 4 + i * 3;
      const W = 612;
      const H = Math.round((W * p.h / p.w) * 100) / 100;
      obj(base, `<< /Type /Page /Parent 2 0 R /MediaBox [0 0 ${W} ${H}] /Resources << /XObject << /Im0 ${base + 1} 0 R >> >> /Contents ${base + 2} 0 R >>`);
      obj(base + 1, () => {
        push(`<< /Type /XObject /Subtype /Image /Width ${p.w} /Height ${p.h} /ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode /Length ${buf.byteLength} >>\nstream\n`);
        push(buf);
        push('\nendstream');
      });
      const content = `q ${W} 0 0 ${H} 0 0 cm /Im0 Do Q`;
      obj(base + 2, `<< /Length ${content.length} >>\nstream\n${content}\nendstream`);
    }
    const xref = length;
    push(`xref\n0 ${total + 1}\n0000000000 65535 f \n`);
    for (let k = 1; k <= total; k++) push(`${String(offsets[k]).padStart(10, '0')} 00000 n \n`);
    push(`trailer\n<< /Size ${total + 1} /Root 1 0 R /Info 3 0 R >>\nstartxref\n${xref}\n%%EOF\n`);
    return new Blob(parts, { type: 'application/pdf' });
  }

  function download(blob, name) {
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob); a.download = name;
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 10000);
  }

  pdfBtn.addEventListener('click', async () => {
    pdfBtn.disabled = true;
    try { download(await buildPdf(), `${safeName()}.pdf`); toast('PDF ready'); }
    catch (err) { console.error(err); toast('Could not build the PDF.'); }
    finally { pdfBtn.disabled = false; }
  });

  jpgBtn.addEventListener('click', () => {
    pages.forEach((p, i) => setTimeout(() => download(p.blob, `${safeName()}-${String(i + 1).padStart(2, '0')}.jpg`), i * 300));
  });

  if (navigator.share && navigator.canShare) {
    shareBtn.hidden = false;
    shareBtn.addEventListener('click', async () => {
      try {
        const file = new File([await buildPdf()], `${safeName()}.pdf`, { type: 'application/pdf' });
        if (navigator.canShare({ files: [file] })) await navigator.share({ files: [file], title: docTitle.value });
        else download(file, file.name);
      } catch (err) { if (err && err.name !== 'AbortError') { console.error(err); toast('Sharing is not available here. Use Download PDF.'); } }
    });
  }

  /* ---------- misc UI ---------- */
  let toastTimer;
  function toast(msg) {
    let t = document.querySelector('.toast');
    if (!t) { t = document.createElement('div'); t.className = 'toast'; document.body.appendChild(t); }
    t.textContent = msg; t.classList.add('show');
    clearTimeout(toastTimer); toastTimer = setTimeout(() => t.classList.remove('show'), 2200);
  }

  function updateOnline() { offlineBadge.hidden = navigator.onLine; }
  window.addEventListener('online', updateOnline);
  window.addEventListener('offline', updateOnline);
  updateOnline();

  let installPrompt = null;
  window.addEventListener('beforeinstallprompt', (e) => { e.preventDefault(); installPrompt = e; installBtn.hidden = false; });
  installBtn.addEventListener('click', async () => { if (!installPrompt) return; installPrompt.prompt(); installPrompt = null; installBtn.hidden = true; });

  if ('serviceWorker' in navigator && location.protocol === 'https:') {
    window.addEventListener('load', () => navigator.serviceWorker.register('/sw.js').catch(() => {}));
  }

  /* ---------- boot ---------- */
  loadPages().then((rows) => { pages = rows; renderPages(); }).catch((err) => { console.error(err); renderPages(); });

  // expose a tiny hook for automated tests
  window.__crayons = { get pages() { return pages; }, buildPdf, processSource };
})();
