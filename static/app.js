const authScreen = document.querySelector("#auth-screen");
const appFrame = document.querySelector("#app-frame");
const loginForm = document.querySelector("#login-form");
const registerForm = document.querySelector("#register-form");
const showLogin = document.querySelector("#show-login");
const showRegister = document.querySelector("#show-register");
const authError = document.querySelector("#auth-error");
const accountLabel = document.querySelector("#account-label");
const planLabel = document.querySelector("#plan-label");
const userLabel = document.querySelector("#user-label");
const logoutButton = document.querySelector("#logout");
const newChatButton = document.querySelector("#new-chat");
const upgradeButton = document.querySelector("#upgrade");
const billingModal = document.querySelector("#billing-modal");
const activatePremium = document.querySelector("#activate-premium");
const closeBilling = document.querySelector("#close-billing");
const billingPrice = document.querySelector("#billing-price");
const planCardTitle = document.querySelector("#plan-card-title");
const planCardCopy = document.querySelector("#plan-card-copy");
const chatList = document.querySelector("#chat-list");
const chatCount = document.querySelector("#chat-count");
const activeChatTitle = document.querySelector("#active-chat-title");
const chat = document.querySelector("#chat");
const form = document.querySelector("#question-form");
const question = document.querySelector("#question");
const statusEl = document.querySelector("#status");
const themeToggle = document.querySelector("#theme-toggle");
const themeColor = document.querySelector("#theme-color");
const sourcesEl = document.querySelector("#sources");
const sourceCount = document.querySelector("#source-count");
const chunkCount = document.querySelector("#chunk-count");
const libraryState = document.querySelector("#library-state");
const citationCount = document.querySelector("#citation-count");
const evidenceList = document.querySelector("#evidence-list");
const pdfInput = document.querySelector("#pdf-input");
const dbInput = document.querySelector("#db-input");

let currentUser = null;
let chats = [];
let activeChatId = null;
let selectedBillingInterval = "month";
let currentTheme = localStorage.getItem("rag-theme") || "dark";

function setStatus(text) {
  statusEl.textContent = text;
}

function escapeHtml(value = "") {
  return String(value).replace(/[&<>"']/g, (char) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#039;",
  }[char]));
}

function textDirection(value = "") {
  return /[\u0600-\u06ff]/.test(value) ? "rtl" : "ltr";
}

function applyTheme(theme) {
  currentTheme = theme === "light" ? "light" : "dark";
  document.documentElement.dataset.theme = currentTheme;
  localStorage.setItem("rag-theme", currentTheme);

  if (themeToggle) {
    const nextTheme = currentTheme === "light" ? "dark" : "light";
    themeToggle.textContent = nextTheme === "light" ? "Light" : "Dark";
    themeToggle.setAttribute("aria-label", `Switch to ${nextTheme} mode`);
  }
  if (themeColor) {
    themeColor.setAttribute("content", currentTheme === "light" ? "#f5f7fb" : "#10151d");
  }
}

function billingPriceFor(interval) {
  return interval === "year" ? 30 : 10;
}

function updateBillingPrice() {
  const price = billingPriceFor(selectedBillingInterval);
  billingPrice.innerHTML = `$${price} <span>/ ${selectedBillingInterval}</span>`;
  activatePremium.textContent = `Buy ${selectedBillingInterval === "year" ? "yearly" : "monthly"} premium`;
}

async function api(path, options = {}) {
  const response = await fetch(path, {
    credentials: "same-origin",
    headers: options.body instanceof FormData ? {} : { "Content-Type": "application/json" },
    ...options,
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const error = new Error(data.detail || "Request failed.");
    error.status = response.status;
    throw error;
  }
  return data;
}

function showAuth(message = "") {
  authScreen.classList.remove("hidden");
  appFrame.classList.add("hidden");
  authError.textContent = message;
}

function showApp() {
  authScreen.classList.add("hidden");
  appFrame.classList.remove("hidden");
}

function updateAccountUi() {
  if (!currentUser) return;
  const isPremium = currentUser.plan === "premium";
  accountLabel.textContent = currentUser.email;
  userLabel.textContent = currentUser.name;
  planLabel.textContent = isPremium ? "Premium" : "Free";
  planCardTitle.textContent = isPremium ? "Premium plan" : "Free plan";
  planCardCopy.textContent = isPremium
    ? `Unlimited chats and questions enabled${currentUser.premium_interval ? ` (${currentUser.premium_interval}ly)` : ""}.`
    : `${currentUser.questions_remaining} of 3 questions left. 3 chats included.`;
  upgradeButton.disabled = isPremium;
  upgradeButton.textContent = isPremium ? "Active" : "Upgrade";
}

function resetWorkspace() {
  activeChatId = null;
  activeChatTitle.textContent = "Create or select a chat";
  renderMessages([]);
  renderSources([]);
  renderEvidence([]);
}

function addMessage(role, text, citations = []) {
  const article = document.createElement("article");
  article.className = `message ${role}`;
  article.dir = textDirection(text);
  const initials = role === "user" ? "You" : "AI";
  const citationHtml = citations.length
    ? `<section class="answer-context" aria-label="Retrieved chunks for this answer">
        <div class="answer-context-header">
          <strong>Retrieved chunks</strong>
          <span>${citations.length}</span>
        </div>
        <div class="answer-chunks">
          ${citations.map((citation) => `
            <article class="citation">
              <strong dir="${textDirection(citation.source)}">${escapeHtml(citation.source)}</strong>
              <span>${escapeHtml(citation.locator)} | score ${citation.score}</span>
              <p dir="${textDirection(citation.snippet)}">${escapeHtml(citation.snippet)}</p>
            </article>
          `).join("")}
        </div>
      </section>`
    : "";

  article.innerHTML = `
    <div class="avatar">${initials}</div>
    <div class="bubble" dir="${textDirection(text)}">${escapeHtml(text)}${citationHtml}</div>
  `;
  chat.appendChild(article);
  chat.scrollTop = chat.scrollHeight;
  renderEvidence(citations);
}

function renderMessages(messages = []) {
  chat.innerHTML = "";
  if (!messages.length) {
    addMessage(
      "assistant",
      activeChatId
        ? "This chat has its own private knowledge base. Upload sources here before asking questions."
        : "Create a chat, upload PDFs or databases into that chat, then ask questions. Sources never mix across chats."
    );
    renderEvidence([]);
    return;
  }

  messages.forEach((message) => addMessage(message.role, message.content, message.citations || []));
}

function sourceKindLabel(kind) {
  return kind === "pdf" ? "PDF" : "DB";
}

function renderEvidence(citations = []) {
  citationCount.textContent = citations.length;
  if (!citations.length) {
    evidenceList.className = "evidence-list empty";
    evidenceList.textContent = "No citations for the current answer.";
    return;
  }

  evidenceList.className = "evidence-list";
  evidenceList.innerHTML = citations.map((citation) => `
    <article class="evidence-item">
      <header>
        <strong dir="${textDirection(citation.source)}">${escapeHtml(citation.source)}</strong>
        <span class="evidence-score">${citation.score}</span>
      </header>
      <span class="evidence-locator">${escapeHtml(citation.locator)}</span>
      <p dir="${textDirection(citation.snippet)}">${escapeHtml(citation.snippet)}</p>
    </article>
  `).join("");
}

function renderSources(sources = []) {
  const chunks = sources.reduce((total, source) => total + source.chunks, 0);
  sourceCount.textContent = sources.length;
  chunkCount.textContent = chunks;
  libraryState.textContent = sources.length ? "Indexed" : "Empty";

  if (!sources.length) {
    sourcesEl.className = "sources empty";
    sourcesEl.textContent = activeChatId ? "No sources in this chat." : "Select a chat first.";
    return;
  }

  sourcesEl.className = "sources";
  sourcesEl.innerHTML = sources.map((source) => `
    <div class="source-item">
      <strong dir="${textDirection(source.name)}">${escapeHtml(source.name)}</strong>
      <div class="source-meta">
        <span class="source-type">${sourceKindLabel(source.kind)}</span>
        <span>${source.chunks} chunks</span>
      </div>
    </div>
  `).join("");
}

function renderChats() {
  const limit = currentUser?.chat_limit;
  chatCount.textContent = limit ? `${chats.length}/${limit}` : `${chats.length}/unlimited`;

  if (!chats.length) {
    chatList.className = "chat-list empty";
    chatList.textContent = "No chats yet.";
    return;
  }

  chatList.className = "chat-list";
  chatList.innerHTML = chats.map((item) => `
    <button class="chat-item ${item.id === activeChatId ? "active" : ""}" type="button" data-chat-id="${item.id}">
      <strong>${escapeHtml(item.title)}</strong>
      <small>${item.message_count || 0} messages</small>
    </button>
  `).join("");
}

async function refreshChats(selectFirst = false) {
  const data = await api("/api/chats");
  chats = data.chats || [];
  renderChats();
  if (selectFirst && chats.length && !activeChatId) {
    await selectChat(chats[0].id);
  }
}

async function selectChat(chatId) {
  const data = await api(`/api/chats/${chatId}`);
  activeChatId = chatId;
  activeChatTitle.textContent = data.chat.title;
  renderChats();
  renderSources(data.sources || []);
  renderMessages(data.messages || []);
  setStatus("Ready");
}

async function createChat() {
  setStatus("Creating chat");
  const data = await api("/api/chats", {
    method: "POST",
    body: JSON.stringify({}),
  });
  await refreshChats();
  await selectChat(data.chat.id);
}

async function upload(file, endpoint) {
  if (!file) return;
  if (!activeChatId) {
    throw new Error("Create or select a chat before uploading sources.");
  }

  const body = new FormData();
  body.append("file", file);
  setStatus(`Indexing ${file.name}`);

  const data = await api(`/api/chats/${activeChatId}/sources/${endpoint}`, {
    method: "POST",
    body,
  });

  await selectChat(activeChatId);
  addMessage("assistant", `Indexed ${data.source.name} with ${data.source.chunks} chunks in this chat only.`);
  setStatus("Ready");
}

async function bootstrap() {
  try {
    const data = await api("/api/me");
    currentUser = data.user;
    updateAccountUi();
    showApp();
    await refreshChats(true);
    if (!chats.length) resetWorkspace();
  } catch (_error) {
    showAuth();
  }
}

showLogin.addEventListener("click", () => {
  showLogin.classList.add("active");
  showRegister.classList.remove("active");
  loginForm.classList.remove("hidden");
  registerForm.classList.add("hidden");
  authError.textContent = "";
});

showRegister.addEventListener("click", () => {
  showRegister.classList.add("active");
  showLogin.classList.remove("active");
  registerForm.classList.remove("hidden");
  loginForm.classList.add("hidden");
  authError.textContent = "";
});

loginForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    const data = await api("/api/auth/login", {
      method: "POST",
      body: JSON.stringify({
        email: document.querySelector("#login-email").value,
        password: document.querySelector("#login-password").value,
      }),
    });
    currentUser = data.user;
    updateAccountUi();
    showApp();
    await refreshChats(true);
    if (!chats.length) resetWorkspace();
  } catch (error) {
    authError.textContent = error.message;
  }
});

registerForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    const data = await api("/api/auth/register", {
      method: "POST",
      body: JSON.stringify({
        name: document.querySelector("#register-name").value,
        email: document.querySelector("#register-email").value,
        password: document.querySelector("#register-password").value,
      }),
    });
    currentUser = data.user;
    updateAccountUi();
    showApp();
    await refreshChats(true);
    if (!chats.length) await createChat();
  } catch (error) {
    authError.textContent = error.message;
  }
});

logoutButton.addEventListener("click", async () => {
  await api("/api/auth/logout", { method: "POST" }).catch(() => {});
  currentUser = null;
  chats = [];
  resetWorkspace();
  showAuth();
});

newChatButton.addEventListener("click", async () => {
  try {
    await createChat();
  } catch (error) {
    setStatus("Chat limit reached");
    billingModal.classList.remove("hidden");
  }
});

chatList.addEventListener("click", async (event) => {
  const button = event.target.closest("[data-chat-id]");
  if (!button) return;
  await selectChat(button.dataset.chatId);
});

upgradeButton.addEventListener("click", async () => {
  if (currentUser?.plan === "premium") return;
  await api("/api/billing/checkout", {
    method: "POST",
    body: JSON.stringify({ interval: selectedBillingInterval }),
  });
  billingModal.classList.remove("hidden");
});

closeBilling.addEventListener("click", () => billingModal.classList.add("hidden"));

themeToggle?.addEventListener("click", () => {
  applyTheme(currentTheme === "light" ? "dark" : "light");
});

document.querySelectorAll("input[name='billing-interval']").forEach((input) => {
  input.addEventListener("change", (event) => {
    selectedBillingInterval = event.target.value;
    updateBillingPrice();
  });
});

activatePremium.addEventListener("click", async () => {
  const data = await api("/api/billing/activate", {
    method: "POST",
    body: JSON.stringify({ interval: selectedBillingInterval }),
  });
  currentUser = data.user;
  updateAccountUi();
  billingModal.classList.add("hidden");
  await refreshChats();
  setStatus("Premium active");
});

pdfInput.addEventListener("change", async (event) => {
  try {
    await upload(event.target.files[0], "pdf");
  } catch (error) {
    setStatus("Upload failed");
    addMessage("assistant", error.message);
  } finally {
    pdfInput.value = "";
  }
});

dbInput.addEventListener("change", async (event) => {
  try {
    await upload(event.target.files[0], "sqlite");
  } catch (error) {
    setStatus("Upload failed");
    addMessage("assistant", error.message);
  } finally {
    dbInput.value = "";
  }
});

question.addEventListener("input", () => {
  question.style.height = "auto";
  question.style.height = `${question.scrollHeight}px`;
});

question.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey) {
    event.preventDefault();
    form.requestSubmit();
  }
});

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const text = question.value.trim();
  if (!text) return;
  if (!activeChatId) {
    addMessage("assistant", "Create or select a chat before asking a question.");
    return;
  }

  addMessage("user", text);
  question.value = "";
  question.style.height = "auto";
  setStatus("Retrieving");
  form.querySelector("button").disabled = true;

  try {
    const data = await api("/api/query", {
      method: "POST",
      body: JSON.stringify({ chat_id: activeChatId, question: text }),
    });
    if (data.user) {
      currentUser = data.user;
      updateAccountUi();
    }
    addMessage("assistant", data.answer, data.citations);
    await refreshChats();
    setStatus("Ready");
  } catch (error) {
    setStatus("Query failed");
    addMessage("assistant", error.message);
    if (error.status === 402) {
      billingModal.classList.remove("hidden");
    }
  } finally {
    form.querySelector("button").disabled = false;
  }
});

bootstrap();
updateBillingPrice();
applyTheme(currentTheme);

if ("serviceWorker" in navigator) {
  window.addEventListener("load", () => {
    navigator.serviceWorker.register("/static/service-worker.js").catch(() => {});
  });
}
