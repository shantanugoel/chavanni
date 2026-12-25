import { describe, expect, it } from "vitest";
import {
  accountNameWithOwner,
  maskPanText,
  setKnownPans,
  splitPanFromHash,
  splitPanFromSearch,
} from "./pan";

const PAN = "ABCDE1234F";
const PAN2 = "FGHIJ5678K";

function nestedEncode(value: string, rounds: number): string {
  let out = [...value]
    .map((ch) => "%" + ch.charCodeAt(0).toString(16).padStart(2, "0"))
    .join("");
  for (let i = 1; i < rounds; i++) out = out.replaceAll("%", "%25");
  return out;
}

describe("accountNameWithOwner", () => {
  it("puts the masked owner PAN next to an account name", () => {
    expect(accountNameWithOwner("Manual · HOME-1", PAN)).toBe("Manual · HOME-1 (••••••234F)");
    expect(accountNameWithOwner("Manual · HOME-1", null)).toBe("Manual · HOME-1");
  });
});

describe("maskPanText", () => {
  it("masks a PAN even when it is glued inside a longer file name", () => {
    setKnownPans([]);
    expect(maskPanText("idAAAPZ5454Q01011990.csv")).toBe("id••••••454Q01011990.csv");
    expect(maskPanText("report-ZZZZZ9999Z-2026.csv")).toBe("report-••••••999Z-2026.csv");
  });

  it("masks the family's own PAN in any spelling", () => {
    setKnownPans([PAN]);
    expect(maskPanText("ABCDE 1234 F statement.csv")).toBe("••••••234F statement.csv");
    expect(maskPanText("abcde-1234-f.csv")).toBe("••••••234F.csv");
    setKnownPans([]);
  });
});

describe("splitPanFromSearch", () => {
  it("strips PAN keys, PAN-shaped values, semicolon separators, and nested encodings while keeping safe params", () => {
    for (const q of [`?PAN=${PAN}`, `?Pan=${PAN}`, `?%50%41%4e=${PAN}`, `?p%61n=${PAN}`]) {
      expect(splitPanFromSearch(q)).toEqual({ panRef: null, search: "" });
    }
    expect(splitPanFromSearch(`?Pan=${PAN}&foo=1`)).toEqual({ panRef: null, search: "?foo=1" });
    expect(splitPanFromSearch(`?pan=${PAN}&PAN=${PAN2}`)).toEqual({ panRef: null, search: "" });
    expect(splitPanFromSearch(`?pan_id=p123456789012&PAN=${PAN}&Foo=Bar`)).toEqual({
      panRef: "p123456789012",
      search: "?Foo=Bar",
    });
    expect(splitPanFromSearch("?PAN_ID=p123456789012")).toEqual({
      panRef: "p123456789012",
      search: "",
    });
    expect(splitPanFromSearch("?foo=1&bar=2")).toEqual({ panRef: null, search: "?foo=1&bar=2" });
    expect(splitPanFromSearch(`?foo=safe&foo=${PAN}&bar=1`)).toEqual({
      panRef: null,
      search: "?foo=safe&bar=1",
    });
    expect(splitPanFromSearch(`?pan_id=${PAN}&pan_id=p123456789012`)).toEqual({
      panRef: "p123456789012",
      search: "",
    });
    expect(splitPanFromSearch("?%2550%2541%254e=secret&foo=%2541BCDE1234F")).toEqual({
      panRef: null,
      search: "",
    });
    expect(splitPanFromSearch(`?${PAN}`)).toEqual({ panRef: null, search: "" });
    expect(splitPanFromSearch(`?${PAN}=1&foo=2`)).toEqual({ panRef: null, search: "?foo=2" });
    expect(splitPanFromSearch(`?foo=1;pan=${PAN}`)).toEqual({ panRef: null, search: "?foo=1" });
    expect(splitPanFromSearch(`?foo=1;bar=2;pan=${PAN}`)).toEqual({
      panRef: null,
      search: "?foo=1&bar=2",
    });
    expect(splitPanFromSearch(`?foo=prefix-${PAN}&bar=1`)).toEqual({
      panRef: null,
      search: "?bar=1",
    });
    expect(splitPanFromSearch("?pan%5B%5D=x&pan%00=y&%5B%5Dpan%5B%5D=z&foo=1")).toEqual({
      panRef: null,
      search: "?foo=1",
    });
    expect(splitPanFromSearch(`?${nestedEncode("pan", 8)}=secret`)).toEqual({ panRef: null, search: "" });
    expect(splitPanFromSearch(`?${nestedEncode("pan", 9)}=secret`)).toEqual({ panRef: null, search: "" });
    expect(splitPanFromSearch(`?${nestedEncode("foo", 9)}=secret`)).toEqual({ panRef: null, search: "" });
    expect(splitPanFromSearch(`?foo=${nestedEncode(PAN, 8)}`)).toEqual({ panRef: null, search: "" });
    expect(splitPanFromSearch(`?foo=${nestedEncode(PAN, 9)}`)).toEqual({ panRef: null, search: "" });

    for (const q of [
      `?q=%25${PAN}`,
      `?q=%${PAN}`,
      `?q=%3${PAN}`,
      `?q=%3${PAN2}`,
      `?%${PAN}=1`,
      "?q=%25%41BCDE1234F",
      "?q=%25%41BCDE1234F&foo=1",
    ]) {
      const r = splitPanFromSearch(q);
      expect(r.panRef).toBeNull();
      expect(r.search).not.toContain("AB");
      expect(r.search).not.toContain("FG");
    }
    expect(splitPanFromSearch(`?q=%25${PAN}&foo=1`)).toEqual({ panRef: null, search: "?foo=1" });
    expect(splitPanFromSearch(`?note=100%2520off&pan=${PAN}`)).toEqual({
      panRef: null,
      search: "?note=100%2520off",
    });
    expect(splitPanFromSearch(`?a=%2541&pan=${PAN}`)).toEqual({ panRef: null, search: "?a=%2541" });
    expect(splitPanFromSearch("?%C2%A0pan%09=x&foo=1")).toEqual({ panRef: null, search: "?foo=1" });
    expect(splitPanFromSearch("?pan_id=p123456789012&foo=1")).toEqual({
      panRef: "p123456789012",
      search: "?foo=1",
    });
    expect(splitPanFromSearch("?foo=1;bar=2")).toEqual({ panRef: null, search: "?foo=1;bar=2" });
  });
});

describe("splitPanFromHash", () => {
  it("strips PANs from hash bases and hash queries without altering safe params", () => {
    expect(splitPanFromHash(`#tax?PAN=${PAN}`)).toEqual({ panRef: null, hash: "#tax" });
    expect(splitPanFromHash(`#tax?Pan=${PAN}&instrument=1`)).toEqual({
      panRef: null,
      hash: "#tax?instrument=1",
    });
    expect(splitPanFromHash(`#tax?%50%41%4e=${PAN}&instrument=1`)).toEqual({
      panRef: null,
      hash: "#tax?instrument=1",
    });
    expect(splitPanFromHash(`#tax?pan=${PAN}&PAN=${PAN2}`)).toEqual({ panRef: null, hash: "#tax" });
    expect(splitPanFromHash(`#tax?foo=${PAN}&bar=1`)).toEqual({ panRef: null, hash: "#tax?bar=1" });
    expect(splitPanFromHash(`#tax?foo=${PAN.toLowerCase()}&bar=1`)).toEqual({
      panRef: null,
      hash: "#tax?bar=1",
    });
    expect(splitPanFromHash(`#tax?foo=safe&foo=${PAN}&bar=1`)).toEqual({
      panRef: null,
      hash: "#tax?foo=safe&bar=1",
    });
    expect(splitPanFromHash(`#tax?pan_id=p123456789012&pan=${PAN}`)).toEqual({
      panRef: "p123456789012",
      hash: "#tax",
    });
    expect(splitPanFromHash(`#${PAN}`)).toEqual({ panRef: null, hash: "" });
    expect(splitPanFromHash(`#${PAN}?foo=1&bar=2`)).toEqual({ panRef: null, hash: "#?foo=1&bar=2" });
    expect(splitPanFromHash(`#prefix-${PAN}?foo=1`)).toEqual({ panRef: null, hash: "#?foo=1" });
    expect(splitPanFromHash(`#tax?${PAN}=1&instrument=2`)).toEqual({
      panRef: null,
      hash: "#tax?instrument=2",
    });
    expect(splitPanFromHash(`#tax?foo=1;pan=${PAN}`)).toEqual({ panRef: null, hash: "#tax?foo=1" });
    expect(splitPanFromHash(`#tax?${nestedEncode("pan", 9)}=secret`)).toEqual({
      panRef: null,
      hash: "#tax",
    });
    expect(splitPanFromHash(`#tax?foo=${nestedEncode(PAN, 9)}`)).toEqual({
      panRef: null,
      hash: "#tax",
    });
    expect(splitPanFromHash(`#tax?foo=%25${PAN}`)).toEqual({ panRef: null, hash: "#tax" });
    expect(splitPanFromHash(`#%25${PAN}?foo=1`)).toEqual({ panRef: null, hash: "#?foo=1" });
    expect(splitPanFromHash(`#tax?note=100%2520off&pan=${PAN}`)).toEqual({
      panRef: null,
      hash: "#tax?note=100%2520off",
    });
    expect(splitPanFromHash(`#ABCDE${PAN}1234F`)).toEqual({ panRef: null, hash: "" });
    expect(splitPanFromHash(`#ABCDE${PAN}1234F?foo=1`)).toEqual({ panRef: null, hash: "#?foo=1" });
    expect(splitPanFromHash("#%4ZZZZZ9999Z1BCDE1234F?foo=1")).toEqual({
      panRef: null,
      hash: "#?foo=1",
    });
    expect(splitPanFromHash("#pan=secret?foo=1")).toEqual({ panRef: null, hash: "#?foo=1" });
    expect(splitPanFromHash(`#pan=${PAN}?foo=1`)).toEqual({ panRef: null, hash: "#?foo=1" });
    expect(splitPanFromHash("#tax")).toEqual({ panRef: null, hash: "#tax" });
    expect(splitPanFromHash(`#${PAN}?pan_id=p123456789012&foo=1`)).toEqual({
      panRef: "p123456789012",
      hash: "#?foo=1",
    });
  });

  it("never leaves a PAN behind across nested percent-encoding rounds", () => {
    const utf8Encoder = new TextEncoder();
    const utf8Decoder = new TextDecoder();
    const letters = "ABCDEFGHIJKLMNOPQRSTUVWXYZ";
    const digits = "0123456789";
    const panShape = /[A-Za-z]{5}[0-9]{4}[A-Za-z]/;
    const propPrefixes = ["", "%", "%25", "%3", "%2", "%25%", "%252", "%%"];
    let seed = 0x5eed1234;
    const next = () => {
      seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0;
      return seed;
    };
    const decodeOnce = (value: string) => {
      if (!value.includes("%")) return value;
      const bytes: number[] = [];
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
        for (const b of utf8Encoder.encode(ch)) bytes.push(b);
        i += ch.length;
      }
      return utf8Decoder.decode(new Uint8Array(bytes));
    };
    const allRounds = (value: string) => {
      const rounds = [value];
      let cur = value;
      for (let i = 0; i < 8; i++) {
        if (!cur.includes("%")) break;
        const n = decodeOnce(cur);
        if (n === cur) break;
        rounds.push(n);
        cur = n;
      }
      return rounds;
    };

    for (let i = 0; i < 150; i++) {
      let pan = "";
      for (let j = 0; j < 5; j++) pan += letters[next() % letters.length];
      for (let j = 0; j < 4; j++) pan += digits[next() % digits.length];
      pan += letters[next() % letters.length];
      const encodeAll = next() % 2 === 0;
      let payload = [...pan]
        .map((ch) => (encodeAll ? "%" + ch.charCodeAt(0).toString(16).padStart(2, "0") : ch))
        .join("");
      payload = propPrefixes[next() % propPrefixes.length] + payload;
      const layers = next() % 3;
      for (let j = 0; j < layers; j++) payload = payload.replaceAll("%", "%25");
      const mode = next() % 5;
      const result =
        mode === 0
          ? splitPanFromSearch(`?q=${payload}`)
          : mode === 1
            ? splitPanFromSearch(`?${payload}=1`)
            : mode === 2
              ? splitPanFromSearch(`?foo=1&q=${payload}&bar=2`)
              : mode === 3
                ? splitPanFromHash(`#tax?foo=${payload}&bar=2`)
                : splitPanFromHash(`#${payload}?foo=1`);
      expect(result.panRef).toBeNull();
      const out = "search" in result ? result.search : result.hash;
      for (const round of allRounds(out)) {
        expect(panShape.test(round)).toBe(false);
      }
    }
  });
});
