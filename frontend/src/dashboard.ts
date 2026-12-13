import { API_BASE_URL, getAuthHeaders, type ClientSummary } from "./api";

const searchInput = document.getElementById("clientSearch") as HTMLInputElement;
const tableBody = document.getElementById("clientsTableBody") as HTMLTableSectionElement;
const statusMessage = document.getElementById("clientsStatus") as HTMLParagraphElement;
const emptyMessage = document.getElementById("clientsEmpty") as HTMLParagraphElement;
const noResultsMessage = document.getElementById("clientsNoResults") as HTMLParagraphElement;

let clients: ClientSummary[] = [];

function renderClients(): void {
  const query = searchInput.value.trim().toLowerCase();
  const visible = query
    ? clients.filter((client) => (client.name ?? "").toLowerCase().includes(query))
    : clients;

  const rows = visible.map((client) => {
    const row = document.createElement("tr");
    const values: Array<string | number> = [
      client.id,
      client.name ?? "-",
      client.phone ?? "-",
      client.email ?? "-",
    ];
    for (const value of values) {
      const cell = document.createElement("td");
      cell.textContent = String(value);
      row.appendChild(cell);
    }
    return row;
  });
  tableBody.replaceChildren(...rows);

  emptyMessage.hidden = clients.length > 0;
  noResultsMessage.hidden = !(clients.length > 0 && visible.length === 0);
}

async function loadClients(): Promise<void> {
  statusMessage.textContent = "Loading clients...";
  statusMessage.className = "status-message";
  try {
    const response = await fetch(`${API_BASE_URL}/api/clients`, {
      headers: getAuthHeaders(),
    });
    if (response.status === 401 || response.status === 403) {
      clients = [];
      tableBody.replaceChildren();
      emptyMessage.hidden = true;
      noResultsMessage.hidden = true;
      statusMessage.textContent =
        "Operator or Manager access required. Switch roles in Chat (e.g. \"I am manager\") and enter your 6-digit authenticator code, then return here.";
      statusMessage.className = "status-message status-error";
      return;
    }
    if (!response.ok) {
      throw new Error(`Server responded with status ${response.status}`);
    }
    clients = (await response.json()) as ClientSummary[];
    statusMessage.textContent = "";
    renderClients();
  } catch {
    clients = [];
    tableBody.replaceChildren();
    emptyMessage.hidden = true;
    noResultsMessage.hidden = true;
    statusMessage.textContent =
      "Could not load clients. Please make sure the backend is running, then reload the page.";
    statusMessage.className = "status-message status-error";
  }
}

// Reloading the page (or opening the dashboard) re-fetches the clients from SQLite.
searchInput.addEventListener("input", renderClients);
void loadClients();
