#!/usr/bin/env node
/**
 * Fail if the first page would download more than 250 KB of gzipped JavaScript before charts.
 *
 * Counts every script the initial HTML pulls in (entry script plus modulepreload links), the two
 * first-page route chunks (AuthScreen signed out, OverviewPage signed in) and every chunk they
 * statically import (following Vite's build manifest). Dynamically imported other pages and the
 * lazily imported ECharts chunk are not part of that first load and are not counted.
 */
import fs from "node:fs";
import path from "node:path";
import zlib from "node:zlib";

const FIRST_PAGE_SOURCES = ["src/pages/AuthScreen.tsx", "src/pages/OverviewPage.tsx"];

const ROOT = path.resolve(path.dirname(new URL(import.meta.url).pathname), "..");
const STATIC_DIR = path.resolve(process.argv[2] || path.join(ROOT, "src/chavanni/web/static"));
const LIMIT_BYTES = 250 * 1024;
const indexFile = path.join(STATIC_DIR, "index.html");
const manifestFile = path.join(STATIC_DIR, ".vite/manifest.json");

function fail(message) {
  console.error(`ERROR: ${message}`);
  process.exit(1);
}

if (!fs.existsSync(indexFile)) fail(`missing ${indexFile}; run pnpm --dir frontend build first.`);
if (!fs.existsSync(manifestFile)) {
  fail(`missing ${manifestFile}; run pnpm --dir frontend build first (manifest is enabled).`);
}

const html = fs.readFileSync(indexFile, "utf8");
const manifest = JSON.parse(fs.readFileSync(manifestFile, "utf8"));
const byFile = new Map(Object.values(manifest).map((entry) => [entry.file, entry]));

// Every local script/preload URL the HTML names.
const initialFiles = new Set();
for (const match of html.matchAll(/<script\b[^>]*\bsrc="([^"]+)"[^>]*>/gi)) {
  initialFiles.add(match[1].replace(/^\//, ""));
}
for (const match of html.matchAll(/<link\b[^>]*\brel="modulepreload"[^>]*>/gi)) {
  const href = /\bhref="([^"]+)"/i.exec(match[0]);
  if (href) initialFiles.add(href[1].replace(/^\//, ""));
}

for (const source of FIRST_PAGE_SOURCES) {
  const entry = Object.values(manifest).find(
    (value) => value.src === source || value.src?.replace(/\\/g, "/").endsWith(`/${source}`)
  );
  if (!entry?.file) {
    fail(`manifest is missing the first-page chunk for ${source}; run pnpm --dir frontend build first.`);
  }
  initialFiles.add(entry.file);
}

const queue = [...initialFiles];
const counted = new Map(); // file -> { raw, gzip }
const seen = new Set();

while (queue.length > 0) {
  const file = queue.shift();
  if (seen.has(file)) continue;
  seen.add(file);
  if (!file.endsWith(".js")) continue;
  const diskPath = path.join(STATIC_DIR, file);
  if (!fs.existsSync(diskPath)) fail(`initial script ${file} is named by index.html but missing on disk`);
  const raw = fs.readFileSync(diskPath);
  counted.set(file, { raw: raw.length, gzip: zlib.gzipSync(raw).length });

  const entry = byFile.get(file);
  if (!entry) continue;
  for (const imported of entry.imports || []) {
    const importedEntry = manifest[imported];
    if (importedEntry?.file) queue.push(importedEntry.file);
    else if (imported.endsWith(".js")) queue.push(imported);
  }
}

if (counted.size === 0) fail("index.html does not reference any JavaScript entry");
if (initialFiles.size === 0) fail("index.html has no script or modulepreload links");

let total = 0;
const details = [];
for (const [file, sizes] of counted) {
  total += sizes.gzip;
  details.push(
    `  ${file}: ${(sizes.raw / 1024).toFixed(1)} KB raw, ${(sizes.gzip / 1024).toFixed(1)} KB gzipped`
  );
}

console.log(`First-page JavaScript (${counted.size} file${counted.size === 1 ? "" : "s"}):`);
console.log(details.join("\n"));
console.log(
  `Total: ${(total / 1024).toFixed(1)} KB gzipped (limit ${(LIMIT_BYTES / 1024).toFixed(0)} KB)`
);

if (total > LIMIT_BYTES) {
  fail(
    `first page JavaScript is ${(total / 1024).toFixed(1)} KB gzipped, over the ${(
      LIMIT_BYTES / 1024
    ).toFixed(0)} KB limit`
  );
}
if ([...counted.keys()].some((file) => /(^|\/)echarts[-.]/i.test(file))) {
  fail("ECharts is in the first-page scripts before charts; keep it dynamically imported by charts.");
}
