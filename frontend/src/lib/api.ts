/**
 * Axios instance with JWT auth + automatic refresh on 401.
 *
 * Refresh strategy:
 * - On 401, try POST /auth/refresh/ once with the stored refresh token.
 * - If refresh succeeds, update the access token and retry the original request.
 * - If the server refuses the refresh, clear the session and redirect to /login.
 * - If the refresh never got an answer (offline, server error), keep the session
 *   and let the request fail.
 * - Concurrent 401s share a single in-flight refresh promise so we only
 *   ever issue one refresh call per expiry window.
 */
import axios, {
  AxiosError,
  AxiosInstance,
  InternalAxiosRequestConfig,
} from "axios";

import { authStorage } from "./authStorage";

const configuredBaseURL = import.meta.env.VITE_API_BASE_URL;

if (!configuredBaseURL && import.meta.env.PROD) {
  // A production build with no API URL would silently call localhost and fail
  // for every user. Make the misconfiguration impossible to miss.
  throw new Error(
    "VITE_API_BASE_URL is not set. Production builds must define the API base URL " +
      "(set it in the deployment environment before building).",
  );
}

const baseURL = configuredBaseURL ?? "http://localhost:8000/api";

/** Timeout for the synchronous bulk sends (statements to a property, an SMS
 *  to many tenants). Matches the server's 180s gunicorn limit. */
export const BULK_SEND_TIMEOUT_MS = 180_000;

export const api: AxiosInstance = axios.create({
  baseURL,
  withCredentials: false,
  timeout: 10_000,
});

// ----- Request interceptor: attach access token --------------------------
api.interceptors.request.use((config) => {
  const access = authStorage.getAccess();
  if (access && config.headers) {
    config.headers.Authorization = `Bearer ${access}`;
  }
  return config;
});

// ----- Response interceptor: refresh on 401 ------------------------------
let refreshPromise: Promise<string | null> | null = null;

async function refreshAccessToken(): Promise<string | null> {
  const refresh = authStorage.getRefresh();
  if (!refresh) return null;

  try {
    const { data } = await axios.post<{ access: string; refresh?: string }>(
      `${baseURL}/auth/refresh/`,
      { refresh },
      { timeout: 10_000 }
    );
    authStorage.setTokens(data.access, data.refresh);
    return data.access;
  } catch (err) {
    const status = axios.isAxiosError(err) ? err.response?.status : undefined;
    if (status !== 400 && status !== 401 && status !== 403) throw err;
    authStorage.clear();
    return null;
  }
}

interface RetriableConfig extends InternalAxiosRequestConfig {
  _retried?: boolean;
}

api.interceptors.response.use(
  (response) => response,
  async (error: AxiosError) => {
    const original = error.config as RetriableConfig | undefined;
    // /auth/me/ is the first call on launch, usually with an expired access
    // token, so unlike the other auth endpoints it does get a refresh.
    const url = original?.url ?? "";
    const isAuthEndpoint = url.includes("/auth/") && !url.includes("/auth/me/");

    if (
      error.response?.status === 401 &&
      original &&
      !original._retried &&
      !isAuthEndpoint
    ) {
      original._retried = true;

      if (!refreshPromise) {
        refreshPromise = refreshAccessToken().finally(() => {
          refreshPromise = null;
        });
      }
      let newAccess: string | null;
      try {
        newAccess = await refreshPromise;
      } catch (refreshError) {
        return Promise.reject(refreshError);
      }

      if (newAccess) {
        original.headers.Authorization = `Bearer ${newAccess}`;
        return api.request(original);
      }

      // Refresh failed — bounce to login.
      if (typeof window !== "undefined" && window.location.pathname !== "/login") {
        window.location.href = "/login";
      }
    }

    return Promise.reject(error);
  }
);
