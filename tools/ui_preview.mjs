#!/usr/bin/env node
// Preview of the web interface from the working copy with the data of a running gateway.
//
//   node tools/ui_preview.mjs <gateway-base-url> [port]
//   node tools/ui_preview.mjs http://192.168.1.50:8080 18181   ->  http://127.0.0.1:18181
//
// Serves index.html and /static/* from gateway/dabgw/web/static of this checkout and passes
// everything else on to the gateway. Made for looking at a change of the interface with real
// reception data (charts, warnings, map) before the gateway itself is updated - the dev stack
// has no receiver and therefore no measurements.
//
// Read-only: only GET requests are passed on, plus login and logout. Saving settings,
// starting a replay, re-queueing and so on answer 403 here. Log in with the password of the
// gateway; the session cookie is passed through. Listens on 127.0.0.1 only. Pages are served
// with the same Content-Security-Policy as the gateway (gateway/dabgw/web/app.py), so that a
// change which needs an inline style or a foreign resource fails here as it would there.
//
// Needs Node 22+. No npm packages. A backend change is not covered: new fields in an API
// answer are missing until the gateway runs the new version.
import http from "node:http";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const [, , upstreamArg, portArg] = process.argv;
if (!upstreamArg) {
  console.error("usage: node tools/ui_preview.mjs <gateway-base-url> [port]");
  process.exit(2);
}
const upstream = upstreamArg.replace(/\/+$/, "");
const port = Number(portArg || 18181);
const staticDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "gateway", "dabgw", "web", "static");
const CSP = "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; media-src 'self'; "
  + "connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'";
const TYPES = {
  ".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
  ".css": "text/css; charset=utf-8", ".txt": "text/plain; charset=utf-8",
};
const WRITABLE = new Set(["/api/ui/login", "/api/ui/logout"]);
const PASS_REQUEST = ["cookie", "content-type", "x-requested-with", "range"];
const PASS_RESPONSE = ["content-type", "cache-control", "content-disposition", "accept-ranges", "content-range"];

http.createServer(async (req, res) => {
  try {
    const url = new URL(req.url, "http://preview");
    if (url.pathname === "/" || url.pathname.startsWith("/static/")) {
      const name = url.pathname === "/" ? "index.html" : url.pathname.slice("/static/".length);
      const file = path.resolve(staticDir, name);
      if (!file.startsWith(staticDir + path.sep) || !fs.existsSync(file) || !fs.statSync(file).isFile()) {
        res.writeHead(404).end();
        return;
      }
      res.writeHead(200, {
        "Content-Type": TYPES[path.extname(file)] || "application/octet-stream",
        "Content-Security-Policy": CSP, "Cache-Control": "no-store",
      });
      res.end(fs.readFileSync(file));
      return;
    }
    if (req.method !== "GET" && !(req.method === "POST" && WRITABLE.has(url.pathname))) {
      res.writeHead(403, { "Content-Type": "application/json" });
      res.end(JSON.stringify({ detail: "Vorschau: nur lesend. Diese Aktion wird nicht an das Gateway weitergegeben." }));
      return;
    }
    const chunks = [];
    for await (const chunk of req) chunks.push(chunk);
    const headers = {};
    for (const key of PASS_REQUEST) if (req.headers[key]) headers[key] = req.headers[key];
    const answer = await fetch(upstream + req.url, {
      method: req.method, headers, body: chunks.length ? Buffer.concat(chunks) : undefined, redirect: "manual",
    });
    const out = {};
    for (const key of PASS_RESPONSE) if (answer.headers.get(key)) out[key] = answer.headers.get(key);
    const cookies = answer.headers.getSetCookie();
    if (cookies.length) out["set-cookie"] = cookies;
    res.writeHead(answer.status, out);
    res.end(Buffer.from(await answer.arrayBuffer()));
  } catch (error) {
    res.writeHead(502, { "Content-Type": "application/json" });
    res.end(JSON.stringify({ detail: `Gateway nicht erreichbar: ${error.message}` }));
  }
}).listen(port, "127.0.0.1", () => {
  console.log(`preview of ${staticDir}\nwith data from ${upstream} (read-only): http://127.0.0.1:${port}`);
});
