import {
  API_BASE_URL,
  clearStoredAuth,
  getAuthHeaders,
  getStoredRole,
  setStoredAuth,
  type ClientSummary,
  type UserRole,
} from "./api";

interface ClientRecord extends ClientSummary {
  created: boolean;
}

interface OrderRecord {
  id: number;
  client_id?: number;
  client_name: string | null;
  product_id?: number | null;
  product_name: string;
  quantity: number;
  unit_price: number;
  total_price: number;
  status: string;
  created_at?: string | null;
}

interface CommandResponse {
  received_prompt: string;
  reply: string;
  conversation_id: string | null;
  needs_clarification: boolean;
  missing_fields: Array<"product" | "quantity" | "client" | "phone" | "email">;
  order_ready: boolean;
  client_record: ClientRecord | null;
  order_record: OrderRecord | null;
  role: UserRole;
  auth_token?: string | null;
}

interface ChatMessage {
  align: "user" | "bot";
  text: string;
  timestamp: string;
  order_record?: OrderRecord | null;
  client_record?: ClientRecord | null;
  isError?: boolean;
}

interface PersistedChatState {
  conversationId: string | null;
  messages: ChatMessage[];
}

const STORAGE_KEY = "languagecrm_chat_v1";
const MAX_TEXTAREA_HEIGHT = 120;
const STARTER_PROMPTS = [
  "What products are in the catalog?",
  "I want to order 1 laptop",
  "How many monitors are in stock?",
  "Do you have keyboards available?",
];

const input = document.getElementById("promptInput") as HTMLTextAreaElement;
const button = document.getElementById("sendBtn") as HTMLButtonElement;
const newChatButton = document.getElementById("newChatBtn") as HTMLButtonElement;
const roleBadge = document.getElementById("roleBadge") as HTMLSpanElement;
const dashboardLink = document.getElementById("dashboardLink") as HTMLAnchorElement;
const chatLog = document.getElementById("chatLog") as HTMLDivElement;

const ROLE_LABELS: Record<UserRole, string> = {
  customer: "Customer",
  operator: "Operator",
  manager: "Manager",
};

function renderRoleState(role: UserRole): void {
  roleBadge.textContent = ROLE_LABELS[role];
  roleBadge.className = `role-badge role-${role}`;
  dashboardLink.hidden = role === "customer";
}

let isSending = false;
// Keeps the backend conversation context so clarification answers (e.g. "5") are understood.
let conversationId: string | null = null;
let messages: ChatMessage[] = [];
let activeRequestToken = 0;
let activeAbortController: AbortController | null = null;

function formatTimestamp(date: Date = new Date()): string {
  const hours = String(date.getHours()).padStart(2, "0");
  const minutes = String(date.getMinutes()).padStart(2, "0");
  return `${hours}:${minutes}`;
}

function scrollToBottom(): void {
  chatLog.scrollTop = chatLog.scrollHeight;
}

/**
 * Parses inline `**bold**` spans using DOM text nodes only so arbitrary HTML
 * characters (`&`, `<`, `>`, `"`, `'`) are never interpreted as markup.
 */
function appendInlineFormatted(parent: HTMLElement, line: string): void {
  const boldPattern = /\*\*(.+?)\*\*/g;
  let lastIndex = 0;
  let match: RegExpExecArray | null;

  while ((match = boldPattern.exec(line)) !== null) {
    if (match.index > lastIndex) {
      parent.appendChild(document.createTextNode(line.slice(lastIndex, match.index)));
    }
    const strong = document.createElement("strong");
    strong.textContent = match[1];
    parent.appendChild(strong);
    lastIndex = boldPattern.lastIndex;
  }

  if (lastIndex < line.length) {
    parent.appendChild(document.createTextNode(line.slice(lastIndex)));
  }
}

/**
 * Safely renders plain text with `**bold**`, `- ` / `* ` bullet lists,
 * and line breaks into a DocumentFragment without allowing raw HTML injection.
 */
export function renderFormattedText(text: string): DocumentFragment {
  const fragment = document.createDocumentFragment();
  const lines = text.replace(/\r\n?/g, "\n").split("\n");

  let currentList: HTMLUListElement | null = null;
  let currentParagraph: HTMLParagraphElement | null = null;

  const flushParagraph = (): void => {
    if (currentParagraph) {
      fragment.appendChild(currentParagraph);
      currentParagraph = null;
    }
  };

  const flushList = (): void => {
    if (currentList) {
      fragment.appendChild(currentList);
      currentList = null;
    }
  };

  for (const line of lines) {
    const bulletMatch = line.match(/^\s*[-*]\s+(.*)$/);
    if (bulletMatch) {
      flushParagraph();
      if (!currentList) {
        currentList = document.createElement("ul");
        currentList.className = "md-list";
      }
      const item = document.createElement("li");
      appendInlineFormatted(item, bulletMatch[1]);
      currentList.appendChild(item);
      continue;
    }

    flushList();

    if (line.trim() === "") {
      flushParagraph();
      continue;
    }

    if (!currentParagraph) {
      currentParagraph = document.createElement("p");
      currentParagraph.className = "md-paragraph";
    } else {
      currentParagraph.appendChild(document.createElement("br"));
    }
    appendInlineFormatted(currentParagraph, line);
  }

  flushParagraph();
  flushList();

  if (!fragment.hasChildNodes() && text.length > 0) {
    fragment.appendChild(document.createTextNode(text));
  }

  return fragment;
}

function createOrderReceiptCard(order: OrderRecord): HTMLDivElement {
  const card = document.createElement("div");
  card.className = "receipt-card";

  const header = document.createElement("div");
  header.className = "receipt-header";

  const badge = document.createElement("span");
  badge.className = "receipt-badge";
  badge.textContent = `Order #${order.id}`;

  const statusPill = document.createElement("span");
  statusPill.className = "receipt-status";
  statusPill.textContent = order.status;

  header.append(badge, statusPill);

  const summary = document.createElement("div");
  summary.className = "receipt-summary";
  summary.textContent = `${order.quantity}x ${order.product_name} · ${order.client_name ?? ""}`;

  const totalRow = document.createElement("div");
  totalRow.className = "receipt-total";

  const totalLabel = document.createElement("span");
  totalLabel.className = "receipt-total-label";
  totalLabel.textContent = "Total";

  const totalValue = document.createElement("span");
  totalValue.className = "receipt-total-value";
  totalValue.textContent = `${order.total_price.toFixed(2)} RON`;

  totalRow.append(totalLabel, totalValue);
  card.append(header, summary, totalRow);
  return card;
}

function createClientBadge(client: ClientRecord): HTMLDivElement {
  const badge = document.createElement("div");
  badge.className = "client-badge";
  const clientLabel = client.name ?? "-";
  const stateLabel = client.created ? "New" : "Existing";
  badge.textContent = `Client #${client.id} · ${clientLabel} (${stateLabel})`;
  return badge;
}

function populateMessageBubble(bubble: HTMLDivElement, msg: ChatMessage): void {
  if (msg.align === "bot" && !msg.isError) {
    bubble.replaceChildren(renderFormattedText(msg.text));
    if (msg.order_record) {
      bubble.appendChild(createOrderReceiptCard(msg.order_record));
    } else if (msg.client_record) {
      bubble.appendChild(createClientBadge(msg.client_record));
    }
  } else {
    bubble.textContent = msg.text;
  }
}

function createTimestampElement(timestamp: string): HTMLSpanElement {
  const timeEl = document.createElement("span");
  timeEl.className = "message-time";
  timeEl.textContent = timestamp;
  return timeEl;
}

function clearWelcomeState(): void {
  const welcome = chatLog.querySelector(".welcome-card");
  if (welcome) {
    welcome.remove();
  }
}

function renderWelcomeState(): void {
  const card = document.createElement("div");
  card.className = "welcome-card";

  const title = document.createElement("h2");
  title.className = "welcome-title";
  title.textContent = "LanguageCRM Assistant";

  const subtitle = document.createElement("p");
  subtitle.className = "welcome-subtitle";
  subtitle.textContent =
    "Browse products, check stock, place orders, or register clients in Romanian or English.";

  const chips = document.createElement("div");
  chips.className = "starter-chips";

  for (const prompt of STARTER_PROMPTS) {
    const chip = document.createElement("button");
    chip.type = "button";
    chip.className = "starter-chip";
    chip.textContent = prompt;
    chip.addEventListener("click", () => {
      if (!isSending) {
        void sendPrompt(prompt);
      }
    });
    chips.appendChild(chip);
  }

  card.append(title, subtitle, chips);
  chatLog.replaceChildren(card);
}

function appendMessageElement(msg: ChatMessage): HTMLDivElement {
  clearWelcomeState();

  const row = document.createElement("div");
  row.className = `message-row ${msg.align}`;

  const bubble = document.createElement("div");
  const bubbleClass =
    msg.align === "user" ? "bubble-user" : msg.isError ? "bubble-error" : "bubble-bot";
  bubble.className = `bubble ${bubbleClass}`;
  populateMessageBubble(bubble, msg);

  row.append(bubble, createTimestampElement(msg.timestamp));
  chatLog.appendChild(row);
  scrollToBottom();
  return bubble;
}

function appendLoadingRow(): { row: HTMLDivElement; bubble: HTMLDivElement } {
  clearWelcomeState();

  const row = document.createElement("div");
  row.className = "message-row bot";

  const bubble = document.createElement("div");
  bubble.className = "bubble bubble-loading";
  bubble.setAttribute("aria-label", "Assistant is typing");

  const dots = document.createElement("span");
  dots.className = "typing-dots";
  for (let i = 0; i < 3; i += 1) {
    dots.appendChild(document.createElement("span"));
  }
  bubble.appendChild(dots);

  row.appendChild(bubble);
  chatLog.appendChild(row);
  scrollToBottom();
  return { row, bubble };
}

function savePersistedChat(): void {
  const payload: PersistedChatState = { conversationId, messages };
  try {
    sessionStorage.setItem(STORAGE_KEY, JSON.stringify(payload));
  } catch {
    // Ignore storage quota or private-mode errors so chat remains usable.
  }
}

function loadPersistedChat(): void {
  try {
    const raw = sessionStorage.getItem(STORAGE_KEY);
    if (!raw) {
      renderWelcomeState();
      return;
    }

    const parsed = JSON.parse(raw) as Partial<PersistedChatState>;
    if (!parsed || !Array.isArray(parsed.messages)) {
      renderWelcomeState();
      return;
    }

    conversationId = typeof parsed.conversationId === "string" ? parsed.conversationId : null;
    messages = parsed.messages.filter(
      (item): item is ChatMessage =>
        Boolean(item) &&
        (item.align === "user" || item.align === "bot") &&
        typeof item.text === "string" &&
        typeof item.timestamp === "string"
    );

    if (messages.length === 0) {
      renderWelcomeState();
      return;
    }

    chatLog.replaceChildren();
    for (const msg of messages) {
      appendMessageElement(msg);
    }
  } catch {
    conversationId = null;
    messages = [];
    renderWelcomeState();
  }
}

function resizeTextarea(): void {
  input.style.height = "auto";
  const nextHeight = Math.min(input.scrollHeight, MAX_TEXTAREA_HEIGHT);
  input.style.height = `${nextHeight}px`;
  input.style.overflowY = input.scrollHeight > MAX_TEXTAREA_HEIGHT ? "auto" : "hidden";
}

function updateSendButtonState(): void {
  button.disabled = isSending || input.value.trim().length === 0;
}

async function sendPrompt(rawPrompt: string): Promise<void> {
  const promptText = rawPrompt.trim();
  if (!promptText || isSending) return;

  input.value = "";
  resizeTextarea();
  isSending = true;
  updateSendButtonState();

  const userMessage: ChatMessage = {
    align: "user",
    text: promptText,
    timestamp: formatTimestamp(),
  };
  messages.push(userMessage);
  savePersistedChat();
  appendMessageElement(userMessage);

  const { row: loadingRow, bubble: loadingBubble } = appendLoadingRow();
  const requestToken = ++activeRequestToken;
  activeAbortController?.abort();
  const abortController = new AbortController();
  activeAbortController = abortController;

  try {
    const response = await fetch(`${API_BASE_URL}/api/command`, {
      method: "POST",
      headers: { "Content-Type": "application/json", ...getAuthHeaders() },
      body: JSON.stringify({ prompt: promptText, conversation_id: conversationId }),
      signal: abortController.signal,
    });

    if (response.status === 401) {
      clearStoredAuth();
      renderRoleState("customer");
    }

    if (!response.ok) {
      throw new Error(`Server responded with status ${response.status}`);
    }

    const data: CommandResponse = await response.json();
    if (requestToken !== activeRequestToken) return;

    if (data.auth_token === "") {
      clearStoredAuth();
      renderRoleState("customer");
    } else if (data.auth_token) {
      setStoredAuth(data.role, data.auth_token);
      renderRoleState(data.role);
    } else {
      renderRoleState(data.role);
    }

    conversationId = data.conversation_id;
    const botMessage: ChatMessage = {
      align: "bot",
      text: data.reply,
      timestamp: formatTimestamp(),
      order_record: data.order_record ?? null,
      client_record: data.client_record ?? null,
    };
    messages.push(botMessage);
    savePersistedChat();

    loadingBubble.className = "bubble bubble-bot";
    loadingBubble.removeAttribute("aria-label");
    populateMessageBubble(loadingBubble, botMessage);
    loadingRow.appendChild(createTimestampElement(botMessage.timestamp));
    scrollToBottom();
  } catch {
    if (requestToken !== activeRequestToken) return;

    const errorMessage: ChatMessage = {
      align: "bot",
      text: "Network error: could not reach the server. Please try again.",
      timestamp: formatTimestamp(),
      isError: true,
    };
    messages.push(errorMessage);
    savePersistedChat();

    loadingBubble.className = "bubble bubble-error";
    loadingBubble.removeAttribute("aria-label");
    populateMessageBubble(loadingBubble, errorMessage);
    loadingRow.appendChild(createTimestampElement(errorMessage.timestamp));
    scrollToBottom();
  } finally {
    if (requestToken === activeRequestToken) {
      isSending = false;
      activeAbortController = null;
      updateSendButtonState();
      input.focus();
    }
  }
}

function startNewChat(): void {
  activeRequestToken += 1;
  activeAbortController?.abort();
  activeAbortController = null;
  isSending = false;
  conversationId = null;
  messages = [];

  try {
    sessionStorage.removeItem(STORAGE_KEY);
  } catch {
    // Ignore storage errors.
  }

  renderWelcomeState();
  updateSendButtonState();
  input.focus();
}

input.addEventListener("input", () => {
  resizeTextarea();
  updateSendButtonState();
});

input.addEventListener("keydown", (event: KeyboardEvent) => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    void sendPrompt(input.value);
  }
});

button.addEventListener("click", () => {
  void sendPrompt(input.value);
});

newChatButton.addEventListener("click", startNewChat);

renderRoleState(getStoredRole());
loadPersistedChat();
resizeTextarea();
updateSendButtonState();
