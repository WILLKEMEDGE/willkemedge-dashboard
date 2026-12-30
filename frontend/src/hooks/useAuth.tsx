/**
 * Auth context — exposes the current user and login/logout actions.
 *
 * On mount, if a token exists in storage we hit /auth/me/ to validate it.
 * If the server rejects it the storage is cleared so the next render bounces to
 * login. Being offline is not a rejection: the session is kept.
 */
import {
  ReactNode,
  createContext,
  useCallback,
  useContext,
  useEffect,
  useState,
} from "react";

import { isAxiosError } from "axios";

import { fetchCurrentUser, login as apiLogin, logout as apiLogout } from "@/lib/auth";
import { StoredUser, authStorage } from "@/lib/authStorage";

interface AuthContextValue {
  user: StoredUser | null;
  isLoading: boolean;
  login: (email: string, password: string) => Promise<void>;
  logout: () => Promise<void>;
  /** The person's own record changed (Settings → Edit profile): show it everywhere. */
  updateUser: (user: StoredUser) => void;
}

const AuthContext = createContext<AuthContextValue | undefined>(undefined);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<StoredUser | null>(() => authStorage.getUser());
  const [isLoading, setIsLoading] = useState<boolean>(() => Boolean(authStorage.getAccess()));

  useEffect(() => {
    if (!authStorage.getAccess()) {
      setIsLoading(false);
      return;
    }
    let cancelled = false;
    fetchCurrentUser()
      .then((current) => {
        if (!cancelled) setUser(current);
      })
      .catch((err: unknown) => {
        const status = isAxiosError(err) ? err.response?.status : undefined;
        if (!cancelled && (status === 401 || status === 403)) {
          authStorage.clear();
          setUser(null);
        }
      })
      .finally(() => {
        if (!cancelled) setIsLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const login = useCallback(async (email: string, password: string) => {
    const next = await apiLogin(email, password);
    setUser(next);
  }, []);

  const logout = useCallback(async () => {
    await apiLogout();
    setUser(null);
  }, []);

  const updateUser = useCallback((next: StoredUser) => {
    authStorage.setUser(next);
    setUser(next);
  }, []);

  return (
    <AuthContext.Provider value={{ user, isLoading, login, logout, updateUser }}>
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error("useAuth must be used inside <AuthProvider>");
  return ctx;
}
