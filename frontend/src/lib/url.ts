/**
 * Same-origin SPA URL helpers (issue #85).
 *
 * `history.replaceState` rejects a URL that resolves to another origin, such as `//tax` or
 * `/\evil.com`. Normalize the pathname to one leading slash and verify the resolved origin before
 * passing anything to the History API.
 */

/**
 * Normalize a pathname to one leading slash: control characters removed, backslashes turned into
 * slashes, and every run of slashes collapsed. `//tax` → `/tax`, `/\evil.com` → `/evil.com`.
 */
export function normalizeSpaPathname(pathname: string): string {
  const cleaned = pathname
    .replace(/[\u0000-\u001f\u007f]/g, "")
    .replace(/\\/g, "/")
    .replace(/\/+/g, "/")
    .replace(/^\/+/, "");
  return cleaned ? `/${cleaned}` : "/";
}

/** Build a path-only, same-origin URL that can safely be passed to `history.replaceState`. */
export function buildSameOriginUrl(
  pathname: string,
  search: string,
  hash: string,
  origin: string = window.location.origin
): string {
  const safePath = normalizeSpaPathname(pathname);
  let resolved: URL;
  try {
    resolved = new URL(`${safePath}${search}${hash}`, origin);
  } catch {
    return hash ? (hash.startsWith("#") ? `/${hash}` : `/#${hash}`) : "/";
  }
  const fallback = resolved.hash ? `/${resolved.hash}` : "/";
  if (resolved.origin !== origin) return fallback;
  let outPath = normalizeSpaPathname(resolved.pathname);
  if (
    !outPath.startsWith("/") ||
    outPath.startsWith("//") ||
    outPath.startsWith("/\\") ||
    outPath.includes("\\")
  ) {
    return fallback;
  }
  outPath = `/${outPath.replace(/^\/+/, "")}`;
  const out = `${outPath}${resolved.search}${resolved.hash}`;
  try {
    if (new URL(out, origin).origin !== origin) return fallback;
  } catch {
    return fallback;
  }
  return out;
}
