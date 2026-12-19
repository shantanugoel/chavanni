import { useCallback, useEffect, useState } from "react";
import type { components } from "../api/schema";
import { apiJson } from "../lib/api";

type AuthStatusResponse = components["schemas"]["AuthStatusResponse"];

/** Loads `/api/auth/status` and exposes a way to reload it after login/logout. */
export function useAuthStatus(setBannerError: (message: string | null) => void) {
  const [auth, setAuth] = useState<AuthStatusResponse | null>(null);

  const loadAuth = useCallback(async () => {
    try {
      const res = await apiJson<AuthStatusResponse>("/api/auth/status");
      setAuth(res);
    } catch {
      setBannerError("Cannot reach Chavanni server.");
    }
  }, [setBannerError]);

  useEffect(() => {
    void loadAuth();
  }, [loadAuth]);

  return { auth, setAuth, loadAuth };
}
