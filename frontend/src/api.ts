// Shared API access and role token helpers for the chat and dashboard pages.

export const API_BASE_URL = import.meta.env.VITE_API_URL ?? "http://localhost:8000";

export type UserRole = "customer" | "operator" | "manager";

const AUTH_STORAGE_KEY = "languagecrm_auth_v1";

interface StoredAuth {
  role: UserRole;
  token: string;
}

/** A stored client as returned by `GET /api/clients` (see `ClientRecord` in the backend). */
export interface ClientSummary {
  id: number;
  name: string | null;
  phone: string | null;
  email: string | null;
}

/** A product as returned by `GET /api/products` (see `ProductRecord` in the backend). */
export interface ProductSummary {
  id: number;
  name: string;
  category: string;
  price: number;
  stock_quantity: number;
  critical_threshold: number;
}

function readStoredAuth(): StoredAuth | null {
  try {
    const raw = sessionStorage.getItem(AUTH_STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Partial<StoredAuth>;
    if (
      (parsed.role === "customer" || parsed.role === "operator" || parsed.role === "manager") &&
      typeof parsed.token === "string" &&
      parsed.token.length > 0
    ) {
      return { role: parsed.role, token: parsed.token };
    }
  } catch {
    // Ignore storage errors.
  }
  return null;
}

export function getStoredRole(): UserRole {
  return readStoredAuth()?.role ?? "customer";
}

export function getStoredToken(): string | null {
  return readStoredAuth()?.token ?? null;
}

export function setStoredAuth(role: UserRole, token: string): void {
  try {
    sessionStorage.setItem(AUTH_STORAGE_KEY, JSON.stringify({ role, token }));
  } catch {
    // Ignore storage errors.
  }
}

export function clearStoredAuth(): void {
  try {
    sessionStorage.removeItem(AUTH_STORAGE_KEY);
  } catch {
    // Ignore storage errors.
  }
}

export function getAuthHeaders(): Record<string, string> {
  const token = getStoredToken();
  return token ? { Authorization: `Bearer ${token}` } : {};
}
