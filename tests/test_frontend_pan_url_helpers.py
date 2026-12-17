"""Frontend URL/PAN helpers stay safe without a browser (issues #85 review findings).

Node 24 strips TypeScript types, so the pure helpers in frontend/src/lib can be exercised directly.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

SCRIPT = r"""
import assert from "node:assert/strict";
import { splitPanFromSearch, splitPanFromHash } from "./frontend/src/lib/pan.ts";
import { buildSameOriginUrl, normalizeSpaPathname } from "./frontend/src/lib/url.ts";

const PAN = "ABCDE1234F";
const PAN2 = "FGHIJ5678K";
const utf8Encoder = new TextEncoder();
const utf8Decoder = new TextDecoder();
const nested = (value, rounds) => {
  let out = [...value]
    .map((ch) => "%" + ch.charCodeAt(0).toString(16).padStart(2, "0"))
    .join("");
  for (let i = 1; i < rounds; i++) out = out.replaceAll("%", "%25");
  return out;
};

// splitPanFromSearch: case- and encoding-insensitive keys, all occurrences removed.
for (const q of ["?PAN=" + PAN, "?Pan=" + PAN, "?%50%41%4e=" + PAN, "?p%61n=" + PAN]) {
  const r = splitPanFromSearch(q);
  assert.equal(r.panRef, null, q);
  assert.equal(r.search, "", q);
}
assert.deepEqual(splitPanFromSearch("?Pan=" + PAN + "&foo=1"), {
  panRef: null,
  search: "?foo=1",
});
assert.deepEqual(splitPanFromSearch("?pan=" + PAN + "&PAN=" + PAN2), {
  panRef: null,
  search: "",
});
assert.deepEqual(splitPanFromSearch("?pan_id=p123456789012&PAN=" + PAN + "&Foo=Bar"), {
  panRef: "p123456789012",
  search: "?Foo=Bar",
});
assert.deepEqual(splitPanFromSearch("?PAN_ID=p123456789012"), {
  panRef: "p123456789012",
  search: "",
});
assert.deepEqual(splitPanFromSearch("?foo=1&bar=2"), { panRef: null, search: "?foo=1&bar=2" });

assert.deepEqual(splitPanFromSearch("?foo=safe&foo=" + PAN + "&bar=1"), {
  panRef: null,
  search: "?foo=safe&bar=1",
});
assert.deepEqual(splitPanFromSearch("?pan_id=" + PAN + "&pan_id=p123456789012"), {
  panRef: "p123456789012",
  search: "",
});
assert.deepEqual(splitPanFromSearch("?%2550%2541%254e=secret&foo=%2541BCDE1234F"), {
  panRef: null,
  search: "",
});

// PAN-shaped tokens are stripped wherever they appear in the query, and `;` is a separator.
assert.deepEqual(splitPanFromSearch("?" + PAN), { panRef: null, search: "" });
assert.deepEqual(splitPanFromSearch("?" + PAN + "=1&foo=2"), { panRef: null, search: "?foo=2" });
assert.deepEqual(splitPanFromSearch("?foo=1;pan=" + PAN), { panRef: null, search: "?foo=1" });
assert.deepEqual(splitPanFromSearch("?foo=1;bar=2;pan=" + PAN), {
  panRef: null,
  search: "?foo=1&bar=2",
});
assert.deepEqual(splitPanFromSearch("?foo=prefix-" + PAN + "&bar=1"), {
  panRef: null,
  search: "?bar=1",
});
assert.deepEqual(splitPanFromSearch("?pan%5B%5D=x&pan%00=y&%5B%5Dpan%5B%5D=z&foo=1"), {
  panRef: null,
  search: "?foo=1",
});
assert.deepEqual(splitPanFromSearch("?" + nested("pan", 8) + "=secret"), {
  panRef: null,
  search: "",
});
assert.deepEqual(splitPanFromSearch("?" + nested("pan", 9) + "=secret"), {
  panRef: null,
  search: "",
});
assert.deepEqual(splitPanFromSearch("?" + nested("foo", 9) + "=secret"), {
  panRef: null,
  search: "",
});
assert.deepEqual(splitPanFromSearch("?foo=" + nested(PAN, 8)), { panRef: null, search: "" });
assert.deepEqual(splitPanFromSearch("?foo=" + nested(PAN, 9)), { panRef: null, search: "" });
// Percent prefixes before a PAN whose first letters are hex digits must not hide it in an
// earlier decoding round (`%AB` would otherwise consume the first two letters).
for (const q of [
  "?q=%25" + PAN,
  "?q=%" + PAN,
  "?q=%3" + PAN,
  "?q=%3" + PAN2,
  "?%" + PAN + "=1",
  "?q=%25%41BCDE1234F",
  "?q=%25%41BCDE1234F&foo=1",
]) {
  const r = splitPanFromSearch(q);
  assert.equal(r.panRef, null, q);
  assert.ok(!r.search.includes("AB"), q + " -> " + r.search);
  assert.ok(!r.search.includes("FG"), q + " -> " + r.search);
}
assert.deepEqual(splitPanFromSearch("?q=%25" + PAN + "&foo=1"), {
  panRef: null,
  search: "?foo=1",
});
// Kept query parameters keep their original raw text, not the multi-decoded value.
assert.deepEqual(splitPanFromSearch("?note=100%2520off&pan=" + PAN), {
  panRef: null,
  search: "?note=100%2520off",
});
assert.deepEqual(splitPanFromSearch("?a=%2541&pan=" + PAN), {
  panRef: null,
  search: "?a=%2541",
});
assert.deepEqual(splitPanFromSearch("?%C2%A0pan%09=x&foo=1"), {
  panRef: null,
  search: "?foo=1",
});
assert.deepEqual(splitPanFromSearch("?pan_id=p123456789012&foo=1"), {
  panRef: "p123456789012",
  search: "?foo=1",
});
assert.deepEqual(splitPanFromSearch("?foo=1;bar=2"), { panRef: null, search: "?foo=1;bar=2" });

// splitPanFromHash: key case, encoding, and PAN-shaped values in hash queries.
assert.deepEqual(splitPanFromHash("#tax?PAN=" + PAN), { panRef: null, hash: "#tax" });
assert.deepEqual(splitPanFromHash("#tax?Pan=" + PAN + "&instrument=1"), {
  panRef: null,
  hash: "#tax?instrument=1",
});
assert.deepEqual(splitPanFromHash("#tax?%50%41%4e=" + PAN + "&instrument=1"), {
  panRef: null,
  hash: "#tax?instrument=1",
});
assert.deepEqual(splitPanFromHash("#tax?pan=" + PAN + "&PAN=" + PAN2), {
  panRef: null,
  hash: "#tax",
});
assert.deepEqual(splitPanFromHash("#tax?foo=" + PAN + "&bar=1"), {
  panRef: null,
  hash: "#tax?bar=1",
});
assert.deepEqual(splitPanFromHash("#tax?foo=" + PAN.toLowerCase() + "&bar=1"), {
  panRef: null,
  hash: "#tax?bar=1",
});
assert.deepEqual(splitPanFromHash("#tax?foo=safe&foo=" + PAN), {
  panRef: null,
  hash: "#tax?foo=safe",
});
assert.deepEqual(splitPanFromHash("#tax?foo=" + PAN + "&foo=safe"), {
  panRef: null,
  hash: "#tax?foo=safe",
});
assert.deepEqual(splitPanFromHash("#tax?foo=safe&foo=" + PAN + "&bar=1"), {
  panRef: null,
  hash: "#tax?foo=safe&bar=1",
});

assert.deepEqual(splitPanFromHash("#tax?pan_id=p123456789012&pan=" + PAN), {
  panRef: "p123456789012",
  hash: "#tax",
});
assert.deepEqual(splitPanFromHash("#" + PAN), { panRef: null, hash: "" });

// A PAN as the fragment base before `?`, a hash query key, `;`, and nested escapes.
assert.deepEqual(splitPanFromHash("#" + PAN + "?foo=1"), { panRef: null, hash: "#?foo=1" });
assert.deepEqual(splitPanFromHash("#" + PAN + "?foo=1&bar=2"), {
  panRef: null,
  hash: "#?foo=1&bar=2",
});
assert.deepEqual(splitPanFromHash("#prefix-" + PAN + "?foo=1"), {
  panRef: null,
  hash: "#?foo=1",
});
assert.deepEqual(splitPanFromHash("#tax?" + PAN + "=1&instrument=2"), {
  panRef: null,
  hash: "#tax?instrument=2",
});
assert.deepEqual(splitPanFromHash("#tax?foo=1;pan=" + PAN), {
  panRef: null,
  hash: "#tax?foo=1",
});
assert.deepEqual(splitPanFromHash("#tax?" + nested("pan", 8) + "=secret"), {
  panRef: null,
  hash: "#tax",
});
assert.deepEqual(splitPanFromHash("#tax?" + nested("pan", 9) + "=secret"), {
  panRef: null,
  hash: "#tax",
});
assert.deepEqual(splitPanFromHash("#tax?foo=" + nested(PAN, 9)), {
  panRef: null,
  hash: "#tax",
});
// Percent-prefixed PANs in the fragment query or base are caught in every decode round.
assert.deepEqual(splitPanFromHash("#tax?foo=%25" + PAN), {
  panRef: null,
  hash: "#tax",
});
assert.deepEqual(splitPanFromHash("#%25" + PAN + "?foo=1"), {
  panRef: null,
  hash: "#?foo=1",
});
assert.deepEqual(splitPanFromHash("#tax?note=100%2520off&pan=" + PAN), {
  panRef: null,
  hash: "#tax?note=100%2520off",
});
// A PAN token anywhere in the fragment base drops the whole base; no partial splice can
// leave another PAN behind.
assert.deepEqual(splitPanFromHash("#ABCDE" + PAN + "1234F"), { panRef: null, hash: "" });
assert.deepEqual(splitPanFromHash("#ABCDE" + PAN + "1234F?foo=1"), {
  panRef: null,
  hash: "#?foo=1",
});
assert.deepEqual(splitPanFromHash("#ABCDEFGHIJ5678K1234F?foo=1"), {
  panRef: null,
  hash: "#?foo=1",
});
assert.deepEqual(splitPanFromHash("#%4ZZZZZ9999Z1BCDE1234F?foo=1"), {
  panRef: null,
  hash: "#?foo=1",
});
// A `pan` key in the fragment base is stripped like one in the query.
assert.deepEqual(splitPanFromHash("#pan=secret?foo=1"), {
  panRef: null,
  hash: "#?foo=1",
});
assert.deepEqual(splitPanFromHash("#pan=" + PAN + "?foo=1"), {
  panRef: null,
  hash: "#?foo=1",
});
assert.deepEqual(splitPanFromHash("#tax"), { panRef: null, hash: "#tax" });
assert.deepEqual(splitPanFromHash("#overview?foo=1"), {
  panRef: null,
  hash: "#overview?foo=1",
});
assert.deepEqual(splitPanFromHash("#" + PAN + "?pan_id=p123456789012&foo=1"), {
  panRef: "p123456789012",
  hash: "#?foo=1",
});
// Property check: random PANs wrapped in percent-encoding layers never survive in the URL,
// in the raw text or in any percent-decoding round.
let propSeed = 0x5eed1234;
const propNext = () => {
  propSeed = (Math.imul(propSeed, 1664525) + 1013904223) >>> 0;
  return propSeed;
};
const letters = "ABCDEFGHIJKLMNOPQRSTUVWXYZ";
const digits = "0123456789";
const panShape = /[A-Za-z]{5}[0-9]{4}[A-Za-z]/;
const decodeOnceTolerant = (value) => {
  if (!value.includes("%")) return value;
  const bytes = [];
  for (let i = 0; i < value.length; ) {
    if (
      value[i] === "%" &&
      i + 2 < value.length &&
      /^[0-9A-Fa-f]{2}$/.test(value.slice(i + 1, i + 3))
    ) {
      bytes.push(parseInt(value.slice(i + 1, i + 3), 16));
      i += 3;
      continue;
    }
    const cp = value.codePointAt(i);
    if (cp === undefined) break;
    const ch = String.fromCodePoint(cp);
    for (const byte of utf8Encoder.encode(ch)) bytes.push(byte);
    i += ch.length;
  }
  return utf8Decoder.decode(new Uint8Array(bytes));
};
const allDecodeRounds = (value) => {
  const rounds = [value];
  let cur = value;
  for (let i = 0; i < 8; i++) {
    if (!cur.includes("%")) break;
    const next = decodeOnceTolerant(cur);
    if (next === cur) break;
    rounds.push(next);
    cur = next;
  }
  return rounds;
};
const propPrefixes = ["", "%", "%25", "%3", "%2", "%25%", "%252", "%%"];
for (let i = 0; i < 250; i++) {
  let pan = "";
  for (let j = 0; j < 5; j++) pan += letters[propNext() % letters.length];
  for (let j = 0; j < 4; j++) pan += digits[propNext() % digits.length];
  pan += letters[propNext() % letters.length];
  const encodeAll = propNext() % 2 === 0;
  let payload = [...pan]
    .map((ch) =>
      encodeAll ? "%" + ch.charCodeAt(0).toString(16).padStart(2, "0") : ch
    )
    .join("");
  payload = propPrefixes[propNext() % propPrefixes.length] + payload;
  const layers = propNext() % 3;
  for (let j = 0; j < layers; j++) payload = payload.replaceAll("%", "%25");
  const mode = propNext() % 5;
  let out;
  let panRef;
  if (mode === 0) {
    const r = splitPanFromSearch("?q=" + payload);
    out = r.search;
    panRef = r.panRef;
  } else if (mode === 1) {
    const r = splitPanFromSearch("?" + payload + "=1");
    out = r.search;
    panRef = r.panRef;
  } else if (mode === 2) {
    const r = splitPanFromSearch("?foo=1&q=" + payload + "&bar=2");
    out = r.search;
    panRef = r.panRef;
  } else if (mode === 3) {
    const r = splitPanFromHash("#tax?foo=" + payload + "&bar=2");
    out = r.hash;
    panRef = r.panRef;
  } else {
    const r = splitPanFromHash("#" + payload + "?foo=1");
    out = r.hash;
    panRef = r.panRef;
  }
  assert.equal(panRef, null, [payload, out]);
  for (const round of allDecodeRounds(out)) {
    assert.ok(!panShape.test(round), [pan, payload, out, round]);
  }
}
// buildSameOriginUrl / normalizeSpaPathname: always same-origin path-only, never throws.
const origin = "https://app.example";
assert.equal(normalizeSpaPathname("//tax"), "/tax");
assert.equal(normalizeSpaPathname("///evil.com"), "/evil.com");
assert.equal(normalizeSpaPathname("/\\evil.com"), "/evil.com");
assert.equal(normalizeSpaPathname("/%2Fevil.com"), "/%2Fevil.com");
assert.equal(normalizeSpaPathname(""), "/");
for (const pathname of [
  "//tax",
  "///tax",
  "//evil.com",
  "/\\evil.com",
  "/%2Fevil.com",
  "/\t//evil.com",
  "http://evil.com/x",
]) {
  const out = buildSameOriginUrl(pathname, "?foo=1", "#tax", origin);
  assert.ok(out.startsWith("/"), [pathname, out]);
  assert.ok(!out.startsWith("//"), [pathname, out]);
  assert.ok(!out.startsWith("/\\"), [pathname, out]);
  assert.ok(!out.includes("\\"), [pathname, out]);
  const u = new URL(out, origin);
  assert.equal(u.origin, origin, [pathname, out]);
  assert.equal(u.search, "?foo=1", [pathname, out]);
  assert.equal(u.hash, "#tax", [pathname, out]);
}
assert.equal(buildSameOriginUrl("//tax", "", "#overview", origin), "/tax#overview");
assert.equal(buildSameOriginUrl("/%2Fevil.com", "", "", origin), "/%2Fevil.com");
// Dot-segment paths whose resolved pathname can start with `//` stay same-origin.
for (const pathname of [
  "/.//evil.com",
  "/..//evil.com",
  "/a/..//evil.com",
  "/%2e//evil.com",
  "/%2e%2e//evil.com",
]) {
  const out = buildSameOriginUrl(pathname, "?foo=1", "#tax", origin);
  assert.ok(out.startsWith("/"), [pathname, out]);
  assert.ok(!out.startsWith("//"), [pathname, out]);
  assert.ok(!out.startsWith("/\\"), [pathname, out]);
  assert.ok(!out.includes("//"), [pathname, out]);
  const u = new URL(out, origin);
  assert.equal(u.origin, origin, [pathname, out]);
  assert.equal(u.search, "?foo=1", [pathname, out]);
  assert.equal(u.hash, "#tax", [pathname, out]);
}
// A full URL supplied as a pathname is still a same-origin path.
assert.equal(buildSameOriginUrl("http://evil.com/x", "", "", origin), "/http:/evil.com/x");

// Fuzz a few thousand generated pathnames: output must always resolve to the same origin.
let seed = 0x5eed1234;
const next = () => {
  seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0;
  return seed;
};
const parts = [
  "",
  ".",
  "..",
  "%2e",
  "%2e%2e",
  "evil.com",
  "tax",
  "a",
  "http:",
  "@evil.com",
  "127.0.0.1:9999",
  "..%2f",
];
const seps = ["/", "//", "///", "\\", "/./", "/../", "%2f", "%5c", "/%2e/"];
const prefixes = ["/", "//", "///", "/\\", ""];
for (let i = 0; i < 4000; i++) {
  const count = 1 + (next() % 4);
  let pathname = prefixes[next() % prefixes.length];
  for (let j = 0; j < count; j++) {
    if (j > 0) pathname += seps[next() % seps.length];
    pathname += parts[next() % parts.length];
  }
  const out = buildSameOriginUrl(pathname, "?foo=1", "#tax", origin);
  assert.ok(out.startsWith("/"), [pathname, out]);
  assert.ok(!out.startsWith("//"), [pathname, out]);
  assert.ok(!out.startsWith("/\\"), [pathname, out]);
  assert.ok(!out.includes("\\"), [pathname, out]);
  assert.ok(!out.includes("//"), [pathname, out]);
  const u = new URL(out, origin);
  assert.equal(u.origin, origin, [pathname, out]);
  assert.equal(u.search, "?foo=1", [pathname, out]);
  assert.equal(u.hash, "#tax", [pathname, out]);
}
"""


def test_frontend_pan_and_url_helpers() -> None:
    node = shutil.which("node")
    assert node is not None, "node is required to test the frontend helpers"
    version = subprocess.run(
        [node, "--version"], cwd=ROOT, capture_output=True, text=True, check=False
    ).stdout.strip()
    match = re.match(r"v?(\d+)\.(\d+)", version)
    assert match is not None, f"could not parse node version from {version!r}"
    major, minor = int(match.group(1)), int(match.group(2))
    assert (major, minor) >= (22, 6), (
        f"Node 22.6 or newer is required to strip TypeScript types from the frontend helpers; "
        f"found {version}"
    )
    result = subprocess.run(
        [node, "--input-type=module", "-e", SCRIPT],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
