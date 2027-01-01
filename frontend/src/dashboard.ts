import { API_BASE_URL, getAuthHeaders, type ClientSummary, type ProductSummary } from "./api";

const searchInput = document.getElementById("clientSearch") as HTMLInputElement;
const tableBody = document.getElementById("clientsTableBody") as HTMLTableSectionElement;
const statusMessage = document.getElementById("clientsStatus") as HTMLParagraphElement;
const emptyMessage = document.getElementById("clientsEmpty") as HTMLParagraphElement;
const noResultsMessage = document.getElementById("clientsNoResults") as HTMLParagraphElement;

const productSearchInput = document.getElementById("productSearch") as HTMLInputElement;
const stockTableBody = document.getElementById("stockTableBody") as HTMLTableSectionElement;
const stockStatusMessage = document.getElementById("stockStatus") as HTMLParagraphElement;
const stockEmptyMessage = document.getElementById("stockEmpty") as HTMLParagraphElement;
const stockNoResultsMessage = document.getElementById("stockNoResults") as HTMLParagraphElement;
const stockRefreshButton = document.getElementById("stockRefreshBtn") as HTMLButtonElement;

let clients: ClientSummary[] = [];
let products: ProductSummary[] = [];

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

function stockStatusFor(
  product: ProductSummary,
): { label: string; className: string; rowClassName: string } {
  if (product.stock_quantity === 0) {
    return { label: "Out of stock", className: "stock-badge stock-badge-out", rowClassName: "stock-row-out" };
  }
  if (product.stock_quantity <= product.critical_threshold) {
    return { label: "Critical", className: "stock-badge stock-badge-critical", rowClassName: "stock-row-critical" };
  }
  return { label: "In stock", className: "stock-badge stock-badge-ok", rowClassName: "" };
}

function renderStock(): void {
  const query = productSearchInput.value.trim().toLowerCase();
  const visible = query
    ? products.filter(
        (product) =>
          product.name.toLowerCase().includes(query) ||
          product.category.toLowerCase().includes(query),
      )
    : products;

  const rows = visible.map((product) => {
    const status = stockStatusFor(product);
    const row = document.createElement("tr");
    if (status.rowClassName) {
      row.className = status.rowClassName;
    }
    const nameCell = document.createElement("td");
    nameCell.textContent = product.name;
    const categoryCell = document.createElement("td");
    categoryCell.textContent = product.category;
    const quantityCell = document.createElement("td");
    quantityCell.textContent = String(product.stock_quantity);
    const thresholdCell = document.createElement("td");
    thresholdCell.textContent = String(product.critical_threshold);
    const statusCell = document.createElement("td");
    const badge = document.createElement("span");
    badge.className = status.className;
    badge.textContent = status.label;
    statusCell.appendChild(badge);
    row.append(nameCell, categoryCell, quantityCell, thresholdCell, statusCell);
    return row;
  });
  stockTableBody.replaceChildren(...rows);
  renderCategoryOptions();

  stockEmptyMessage.hidden = products.length > 0;
  stockNoResultsMessage.hidden = !(products.length > 0 && visible.length === 0);
}

const categoryOptions = document.getElementById("productCategories") as HTMLDataListElement;

/** Suggest the categories already in use in the add-product form (US-13). */
function renderCategoryOptions(): void {
  const categories = [...new Set(products.map((product) => product.category))].sort((a, b) =>
    a.localeCompare(b),
  );
  categoryOptions.replaceChildren(
    ...categories.map((category) => {
      const option = document.createElement("option");
      option.value = category;
      return option;
    }),
  );
}

async function loadStock(): Promise<void> {
  stockStatusMessage.textContent = "Loading stock levels...";
  stockStatusMessage.className = "status-message";
  try {
    // GET /api/products is public and returns the current stock from SQLite (US-10);
    // re-fetching on load/refresh keeps the table in sync with the database.
    const response = await fetch(`${API_BASE_URL}/api/products`);
    if (!response.ok) {
      throw new Error(`Server responded with status ${response.status}`);
    }
    products = (await response.json()) as ProductSummary[];
    stockStatusMessage.textContent = "";
    renderStock();
  } catch {
    products = [];
    stockTableBody.replaceChildren();
    stockEmptyMessage.hidden = true;
    stockNoResultsMessage.hidden = true;
    stockStatusMessage.textContent =
      "Could not load stock levels. Please make sure the backend is running, then try Refresh.";
    stockStatusMessage.className = "status-message status-error";
  }
}

// Reloading the page (or opening the dashboard) re-fetches the clients from SQLite.
searchInput.addEventListener("input", renderClients);
void loadClients();

productSearchInput.addEventListener("input", renderStock);
stockRefreshButton.addEventListener("click", () => {
  void loadStock();
});
void loadStock();

const addProductButton = document.getElementById("addProductBtn") as HTMLButtonElement;
const addProductForm = document.getElementById("addProductForm") as HTMLDivElement;
const addProductFormElement = document.getElementById(
  "addProductFormElement"
) as HTMLFormElement;
const addProductCancelButton = document.getElementById(
  "addProductCancelBtn"
) as HTMLButtonElement;
const addProductStatus = document.getElementById(
  "addProductStatus"
) as HTMLParagraphElement;
const addProductName = document.getElementById("addProductName") as HTMLInputElement;
const addProductCategory = document.getElementById(
  "addProductCategory"
) as HTMLInputElement;
const addProductPrice = document.getElementById(
  "addProductPrice"
) as HTMLInputElement;
const addProductStock = document.getElementById(
  "addProductStock"
) as HTMLInputElement;

function showAddProductForm(show: boolean): void {
  addProductForm.hidden = !show;
  if (!show) {
    addProductStatus.textContent = "";
    addProductStatus.className = "status-message";
    addProductFormElement.reset();
  }
}

addProductButton.addEventListener("click", () => {
  showAddProductForm(true);
});

addProductCancelButton.addEventListener("click", () => {
  showAddProductForm(false);
});

async function addProductSubmit(event: Event): Promise<void> {
  event.preventDefault();

  addProductStatus.textContent = "Adăugare produs...";
  addProductStatus.className = "status-message";

  try {
    const response = await fetch(`${API_BASE_URL}/api/products`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        ...getAuthHeaders(),
      },
      body: JSON.stringify({
        name: addProductName.value.trim(),
        category: addProductCategory.value.trim(),
        price: parseFloat(addProductPrice.value),
        stock_quantity: parseInt(addProductStock.value, 10),
      }),
    });

    if (response.status === 401 || response.status === 403) {
      addProductStatus.textContent =
        "Acces manager necesar. Schimbați în rolul Manager în chat (de ex. \"Sunt manager\") și introduceți codul de 6 cifre, apoi încercați din nou.";
      addProductStatus.className = "status-message status-error";
      return;
    }
    if (!response.ok) {
      let detail = "";
      try {
        detail = (await response.json()).detail ?? "";
      } catch {
        // Ignore malformed error bodies.
      }
      throw new Error(detail || `Serverul a răspuns cu statusul ${response.status}`);
    }

    const created = (await response.json()) as ProductSummary;
    products.push(created);
    products.sort((a, b) => a.name.localeCompare(b.name));
    renderStock();
    addProductStatus.textContent = `Produsul „${created.name}” a fost adăugat.`;
    addProductStatus.className = "status-message status-success";
    addProductName.value = "";
    addProductCategory.value = "";
    addProductPrice.value = "";
    addProductStock.value = "";
    setTimeout(() => showAddProductForm(false), 1500);
  } catch (error) {
    addProductStatus.textContent =
      error instanceof Error ? error.message : "Nu s-a putut adăuga produsul.";
    addProductStatus.className = "status-message status-error";
  }
}

addProductFormElement.addEventListener("submit", addProductSubmit);
