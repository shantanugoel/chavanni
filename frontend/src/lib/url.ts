/**
 * Same-origin SPA URL helpers (issue #85).
 *
 * `history.replaceState` rejects a URL that resolves to another origin, such as `//tax` or
 * `/\evil.com`. Normalize the pathname to one leading slash and verify the resolved origin before
 * passing anything to the History API.
 */

/** `//tax` → `/tax`, `/\evil.com` → `/evil.com`, control characters removed. */
export function normalizeSpaPathname(pathname: string): string {
  const cleaned = pathname
    .replace(/[\u0000-\u001f\u007f]/g, "")
    .replace(/\\/g, "/")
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
  try {
    const resolved = new URL(`${safePath}${search}${hash}`, origin);
    if (resolved.origin !== origin) return "/";
    return `${resolved.pathname}${resolved.search}${resolved.hash}`;
  } catch {
    return "/";
  }
}
