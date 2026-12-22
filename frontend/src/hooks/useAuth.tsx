import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { useQueryClient } from "@tanstack/react-query";
import { ApiClientError, authApi, refreshSessionToken, setAccessToken } from "../api/client";
import type { AuthResponse, UserProfile } from "../types/api";

interface AuthContextValue {
  user: UserProfile | null;
  isBootstrapping: boolean;
  setSession: (auth: AuthResponse) => void;
  refreshUser: () => Promise<void>;
  signOut: () => Promise<void>;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<UserProfile | null>(null);
  const [isBootstrapping, setIsBootstrapping] = useState(true);
  const queryClient = useQueryClient();
  const sessionVersion = useRef(0);
  const profileRequest = useRef(0);
  const authenticated = useRef(false);

  useEffect(() => {
    let active = true;
    (async () => {
      const restored = await refreshSessionToken();
      if (!active) return;
      if (restored) {
        authenticated.current = true;
        setUser(restored.user);
      }
      setIsBootstrapping(false);
    })();
    return () => {
      active = false;
    };
  }, []);

  const setSession = useCallback((auth: AuthResponse) => {
    authenticated.current = true;
    sessionVersion.current += 1;
    setAccessToken(auth.access_token);
    setUser(auth.user);
  }, []);

  const refreshUser = useCallback(async () => {
    if (!authenticated.current) return;
    const version = sessionVersion.current;
    const request = ++profileRequest.current;
    try {
      const profile = await authApi.me();
      if (version === sessionVersion.current && request === profileRequest.current) setUser(profile);
    } catch (error) {
      if (error instanceof ApiClientError && error.status === 401 && version === sessionVersion.current) {
        authenticated.current = false;
        sessionVersion.current += 1;
        setAccessToken(null);
        setUser(null);
        queryClient.clear();
      }
    }
  }, [queryClient]);

  const signOut = useCallback(async () => {
    authenticated.current = false;
    sessionVersion.current += 1;
    setAccessToken(null);
    setUser(null);
    queryClient.clear();
    try {
      await authApi.logout();
    } catch {
      // The local session is already cleared even if the network is unavailable.
    }
  }, [queryClient]);

  useEffect(() => {
    if (!user) return;
    const onFocus = () => { void refreshUser(); };
    window.addEventListener("focus", onFocus);
    return () => window.removeEventListener("focus", onFocus);
  }, [user?.id, refreshUser]);

  const value = useMemo(
    () => ({ user, isBootstrapping, setSession, refreshUser, signOut }),
    [user, isBootstrapping, setSession, refreshUser, signOut]
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) {
    throw new Error("useAuth must be used inside AuthProvider");
  }
  return ctx;
}
