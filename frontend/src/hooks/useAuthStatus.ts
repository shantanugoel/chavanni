import { useCallback, useEffect, useState } from "react";
import type { components } from "../api/schema";
import { apiJson } from "../lib/api";

type AuthStatusResponse = components["schemas"]["AuthStatusResponse"];

/** Loads `/api/auth/status` and exposes a way to reload it after login/logout. */
export function useAuthStatus(setBannerError: (message: string | null) => void) {
  const [auth, setAuth] = useState<AuthStatusResponse | null>(null);
  const [authError, setAuthError] = useState<string | null>(null);

  const loadAuth = useCallback(async () => {
    setAuthError(null);
    try {
      const res = await apiJson<AuthStatusResponse>("/api/auth/status");
      setAuth(res);
    } catch (err) {
      const message =
        err instanceof Error && err.message ? err.message : "Chavanni can't be reached.";
      setAuthError(message);
      setBannerError(null);
    }
  }, [setBannerError]);

  useEffect(() => {
    void loadAuth();
  }, [loadAuth]);

  return { auth, setAuth, authError, loadAuth };
}
