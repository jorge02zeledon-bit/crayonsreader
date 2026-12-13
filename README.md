# Crayons Reader · Book Scanner

A book and worksheet scanner for Crayons tutoring, served at https://crayonsreader.com.

- Runs entirely in the browser: the phone or laptop camera captures pages, and processing, storage and PDF export happen on the device.
- No server, no uploads, no third-party scripts. After the first visit a service worker keeps it working with no internet connection.
- Installable as a home-screen app (PWA).

## Files

- `index.html`, `styles.css`, `app.js` — the app
- `sw.js` — offline cache
- `manifest.webmanifest`, `icons/` — install metadata
- `vercel.json` — static hosting headers

## Develop

Any static file server works, for example:

```bash
python3 -m http.server 8000
```

The camera needs a secure context, so use `localhost` or HTTPS.
