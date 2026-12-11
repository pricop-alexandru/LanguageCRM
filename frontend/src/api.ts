// Shared API access for the chat and dashboard pages.

export const API_BASE_URL = import.meta.env.VITE_API_URL ?? "http://localhost:8000";

/** A stored client as returned by `GET /api/clients` (see `ClientRecord` in the backend). */
export interface ClientSummary {
  id: number;
  name: string | null;
  phone: string | null;
  email: string | null;
}
