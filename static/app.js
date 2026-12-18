// Frontend for the PDF Tree QA app. Vanilla JS, no build step.
//
// Three-pane layout: PDF viewer (PDF.js) │ question tree (SVG) │ conversation + notes.
// All UI state lives in the single top-level `state` object below; the rest of the file
// is functions that read/mutate that object and render directly to the DOM.
//
// Navigation is hash-routed through three views: home (workspace cards) → workspace
// (PDF list) → reader (the three-pane view for one PDF). See parseRoute()/applyRoute().

const NODE_W = 238;
const NODE_H = 112;
const NODE_OVERFLOW = 18;
const X_GAP = 330;
const Y_GAP = 150;
const PALETTE = ["#287c74", "#b6542f", "#3a6ea5", "#6f7d51", "#9b4d68", "#7a6840", "#2f7d51", "#8c5b2e"];
const SIDE_WIDTH_KEY = "sidePanelWidth";
const DEFAULT_SIDE_WIDTH = 420;
const MIN_SIDE_WIDTH = 240;
const MAX_SIDE_WIDTH = 920;
const NOTES_WIDTH_KEY = "notesPanelWidth";
const DEFAULT_NOTES_WIDTH = 360;

const PANE_KEYS = ["pdf", "tree", "chat", "notes"];
function loadPaneState() {
  const out = { pdf: true, tree: true, chat: true, notes: true };
  try {
    const raw = JSON.parse(localStorage.getItem("paneOpen") || "{}");
    for (const key of PANE_KEYS) if (typeof raw[key] === "boolean") out[key] = raw[key];
  } catch {}
  return out;
}

const state = {
  allNodes: [],
  nodes: [],
  files: [],
  workDir: "",
  // ── Workspaces (a user project: a group of PDFs + shared files) ──
  view: "home", // "home" | "workspace" | "reader"
  workspaces: [],
  workspaceCategories: [], // home-dashboard sections
  currentWorkspaceId: localStorage.getItem("currentWorkspaceId") || null,
  wsDetail: { documents: [], categories: [], files: [] }, // workspace-detail page data
  allFiles: [], // all files from /api/tree (state.files is the subset for the current workspace)
  // ── PDF / documents ──
  documents: [],
  uploadedDocuments: [],
  uploadingToInbox: false,
  currentDocId: localStorage.getItem("currentDocId") || null,
  pdfDoc: null,
  pdfScale: Number(localStorage.getItem("pdfScale")) || 1.3,
  // Stable text-layer scale. Page shells resize and contents scale in place;
  // nearby canvases are rasterized separately at pdfScale.
  pdfRenderedScale: Number(localStorage.getItem("pdfScale")) || 1.3,
  pdfHorizontal: localStorage.getItem("pdfHorizontal") === "1",
  pdfMinimapOpen: localStorage.getItem("pdfMinimapOpen") === "1",
  pdfPanMode: false,   // true = hand tool active (toolbar button)
  pdfPanning: null,    // {startX, startY, scrollLeft, scrollTop} while a drag is in progress
  _spaceHeld: false,   // true while Space is held for temporary hand tool
  pdfChromeHidden: localStorage.getItem("pdfChromeHidden") === "1",
  topbarFolded: localStorage.getItem("topbarFolded") === "1",
  darkMode: localStorage.getItem("darkMode") === "1",
  pdfPageViewports: new Map(),
  highlights: [],
  pendingSelection: null, // {quote, page, rects, color}
  activeHighlightId: null,
  paneOpen: loadPaneState(),
  selectedId: null,
  parentId: null,
  // True when the user deliberately broke out to a fresh thread (root question).
  // Distinguishes an intentional empty selection from "nothing picked yet", so a
  // background poll won't snap the chat back to the root node. See fetchTree().
  newThread: false,
  fileIds: new Set(),
  workspaceRefs: [],
  selectedBackend: ["codex", "claude", "local"].includes(localStorage.getItem("askBackend"))
    ? localStorage.getItem("askBackend")
    : "claude",
  enableWebSearch: localStorage.getItem("askWebSearch") === "on",
  localModel: localStorage.getItem("localModel") || "",
  customModels: JSON.parse(localStorage.getItem("customModels") || "[]"),
  // Local Claude Code bridge: null = unknown/not yet checked, true/false = last health result.
  bridgeConnected: null,
  // True inside the native macOS app (set from /api/auth/status before setupApp runs).
  desktopMode: false,
  layout: new Map(),
  nodeById: new Map(),
  childrenByParent: new Map(),
  branchColors: new Map(),
  selectedPath: new Set(),
  transform: { x: 90, y: 72, k: 1 },
  search: "",
  treeDirection: localStorage.getItem("treeDirection") === "right" ? "right" : "down",
  dragging: false,
  dragStart: null,
  resizingSidePanel: false,
  sidePanelWidth: DEFAULT_SIDE_WIDTH,
  notesPanelWidth: DEFAULT_NOTES_WIDTH,
  sending: false,
  // The note panel targets either the selected node or, when set, a highlight. noteLoadedKey
  // is `${kind}:${id}` of whatever draft is currently loaded into noteDraft.
  noteHighlightId: null,
  noteLoadedKey: null,
  noteDraftNodeId: null,
  noteDraft: "",
  noteDirty: false,
  noteSaving: false,
  noteEditing: false,
  // "All notes" block in the Notes tab: every note on the current PDF, with the
  // highlight each one anchors to so a click can jump the viewer there.
  docNotes: [],
  docNotesDocId: null,
  docNotesLoading: false,
  docNotesOpen: localStorage.getItem("docNotesOpen") === "1",
  noteContextText: "",
  scrollConversationToLatest: false,
  scrollConversationToNode: null, // node id whose question bubble the conversation should jump to
  // Root node id whose subtree the "project notes" summary aggregates (null = none yet).
  selectedProjectId: null,
  // Files the AI touched under the workspace scratch dir, for the current node's side tab.
  workspaceFiles: [],
};

const els = {
  searchInput: document.getElementById("searchInput"),
  directionBtns: document.querySelectorAll("[data-direction]"),
  backendBtns: document.querySelectorAll("[data-backend]"),
  webSearchBtns: document.querySelectorAll("[data-web-search]"),
  focusBtn: document.getElementById("focusBtn"),
  refreshBtn: document.getElementById("refreshBtn"),
  zoomInBtn: document.getElementById("zoomInBtn"),
  zoomOutBtn: document.getElementById("zoomOutBtn"),
  canvasHost: document.getElementById("canvasHost"),
  treeSvg: document.getElementById("treeSvg"),
  viewport: document.getElementById("viewport"),
  edgeLayer: document.getElementById("edgeLayer"),
  nodeLayer: document.getElementById("nodeLayer"),
  miniMap: document.getElementById("miniMap"),
  emptyState: document.getElementById("emptyState"),
  sideResizeHandle: document.getElementById("sideResizeHandle"),
  notesResizeHandle: document.getElementById("notesResizeHandle"),
  sidePanel: document.getElementById("sidePanel"),
  notesPanel: document.getElementById("notesPanel"),
  composer: document.getElementById("composer"),
  promptInput: document.getElementById("promptInput"),
  sendBtn: document.getElementById("sendBtn"),
  selectedFiles: document.getElementById("selectedFiles"),
  threadTarget: document.getElementById("threadTarget"),
  detailTitle: document.getElementById("detailTitle"),
  detailMeta: document.getElementById("detailMeta"),
  conversationPane: document.getElementById("conversationPane"),
  conversationList: document.getElementById("conversationList"),
  notePane: document.getElementById("notePane"),
  noteStatus: document.getElementById("noteStatus"),
  noteEditBtn: document.getElementById("noteEditBtn"),
  noteSaveBtn: document.getElementById("noteSaveBtn"),
  docNotesHost: document.getElementById("docNotesHost"),
  noteBox: document.getElementById("noteBox"),
  noteEditor: document.getElementById("noteEditor"),
  noteRendered: document.getElementById("noteRendered"),
  noteContextMenu: document.getElementById("noteContextMenu"),
  noteContextAppendBtn: document.getElementById("noteContextAppendBtn"),
  nodeNotePreview: document.getElementById("nodeNotePreview"),
  nodePromptPreview: document.getElementById("nodePromptPreview"),
  renameBtn: document.getElementById("renameBtn"),
  deleteBtn: document.getElementById("deleteBtn"),
  exportBtn: document.getElementById("exportBtn"),
  eventsModal: document.getElementById("eventsModal"),
  eventsModalBody: document.getElementById("eventsModalBody"),
  eventsCopyBtn: document.getElementById("eventsCopyBtn"),
  eventsDownloadBtn: document.getElementById("eventsDownloadBtn"),
  eventsCloseBtn: document.getElementById("eventsCloseBtn"),
  answerModal: document.getElementById("answerModal"),
  answerModalBody: document.getElementById("answerModalBody"),
  answerCopyBtn: document.getElementById("answerCopyBtn"),
  answerDownloadBtn: document.getElementById("answerDownloadBtn"),
  answerCloseBtn: document.getElementById("answerCloseBtn"),
  bridgeStatusBtn: document.getElementById("bridgeStatusBtn"),
  localModelGroup: document.getElementById("localModelGroup"),
  localModelSelect: document.getElementById("localModelSelect"),
  localModelRemoveBtn: document.getElementById("localModelRemoveBtn"),
  localModelAddBtn: document.getElementById("localModelAddBtn"),
  localModelAddForm: document.getElementById("localModelAddForm"),
  localModelAddInput: document.getElementById("localModelAddInput"),
  localModelAddConfirm: document.getElementById("localModelAddConfirm"),
  localModelAddCancel: document.getElementById("localModelAddCancel"),
  bridgeModal: document.getElementById("bridgeModal"),
  bridgeRetryBtn: document.getElementById("bridgeRetryBtn"),
  bridgeCloseBtn: document.getElementById("bridgeCloseBtn"),
  // ── documents / PDF ──
  homeBtn: document.getElementById("homeBtn"),
  breadcrumb: document.getElementById("breadcrumb"),
  appContent: document.getElementById("appContent"),
  homeScreen: document.getElementById("homeScreen"),
  homeGrid: document.getElementById("homeGrid"),
  homeAddCategoryBtn: document.getElementById("homeAddCategoryBtn"),
  homeNewBtn: document.getElementById("homeNewBtn"),
  homeImportBtn: document.getElementById("homeImportBtn"),
  homeImportInput: document.getElementById("homeImportInput"),
  workspaceScreen: document.getElementById("workspaceScreen"),
  wsTitle: document.getElementById("wsTitle"),
  wsDesc: document.getElementById("wsDesc"),
  wsRenameBtn: document.getElementById("wsRenameBtn"),
  wsAddPdfBtn: document.getElementById("wsAddPdfBtn"),
  wsAddCategoryBtn: document.getElementById("wsAddCategoryBtn"),
  wsBoard: document.getElementById("wsBoard"),
  wsGantt: document.getElementById("wsGantt"),
  wsFilesLabel: document.getElementById("wsFilesLabel"),
  wsFileList: document.getElementById("wsFileList"),
  wsSettingsFold: document.getElementById("wsSettingsFold"),
  wsSettingsForm: document.getElementById("wsSettingsForm"),
  wsApiBaseUrl: document.getElementById("wsApiBaseUrl"),
  wsApiAuthType: document.getElementById("wsApiAuthType"),
  wsApiKey: document.getElementById("wsApiKey"),
  wsApiModel: document.getElementById("wsApiModel"),
  wsSettingsStatus: document.getElementById("wsSettingsStatus"),
  wsSettingsSave: document.getElementById("wsSettingsSave"),
  wsSettingsClearKey: document.getElementById("wsSettingsClearKey"),
  documentSelect: document.getElementById("documentSelect"),
  docUploadInput: document.getElementById("docUploadInput"),
  uploadedInbox: document.getElementById("uploadedInbox"),
  uploadedGrid: document.getElementById("uploadedGrid"),
  uploadedCount: document.getElementById("uploadedCount"),
  uploadedChooseBtn: document.getElementById("uploadedChooseBtn"),
  uploadedInput: document.getElementById("uploadedInput"),
  uploadedStatus: document.getElementById("uploadedStatus"),
  uploadedProgress: document.getElementById("uploadedProgress"),
  uploadedResults: document.getElementById("uploadedResults"),
  docDeleteBtn: document.getElementById("docDeleteBtn"),
  pdfPane: document.getElementById("pdfPane"),
  pdfResizeHandle: document.getElementById("pdfResizeHandle"),
  pdfViewport: document.getElementById("pdfViewport"),
  pdfPages: document.getElementById("pdfPages"),
  pdfEmpty: document.getElementById("pdfEmpty"),
  pdfEmptyUploadBtn: document.getElementById("pdfEmptyUploadBtn"),
  pdfPageInfo: document.getElementById("pdfPageInfo"),
  pdfZoomInBtn: document.getElementById("pdfZoomInBtn"),
  pdfZoomOutBtn: document.getElementById("pdfZoomOutBtn"),
  pdfLayoutBtn: document.getElementById("pdfLayoutBtn"),
  pdfHandToolBtn: document.getElementById("pdfHandToolBtn"),
  pdfMinimap: document.getElementById("pdfMinimap"),
  pdfMinimapBtn: document.getElementById("pdfMinimapBtn"),
  pdfTimerBtn: document.getElementById("pdfTimerBtn"),
  pdfChromeToggle: document.getElementById("pdfChromeToggle"),
  pdfChromeRestore: document.getElementById("pdfChromeRestore"),
  appShell: document.querySelector(".app-shell"),
  topbarFoldBtn: document.getElementById("topbarFoldBtn"),
  themeToggleBtn: document.getElementById("themeToggleBtn"),
  topbarRestore: document.getElementById("topbarRestore"),
  treePane: document.getElementById("treePane"),
  selectionToolbar: document.getElementById("selectionToolbar"),
  selHighlightBtn: document.getElementById("selHighlightBtn"),
  selAskBtn: document.getElementById("selAskBtn"),
  highlightMenu: document.getElementById("highlightMenu"),
  hlGotoNodeBtn: document.getElementById("hlGotoNodeBtn"),
  hlNoteBtn: document.getElementById("hlNoteBtn"),
  hlDeleteBtn: document.getElementById("hlDeleteBtn"),
  togglePdfBtn: document.getElementById("togglePdfBtn"),
  toggleTreeBtn: document.getElementById("toggleTreeBtn"),
  toggleChatBtn: document.getElementById("toggleChatBtn"),
  toggleNotesBtn: document.getElementById("toggleNotesBtn"),
};

function svgEl(name) {
  return document.createElementNS("http://www.w3.org/2000/svg", name);
}

function clamp(value, min, max) {
  return Math.max(min, Math.min(max, value));
}

function formatBytes(size) {
  if (!Number.isFinite(size)) return "-";
  if (size < 1024) return `${size} B`;
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`;
  return `${(size / (1024 * 1024)).toFixed(1)} MB`;
}

// Human-readable study time for card badges. Returns "" for 0 (caller hides the badge),
// "<1m" for a sub-minute total, "45m" under an hour, else "1h 20m" (minutes dropped when 0).
function formatDuration(seconds) {
  const s = Math.max(0, Math.floor(Number(seconds) || 0));
  if (s === 0) return "";
  if (s < 60) return "<1m";
  const mins = Math.floor(s / 60);
  if (mins < 60) return `${mins}m`;
  const h = Math.floor(mins / 60);
  const m = mins % 60;
  return m ? `${h}h ${m}m` : `${h}h`;
}

function formatTokens(value) {
  const n = Number(value || 0);
  if (n >= 1000000) return `${(n / 1000000).toFixed(1)}m`;
  if (n >= 1000) return `${(n / 1000).toFixed(1)}k`;
  return `${n}`;
}

// ── Inline prompt / confirm dialog ───────────────────────────────────────────
// Replaces window.prompt / window.confirm so browsers can't block them on HTTPS.
// showInputModal → Promise<string|null>  (null = cancelled)
// showConfirmModal → Promise<boolean>

let _dialogResolve = null;

function _openDialog({ title = "", body = "", inputValue = "", isConfirm = false, options = null } = {}) {
  const el = document.getElementById("appDialog");
  const titleEl = document.getElementById("appDialogTitle");
  const bodyEl = document.getElementById("appDialogBody");
  const inputEl = document.getElementById("appDialogInput");
  const selectEl = document.getElementById("appDialogSelect");
  if (!el) return Promise.resolve(isConfirm ? false : null);

  titleEl.textContent = title;
  bodyEl.textContent = body;
  bodyEl.hidden = !body;
  inputEl.hidden = isConfirm || options !== null;
  inputEl.value = inputValue;
  selectEl.hidden = options === null;
  selectEl.replaceChildren();
  if (options) {
    for (const { value, label } of options) {
      const option = document.createElement("option");
      option.value = value;
      option.textContent = label;
      selectEl.append(option);
    }
  }
  el.hidden = false;
  requestAnimationFrame(() => {
    if (options) selectEl.focus();
    else if (!isConfirm) { inputEl.focus(); inputEl.select(); }
    else document.getElementById("appDialogOk")?.focus();
  });
  return new Promise((resolve) => { _dialogResolve = resolve; });
}

function _closeDialog(result) {
  const el = document.getElementById("appDialog");
  if (el) el.hidden = true;
  if (_dialogResolve) { _dialogResolve(result); _dialogResolve = null; }
}

function showInputModal(title, defaultValue = "") {
  return _openDialog({ title, inputValue: defaultValue, isConfirm: false });
}

function showConfirmModal(message) {
  return _openDialog({ body: message, isConfirm: true });
}

function compact(text, limit = 140) {
  const normalized = String(text || "").replace(/\s+/g, " ").trim();
  if (normalized.length <= limit) return normalized;
  return `${normalized.slice(0, limit - 1)}…`;
}

function compactFileName(name, head = 10, tail = 12) {
  const value = String(name || "");
  if (value.length <= head + tail + 3) return value;
  return `${value.slice(0, head)}...${value.slice(-tail)}`;
}

function fileKindForName(name) {
  const lower = String(name || "").toLowerCase();
  if (lower.endsWith(".md") || lower.endsWith(".markdown") || lower.endsWith(".mdown")) return "markdown";
  if (lower.endsWith(".pdf")) return "pdf";
  if (/\.(txt|csv|json|jsonl|log|py|js|ts|css|html|xml|yaml|yml|toml|rst)$/i.test(lower)) return "text";
  return "file";
}

function workspaceFileUrl(fileOrPath, download = false) {
  const relPath = typeof fileOrPath === "string" ? fileOrPath : fileOrPath.path;
  const suffix = download ? "&download=1" : "";
  return `/api/workspace/file?path=${encodeURIComponent(relPath)}${suffix}`;
}

function workspaceContentUrl(fileOrPath) {
  const relPath = typeof fileOrPath === "string" ? fileOrPath : fileOrPath.path;
  return `/api/workspace/content?path=${encodeURIComponent(relPath)}`;
}

function workspaceRelPathFromHref(href) {
  const root = String(state.workDir || "").replace(/\/+$/, "");
  if (!root || !href) return "";
  const candidates = [];
  try {
    candidates.push(decodeURIComponent(String(href)));
  } catch {
    candidates.push(String(href));
  }
  try {
    const url = new URL(href, window.location.origin);
    candidates.push(decodeURIComponent(url.pathname));
  } catch {
    // Non-URL workspace paths are handled by the raw candidate.
  }
  for (const candidate of candidates) {
    const normalized = String(candidate || "").replace(/^file:\/+/, "/");
    if (normalized === root) return "";
    if (normalized.startsWith(`${root}/`)) return normalized.slice(root.length + 1);
  }
  return "";
}

function workspaceFileForPath(relPath) {
  const existing = state.workspaceFiles.find((file) => file.path === relPath);
  if (existing) return existing;
  const name = relPath.split("/").pop() || relPath;
  return {
    path: relPath,
    name,
    dir: relPath.includes("/") ? relPath.slice(0, relPath.lastIndexOf("/")) : "",
    size: 0,
    modified_at: "",
    mime: "",
    kind: fileKindForName(name),
  };
}

function workspaceRefFromFile(file) {
  return {
    path: file.path,
    absolute_path: file.absolute_path || (state.workDir ? `${state.workDir.replace(/\/+$/, "")}/${file.path}` : file.path),
    name: file.name,
    kind: file.kind || fileKindForName(file.name),
    mime: file.mime || "",
    size: Number(file.size || 0),
  };
}

function escapeHtml(value) {
  return String(value == null ? "" : value)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

// marked renders links as plain <a href>; rewire the ones that point at a workspace
// scratch file to open in-app, harden external links, and drop unsafe protocols.
function enhanceMarkdownLinks(root) {
  root.querySelectorAll("a[href]").forEach((link) => {
    const href = link.getAttribute("href") || "";
    const workspaceRelPath = workspaceRelPathFromHref(href);
    if (workspaceRelPath) {
      const file = workspaceFileForPath(workspaceRelPath);
      link.href = workspaceFileUrl(file);
      link.addEventListener("click", (event) => {
        event.preventDefault();
        openWorkspaceFile(file).catch((err) => window.alert(err.message));
      });
      return;
    }
    let safeUrl = null;
    try {
      const url = new URL(href, window.location.origin);
      if (["http:", "https:", "mailto:"].includes(url.protocol)) safeUrl = url.href;
    } catch {
      safeUrl = null;
    }
    if (!safeUrl) {
      link.replaceWith(document.createTextNode(link.textContent || ""));
      return;
    }
    link.href = safeUrl;
    if (!safeUrl.startsWith(window.location.origin)) {
      link.target = "_blank";
      link.rel = "noopener noreferrer";
    }
  });
}

// Private-use sentinels wrapping an index; marked and DOMPurify pass them through as
// plain text, so we can splice KaTeX (and restore code) back in after Markdown runs.
const MATH_OPEN = "";
const MATH_CLOSE = "";
const CODE_OPEN = "";
const CODE_CLOSE = "";

// Pull $$…$$ and $…$ out of the source BEFORE Markdown parses it, so emphasis/escape
// rules can't mangle `_` or `*` inside a formula. Code spans/fences are masked first so
// a literal `$` in code is never mistaken for math.
function protectMath(src, mathBlocks) {
  const codeBlocks = [];
  let masked = String(src || "").replace(/```[\s\S]*?```|`[^`\n]*`/g, (m) => {
    const i = codeBlocks.length;
    codeBlocks.push(m);
    return `${CODE_OPEN}${i}${CODE_CLOSE}`;
  });
  masked = masked.replace(/\$\$([\s\S]+?)\$\$/g, (_m, tex) => {
    const i = mathBlocks.length;
    mathBlocks.push({ tex: tex.trim(), display: true });
    return `${MATH_OPEN}${i}${MATH_CLOSE}`;
  });
  masked = masked.replace(/(?<![\\$])\$(?!\s)([^\n$]+?)(?<![\\\s])\$(?!\d)/g, (_m, tex) => {
    const i = mathBlocks.length;
    mathBlocks.push({ tex: tex.trim(), display: false });
    return `${MATH_OPEN}${i}${MATH_CLOSE}`;
  });
  // Put code spans back so marked renders them as <code>/<pre> normally.
  masked = masked.replace(new RegExp(`${CODE_OPEN}(\\d+)${CODE_CLOSE}`, "g"), (_m, i) => codeBlocks[Number(i)]);
  return masked;
}

// Walk the rendered tree and replace each math sentinel with KaTeX output.
function renderMathInto(root, mathBlocks) {
  if (!mathBlocks.length || !window.katex) return;
  const re = new RegExp(`${MATH_OPEN}(\\d+)${MATH_CLOSE}`);
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  const textNodes = [];
  while (walker.nextNode()) textNodes.push(walker.currentNode);
  for (const textNode of textNodes) {
    if (!textNode.nodeValue || textNode.nodeValue.indexOf(MATH_OPEN) === -1) continue;
    const frag = document.createDocumentFragment();
    let rest = textNode.nodeValue;
    let m;
    while ((m = re.exec(rest))) {
      if (m.index > 0) frag.appendChild(document.createTextNode(rest.slice(0, m.index)));
      const block = mathBlocks[Number(m[1])];
      const span = document.createElement("span");
      if (block) {
        try {
          span.innerHTML = window.katex.renderToString(block.tex, {
            displayMode: block.display,
            throwOnError: false,
          });
        } catch {
          span.textContent = block.display ? `$$${block.tex}$$` : `$${block.tex}$`;
        }
      }
      frag.appendChild(span);
      rest = rest.slice(m.index + m[0].length);
    }
    if (rest) frag.appendChild(document.createTextNode(rest));
    textNode.replaceWith(frag);
  }
}

// Markdown (+LaTeX) → sanitized DOM. Used for answers, node notes, and highlight notes.
function renderMarkdown(text) {
  const root = document.createElement("div");
  root.className = "markdown-body";
  const source = String(text == null ? "" : text);
  if (!source.trim()) return root;
  const mathBlocks = [];
  const prepared = protectMath(source, mathBlocks);
  let html;
  if (window.marked) {
    html = window.marked.parse(prepared, { gfm: true, breaks: false });
  } else {
    html = `<p>${escapeHtml(prepared).replace(/\n/g, "<br>")}</p>`;
  }
  if (window.DOMPurify) {
    html = window.DOMPurify.sanitize(html, { USE_PROFILES: { html: true } });
  }
  root.innerHTML = html;
  renderMathInto(root, mathBlocks);
  enhanceMarkdownLinks(root);
  return root;
}

function statusText(status) {
  return {
    queued: "Queued",
    running: "Running",
    done: "Done",
    failed: "Failed",
  }[status] || status || "-";
}

function isNodeActive(node) {
  return node && ["queued", "running"].includes(node.status);
}

function selectedNode() {
  return state.nodeById.get(state.selectedId) || null;
}

function currentWorkspace() {
  return state.workspaces.find((w) => w.id === state.currentWorkspaceId) || null;
}

async function fetchWorkspaces() {
  try {
    const res = await fetch("/api/workspaces");
    const data = await res.json();
    state.workspaces = data.workspaces || [];
    state.workspaceCategories = data.categories || [];
  } catch (err) {
    console.error(err);
    state.workspaces = [];
    state.workspaceCategories = [];
  }
  // Null is a valid workspace while reading an Uploaded PDF.
  if (state.currentWorkspaceId && !state.workspaces.some((w) => w.id === state.currentWorkspaceId)) {
    state.currentWorkspaceId = null;
  }
  if (state.currentWorkspaceId) localStorage.setItem("currentWorkspaceId", state.currentWorkspaceId);
  else localStorage.removeItem("currentWorkspaceId");
}

async function createWorkspace(title, { silent = false } = {}) {
  const name = String(title || "").trim();
  if (!name) return null;
  try {
    const res = await fetch("/api/workspaces", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title: name }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || data.error || "Create failed");
    // Refresh the local list so counts/order stay consistent.
    const list = await fetch("/api/workspaces").then((r) => r.json()).catch(() => ({}));
    state.workspaces = list.workspaces || state.workspaces;
    if (list.categories) state.workspaceCategories = list.categories;
    return data.workspace;
  } catch (err) {
    if (!silent) window.alert(err.message);
    return null;
  }
}

// ── Routing / views (home → workspace → reader) ─────────────────────────

function parseRoute() {
  const raw = (location.hash || "").replace(/^#/, "");
  const parts = raw.split("/").filter(Boolean); // ["w","<id>","d","<docId>"]
  if (parts[0] === "uploaded" && parts[1]) {
    return { view: "reader", wsId: null, docId: parts[1] };
  }
  if (parts[0] === "w" && parts[1]) {
    if (parts[2] === "d" && parts[3]) return { view: "reader", wsId: parts[1], docId: parts[3] };
    return { view: "workspace", wsId: parts[1] };
  }
  return { view: "home" };
}

function routeHash(view, { wsId, docId } = {}) {
  if (view === "workspace" && wsId) return `#/w/${wsId}`;
  if (view === "reader" && wsId && docId) return `#/w/${wsId}/d/${docId}`;
  if (view === "reader" && docId) return `#/uploaded/${docId}`;
  return "#/";
}

function navigate(view, opts = {}) {
  const hash = routeHash(view, opts);
  if (location.hash === hash || (!location.hash && hash === "#/")) {
    applyRoute().catch(console.error); // same hash → no hashchange event, apply manually
  } else {
    location.hash = hash;
  }
}

async function applyRoute() {
  const route = parseRoute();
  state.view = route.view;
  applyView();

  // Leaving the reader (to home or a workspace) closes any open study session. Switching
  // between documents inside the reader is handled by selectDocument → timeTrackStart.
  if (route.view !== "reader") {
    ttStop().catch(console.error);
    disposePdfViewer();
  }

  if (route.view === "home") {
    await Promise.all([fetchWorkspaces(), fetchUploadedDocuments()]);
    renderHome();
  } else if (route.view === "workspace") {
    await fetchWorkspaces();
    if (!state.workspaces.some((w) => w.id === route.wsId)) return navigate("home");
    setCurrentWorkspace(route.wsId);
    await fetchWorkspaceDetail(route.wsId);
    renderWorkspaceDetail();
  } else if (route.view === "reader") {
    await fetchWorkspaces();
    if (route.wsId && !state.workspaces.some((w) => w.id === route.wsId)) return navigate("home");
    setCurrentWorkspace(route.wsId);
    await fetchDocuments();
    if (!state.documents.some((d) => d.id === route.docId)) {
      return navigate(route.wsId ? "workspace" : "home", { wsId: route.wsId });
    }
    await selectDocument(route.docId, { keepNode: false });
    pomoSyncTracker(); // if a Pomodoro work phase is running, attribute time as pomodoro
  }
  renderBreadcrumb();
  try {
    localStorage.setItem("lastRoute", location.hash || "#/");
  } catch {}
}

function setCurrentWorkspace(wsId) {
  state.currentWorkspaceId = wsId;
  try {
    if (wsId) localStorage.setItem("currentWorkspaceId", wsId);
    else localStorage.removeItem("currentWorkspaceId");
  } catch {}
}

function applyView() {
  if (els.appContent) els.appContent.className = "app-content view-" + state.view;
  document.body.classList.toggle("hide-reader-controls", state.view !== "reader");
  renderPomodoro(); // the widget only shows in the reader
}

function refreshCurrentScreen() {
  renderBreadcrumb();
  if (state.view === "home") renderHome();
  else if (state.view === "workspace") renderWorkspaceDetail();
}

function renderBreadcrumb() {
  if (!els.breadcrumb) return;
  const crumbs = [];
  const add = (label, { onClick = null, current = false } = {}) => {
    if (crumbs.length) {
      const sep = document.createElement("span");
      sep.className = "crumb-sep";
      sep.textContent = "▸";
      crumbs.push(sep);
    }
    const el = document.createElement(onClick ? "button" : "span");
    el.className = "crumb" + (current ? " current" : "");
    el.textContent = label;
    if (onClick) {
      el.type = "button";
      el.addEventListener("click", onClick);
    }
    crumbs.push(el);
  };

  if (state.view === "home") {
    add("Workspaces", { current: true });
  } else if (state.view === "workspace") {
    const ws = currentWorkspace() || state.wsDetail.workspace;
    add("Workspaces", { onClick: () => navigate("home") });
    add(ws ? ws.title || "Untitled" : "…", { current: true });
  } else if (state.view === "reader") {
    const ws = currentWorkspace();
    const doc = currentDocument();
    add("Workspaces", { onClick: () => navigate("home") });
    add(ws ? ws.title || "Untitled" : "Uploaded", {
      onClick: () => navigate(ws ? "workspace" : "home", { wsId: state.currentWorkspaceId }),
    });
    add(doc ? compact(doc.title || doc.original_name || "Untitled", 42) : "…", { current: true });
    if (doc) add("Move to...", { onClick: () => chooseDocumentWorkspace(doc).catch(showDocumentError) });
  }
  els.breadcrumb.replaceChildren(...crumbs);
}

// ── Home: wall of workspace cards ────────────────────────────────────────

// Build one workspace card (draggable). Reused for every home section.
function buildWorkspaceCard(ws) {
  const card = document.createElement("div");
  // Tint the card by its most urgent unstudied paper (urgent_deadline from the API).
  card.className = "ws-card u-" + urgencyLevelFromDate(ws.urgent_deadline, false);
  card.draggable = true;
  card.dataset.wsId = ws.id;
  card.addEventListener("dragover", (e) => {
    if (!state.dragDocId) return;
    e.preventDefault();
    e.stopPropagation();
    e.dataTransfer.dropEffect = "move";
    card.classList.add("document-drop-target");
  });
  card.addEventListener("dragleave", (e) => {
    if (!card.contains(e.relatedTarget)) card.classList.remove("document-drop-target");
  });
  card.addEventListener("drop", (e) => {
    if (!state.dragDocId) return;
    e.preventDefault();
    e.stopPropagation();
    const docId = state.dragDocId;
    state.dragDocId = null;
    card.classList.remove("document-drop-target");
    transferDocument(docId, ws.id).catch(showDocumentError);
  });

  card.addEventListener("dragstart", (e) => {
    state.dragWsId = ws.id;
    card.classList.add("dragging");
    if (e.dataTransfer) {
      e.dataTransfer.effectAllowed = "move";
      try {
        e.dataTransfer.setData("text/plain", ws.id);
      } catch (_) {}
    }
  });
  card.addEventListener("dragend", () => {
    state.dragWsId = null;
    card.classList.remove("dragging");
    clearHomeDropMarkers();
  });

  const body = document.createElement("button");
  body.type = "button";
  body.className = "ws-card-body";
  body.addEventListener("click", () => navigate("workspace", { wsId: ws.id }));

  const title = document.createElement("div");
  title.className = "ws-card-title";
  title.textContent = ws.title || "Untitled";
  const meta = document.createElement("div");
  meta.className = "ws-card-meta";
  const when = (ws.last_opened_at || "").slice(0, 10);
  const studied = formatDuration(ws.seconds_total);
  meta.textContent =
    `${ws.document_count || 0} PDF` +
    (studied ? `  ·  ⏱ ${studied}` : "") +
    (when ? `  ·  ${when}` : "");
  body.append(title, meta);

  // Urgency chip: the soonest unstudied deadline across the workspace's papers.
  const dueLabel = deadlineLabel(ws.urgent_deadline, false);
  if (dueLabel) {
    const due = document.createElement("div");
    due.className = "ws-card-due u-" + urgencyLevelFromDate(ws.urgent_deadline, false);
    due.textContent = dueLabel;
    body.append(due);
  }

  // Per-document-category paper-count breakdown (e.g. "Machine Learning 3 · Finance 2").
  const counts = Array.isArray(ws.category_counts) ? ws.category_counts : [];
  if (counts.length) {
    const cats = document.createElement("div");
    cats.className = "ws-card-cats";
    counts.forEach((c) => {
      const chip = document.createElement("span");
      chip.className = "ws-card-cat";
      const name = document.createElement("span");
      name.className = "ws-card-cat-name";
      name.textContent = c.title;
      const n = document.createElement("span");
      n.className = "ws-card-cat-n";
      n.textContent = String(c.count);
      chip.append(name, n);
      cats.append(chip);
    });
    body.append(cats);
  }

  if (ws.description) {
    const desc = document.createElement("div");
    desc.className = "ws-card-desc";
    desc.textContent = ws.description;
    body.append(desc);
  }

  const actions = document.createElement("div");
  actions.className = "ws-card-actions";
  const renameBtn = document.createElement("button");
  renameBtn.type = "button";
  renameBtn.className = "ws-btn";
  renameBtn.textContent = "Rename";
  renameBtn.addEventListener("click", (e) => {
    e.stopPropagation();
    renameWorkspace(ws).catch(console.error);
  });
  const exportBtn = document.createElement("button");
  exportBtn.type = "button";
  exportBtn.className = "ws-btn";
  exportBtn.textContent = "Export";
  exportBtn.title = "Download this workspace as a portable .zip";
  exportBtn.addEventListener("click", (e) => {
    e.stopPropagation();
    window.location.href = `/api/workspaces/${ws.id}/export`;
  });
  const delBtn = document.createElement("button");
  delBtn.type = "button";
  delBtn.className = "ws-btn danger";
  delBtn.textContent = "Delete";
  delBtn.addEventListener("click", (e) => {
    e.stopPropagation();
    removeWorkspace(ws).catch(console.error);
  });
  actions.append(renameBtn, exportBtn, delBtn);

  card.append(body, actions);
  return card;
}

function clearHomeDropMarkers() {
  if (!els.homeGrid) return;
  els.homeGrid
    .querySelectorAll(".home-section.drag-over")
    .forEach((el) => el.classList.remove("drag-over"));
}

const WS_UNCATEGORIZED = "__ws_uncat__"; // sentinel section id for workspaces with no category

function renderHome() {
  if (!els.homeGrid) return;
  renderUploaded();
  if (!state.workspaces.length) {
    const empty = document.createElement("div");
    empty.className = "screen-empty";
    empty.textContent = "No workspaces yet. Create one to organize your uploaded PDFs.";
    els.homeGrid.replaceChildren(empty);
    return;
  }

  const cats = (state.workspaceCategories || [])
    .slice()
    .sort((a, b) => (a.position || 0) - (b.position || 0));

  // Group workspaces by category id (null → Uncategorized sentinel).
  const byCat = new Map();
  byCat.set(WS_UNCATEGORIZED, []);
  cats.forEach((c) => byCat.set(c.id, []));
  state.workspaces.forEach((ws) => {
    const key = ws.category_id && byCat.has(ws.category_id) ? ws.category_id : WS_UNCATEGORIZED;
    byCat.get(key).push(ws);
  });

  const sections = [];
  cats.forEach((c) => sections.push(buildHomeSection(c.id, c.title, byCat.get(c.id) || [], c)));
  // Uncategorized section is always present and sits last.
  sections.push(
    buildHomeSection(WS_UNCATEGORIZED, "Uncategorized", byCat.get(WS_UNCATEGORIZED) || [], null)
  );

  els.homeGrid.replaceChildren(...sections);
}

async function fetchUploadedDocuments() {
  const res = await fetch("/api/documents?unassigned=true");
  const data = await res.json();
  if (!res.ok) throw new Error(data.detail || "Could not load Uploaded PDFs");
  state.uploadedDocuments = data.documents;
}

// Native macOS app: the shell imports PDFs itself (File ▸ Open PDF…, Dock drops) into the same
// Uploaded inbox, then calls this so the page shows them without a reload.
window.readpaperAfterNativeUpload = async () => {
  await fetchUploadedDocuments();
  renderUploaded();
};

function renderUploaded() {
  els.uploadedCount.textContent = String(state.uploadedDocuments.length);
  els.uploadedGrid.replaceChildren(...state.uploadedDocuments.map(buildDocCard));
  if (!state.uploadedDocuments.length) {
    const empty = document.createElement("div");
    empty.className = "screen-empty";
    empty.textContent = "No unassigned PDFs. Drop PDFs here or choose files to upload.";
    els.uploadedGrid.append(empty);
  }
}

function showDocumentError(err) {
  console.error(err);
  window.alert(err.message);
}

async function transferDocument(docId, workspaceId) {
  const res = await fetch(`/api/documents/${docId}/move`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ workspace_id: workspaceId }),
  });
  const data = await res.json();
  if (!res.ok) throw new Error(data.detail || "Could not move PDF");
  if (state.view === "reader" && state.currentDocId === docId) {
    navigate("reader", { wsId: data.document.workspace_id, docId });
  } else {
    await applyRoute();
  }
}

async function chooseDocumentWorkspace(doc) {
  await fetchWorkspaces();
  const options = state.workspaces
    .filter((ws) => ws.id !== doc.workspace_id)
    .map((ws) => ({ value: ws.id, label: ws.title }));
  if (doc.workspace_id) options.unshift({ value: "", label: "Uploaded (no workspace)" });
  if (!options.length) {
    window.alert("Create a workspace on the dashboard before moving this PDF.");
    return;
  }
  const destination = await _openDialog({
    title: "Move PDF",
    body: doc.title || doc.original_name,
    options,
  });
  if (typeof destination !== "string") return;
  await transferDocument(doc.id, destination || null);
}

async function uploadToInbox(fileList) {
  if (state.uploadingToInbox) {
    window.alert("An upload is already in progress. Please wait before adding more files.");
    return;
  }
  const files = Array.from(fileList);
  if (!files.length) return;
  state.uploadingToInbox = true;
  els.uploadedChooseBtn.disabled = true;
  els.uploadedInbox.setAttribute("aria-busy", "true");
  els.uploadedResults.replaceChildren();
  try {
    for (const [index, file] of files.entries()) {
      const result = document.createElement("li");
      els.uploadedResults.append(result);
      els.uploadedStatus.textContent = `Uploading ${index + 1}/${files.length}: ${file.name}`;
      els.uploadedProgress.value = 0;
      els.uploadedProgress.hidden = false;
      try {
        if (!/\.pdf$/i.test(file.name)) throw new Error("Only PDF files can be uploaded");
        const form = new FormData();
        form.append("files", file);
        const data = await new Promise((resolve, reject) => {
          const xhr = new XMLHttpRequest();
          xhr.open("POST", "/api/batch-upload");
          xhr.responseType = "json";
          xhr.upload.onprogress = (e) => {
            if (e.lengthComputable) els.uploadedProgress.value = (e.loaded / e.total) * 100;
          };
          xhr.onload = () => {
            if (xhr.status < 200 || xhr.status >= 300) {
              reject(new Error(xhr.response?.detail || `Upload failed (HTTP ${xhr.status})`));
            } else if (!Array.isArray(xhr.response?.results)) {
              reject(new Error("Invalid upload response"));
            } else {
              resolve(xhr.response);
            }
          };
          xhr.onerror = () => reject(new Error("Upload failed: network error"));
          xhr.onabort = () => reject(new Error("Upload cancelled"));
          xhr.send(form);
        });
        const uploaded = data.results[0];
        if (!uploaded || uploaded.status === "failed") {
          throw new Error(uploaded?.error || "No upload result received");
        }
        result.textContent = `${file.name}: ${uploaded.status === "already_exists" ? "already in Uploaded" : "uploaded"}`;
      } catch (err) {
        console.error(err);
        result.className = "upload-error";
        result.textContent = `${file.name}: ${err.message}`;
      }
    }
    await fetchUploadedDocuments();
    renderUploaded();
    els.uploadedStatus.textContent = "Uploads finished. See per-file results below.";
  } catch (err) {
    console.error(err);
    els.uploadedStatus.textContent = `Could not refresh Uploaded: ${err.message}`;
  } finally {
    state.uploadingToInbox = false;
    els.uploadedChooseBtn.disabled = false;
    els.uploadedProgress.hidden = true;
    els.uploadedInbox.removeAttribute("aria-busy");
  }
}

function buildHomeSection(sectionId, title, workspaces, category) {
  const section = document.createElement("div");
  section.className = "home-section";
  section.dataset.sectionId = sectionId;

  const head = document.createElement("div");
  head.className = "home-section-head";
  const label = document.createElement("div");
  label.className = "home-section-title";
  label.textContent = title;
  if (category) {
    label.title = "Double-click to rename";
    label.classList.add("renamable");
    label.addEventListener("dblclick", () => renameWorkspaceCategory(category).catch(console.error));
  }
  const count = document.createElement("span");
  count.className = "home-section-count";
  count.textContent = String(workspaces.length);
  head.append(label, count);

  if (category) {
    const actions = document.createElement("div");
    actions.className = "home-section-actions";
    const rename = document.createElement("button");
    rename.type = "button";
    rename.className = "ws-col-btn";
    rename.title = "Rename category";
    rename.textContent = "✎";
    rename.addEventListener("click", (e) => {
      e.stopPropagation();
      renameWorkspaceCategory(category).catch(console.error);
    });
    const del = document.createElement("button");
    del.type = "button";
    del.className = "ws-col-btn danger";
    del.title = "Delete category";
    del.textContent = "⌫";
    del.addEventListener("click", (e) => {
      e.stopPropagation();
      deleteWorkspaceCategory(category).catch(console.error);
    });
    actions.append(rename, del);
    head.append(actions);
  }

  const grid = document.createElement("div");
  grid.className = "home-grid";
  if (workspaces.length) {
    workspaces.forEach((ws) => grid.append(buildWorkspaceCard(ws)));
  } else {
    const empty = document.createElement("div");
    empty.className = "ws-col-empty";
    empty.textContent = "Drop workspaces here";
    grid.append(empty);
  }

  // Drop target: the whole section.
  section.addEventListener("dragover", (e) => {
    if (!state.dragWsId) return;
    e.preventDefault();
    if (e.dataTransfer) e.dataTransfer.dropEffect = "move";
    section.classList.add("drag-over");
  });
  section.addEventListener("dragleave", (e) => {
    if (!section.contains(e.relatedTarget)) section.classList.remove("drag-over");
  });
  section.addEventListener("drop", (e) => {
    e.preventDefault();
    section.classList.remove("drag-over");
    const wsId = state.dragWsId;
    state.dragWsId = null;
    if (!wsId) return;
    const newCategoryId = sectionId === WS_UNCATEGORIZED ? null : sectionId;
    const position = computeHomeDropPosition(grid, wsId, e.clientX, e.clientY);
    moveWorkspace(wsId, newCategoryId, position).catch(console.error);
  });

  section.append(head, grid);
  return section;
}

// Position for a dropped workspace card within a (wrapping) grid: pick the insertion point
// as the first sibling whose center is below-or-right of the cursor.
function computeHomeDropPosition(grid, draggedId, clientX, clientY) {
  const cards = Array.from(grid.querySelectorAll(".ws-card")).filter(
    (el) => el.dataset.wsId !== draggedId
  );
  const siblings = cards
    .map((el) => state.workspaces.find((w) => w.id === el.dataset.wsId))
    .filter(Boolean);

  let index = siblings.length;
  for (let i = 0; i < cards.length; i += 1) {
    const rect = cards[i].getBoundingClientRect();
    const below = clientY < rect.top + rect.height / 2;
    const rightOfRow =
      clientY < rect.bottom && clientY >= rect.top && clientX < rect.left + rect.width / 2;
    if (below || rightOfRow) {
      index = i;
      break;
    }
  }

  const posOf = (w) => (typeof w.position === "number" ? w.position : 0);
  if (!siblings.length) return 1;
  if (index <= 0) return posOf(siblings[0]) - 1;
  if (index >= siblings.length) return posOf(siblings[siblings.length - 1]) + 1;
  return (posOf(siblings[index - 1]) + posOf(siblings[index])) / 2;
}

async function moveWorkspace(wsId, categoryId, position) {
  const ws = state.workspaces.find((w) => w.id === wsId);
  if (!ws) return;
  const prev = { category_id: ws.category_id, position: ws.position };
  ws.category_id = categoryId;
  ws.position = position;
  state.workspaces.sort((a, b) => (a.position || 0) - (b.position || 0));
  renderHome();
  try {
    const res = await fetch(`/api/workspaces/${wsId}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ category_id: categoryId, position }),
    });
    if (!res.ok) throw new Error("Move failed");
    const data = await res.json();
    if (data.workspace) Object.assign(ws, data.workspace);
  } catch (err) {
    console.error(err);
    ws.category_id = prev.category_id;
    ws.position = prev.position;
    await refreshHome();
  }
}

async function createWorkspaceCategory() {
  const title = (await showInputModal("New category name") || "").trim();
  if (!title) return;
  try {
    const res = await fetch("/api/workspace-categories", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title }),
    });
    if (!res.ok) throw new Error("Create failed");
    await refreshHome();
  } catch (err) {
    console.error(err);
  }
}

async function renameWorkspaceCategory(cat) {
  const title = (await showInputModal("Rename category", cat.title || "") || "").trim();
  if (!title || title === cat.title) return;
  try {
    const res = await fetch(`/api/workspace-categories/${cat.id}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title }),
    });
    if (!res.ok) throw new Error("Rename failed");
    await refreshHome();
  } catch (err) {
    console.error(err);
  }
}

async function deleteWorkspaceCategory(cat) {
  if (!await showConfirmModal(`Delete category “${cat.title}”? Its workspaces move to Uncategorized.`))
    return;
  try {
    const res = await fetch(`/api/workspace-categories/${cat.id}`, { method: "DELETE" });
    if (!res.ok) throw new Error("Delete failed");
    await refreshHome();
  } catch (err) {
    console.error(err);
  }
}

async function refreshHome() {
  await fetchWorkspaces();
  renderHome();
}

// ── Workspace detail: PDF list + shared file drawer ──────────────────────

async function fetchWorkspaceDetail(wsId) {
  try {
    const res = await fetch(`/api/workspaces/${wsId}`);
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || data.error || "Load failed");
    state.wsDetail = {
      workspace: data.workspace || null,
      documents: data.documents || [],
      categories: data.categories || [],
      files: data.files || [],
    };
  } catch (err) {
    console.error(err);
    state.wsDetail = { workspace: null, documents: [], categories: [], files: [] };
  }
}

function renderWorkspaceDetail() {
  const ws = currentWorkspace() || state.wsDetail.workspace;
  if (els.wsTitle) els.wsTitle.textContent = ws ? ws.title || "Untitled" : "";
  if (els.wsDesc) {
    els.wsDesc.textContent = ws && ws.description ? ws.description : "";
    els.wsDesc.hidden = !(ws && ws.description);
  }

  renderWsView();

  if (els.wsFileList) {
    // Exclude the PDF files that back papers — those already have download + size
    // on their cards and the timeline. Only genuine non-paper files remain here.
    const paperFileIds = new Set(
      (state.wsDetail.documents || []).map((d) => d.file_id).filter(Boolean)
    );
    const files = (state.wsDetail.files || []).filter((f) => !paperFileIds.has(f.id));
    // Hide the whole block (heading included) when there's nothing non-paper to show.
    const hide = files.length === 0;
    if (els.wsFilesLabel) els.wsFilesLabel.hidden = hide;
    els.wsFileList.hidden = hide;
    if (!hide) {
      const rows = files.map((f) => {
        const row = document.createElement("a");
        row.className = "ws-file-row";
        row.href = `/api/files/${f.id}/download`;
        const name = document.createElement("span");
        name.className = "ws-file-name";
        name.textContent = f.original_name;
        const sub = document.createElement("span");
        sub.className = "ws-file-sub";
        sub.textContent = formatBytes(f.size);
        row.append(name, sub);
        return row;
      });
      els.wsFileList.replaceChildren(...rows);
    }
  }

  renderWorkspaceSettings(ws);
}

// Render both workspace views: the Kanban board and, directly beneath it, the
// Gantt timeline of paper deadlines.
function renderWsView() {
  renderBoard();
  renderGantt();
}

// Gantt-style timeline: one bar per scheduled paper, spanning its add-date →
// deadline, colored by the same urgency ramp as the cards, with a "today" line.
function renderGantt() {
  if (!els.wsGantt) return;
  const docs = state.wsDetail.documents || [];
  const parseTime = (s) => {
    const t = s ? Date.parse(s) : NaN;
    return Number.isFinite(t) ? t : null;
  };
  const scheduled = docs
    .filter((d) => d.deadline)
    .map((d) => {
      const end = parseTime(d.deadline);
      let start = parseTime(d.created_at);
      if (start === null || start > end) start = end - 7 * DAY_MS; // fallback span
      return { doc: d, start, end };
    })
    .filter((r) => r.end !== null)
    .sort((a, b) => a.end - b.end);
  const unscheduled = docs.filter((d) => !d.deadline);

  els.wsGantt.replaceChildren();

  if (!scheduled.length) {
    const empty = document.createElement("div");
    empty.className = "screen-empty";
    empty.textContent = "No papers have a deadline yet. Set one on a card to see the timeline.";
    els.wsGantt.append(empty);
  } else {
    const now = Date.now();
    let lo = Math.min(now, ...scheduled.map((r) => r.start));
    let hi = Math.max(now, ...scheduled.map((r) => r.end));
    if (hi === lo) hi = lo + DAY_MS;
    const pad = (hi - lo) * 0.04;
    lo -= pad;
    hi += pad;
    const frac = (t) => Math.max(0, Math.min(1, (t - lo) / (hi - lo)));
    const pct = (t) => (frac(t) * 100).toFixed(2) + "%";

    const chart = document.createElement("div");
    chart.className = "gantt";

    // Axis: evenly spaced date ticks across the track.
    const axis = document.createElement("div");
    axis.className = "gantt-axis";
    const spacer = document.createElement("div");
    spacer.className = "gantt-label";
    const axisTrack = document.createElement("div");
    axisTrack.className = "gantt-track gantt-axis-track";
    const TICKS = 6;
    for (let i = 0; i <= TICKS; i++) {
      const t = lo + ((hi - lo) * i) / TICKS;
      const tick = document.createElement("span");
      tick.className = "gantt-tick";
      tick.style.left = ((i / TICKS) * 100).toFixed(2) + "%";
      const dt = new Date(t);
      tick.textContent = `${dt.getMonth() + 1}/${dt.getDate()}`;
      axisTrack.append(tick);
    }
    // Trailing spacers so the axis track width matches the rows (which reserve
    // room for the per-row size + download), keeping the "today" line aligned.
    const metaSpacer = document.createElement("span");
    metaSpacer.className = "gantt-meta";
    const dlSpacer = document.createElement("span");
    dlSpacer.className = "gantt-dl gantt-dl-spacer";
    axis.append(spacer, axisTrack, metaSpacer, dlSpacer);
    chart.append(axis);

    scheduled.forEach((r) => {
      const row = document.createElement("div");
      row.className = "gantt-row";

      const label = document.createElement("button");
      label.type = "button";
      label.className = "gantt-label";
      label.textContent = r.doc.title || r.doc.original_name || "Untitled";
      label.title = label.textContent;
      label.addEventListener("click", () =>
        navigate("reader", { wsId: state.currentWorkspaceId, docId: r.doc.id })
      );

      const track = document.createElement("div");
      track.className = "gantt-track";

      const today = document.createElement("div");
      today.className = "gantt-today";
      today.style.left = pct(now);
      track.append(today);

      const bar = document.createElement("button");
      bar.type = "button";
      bar.className = "gantt-bar u-" + urgencyLevel(r.doc, now);
      bar.style.left = pct(r.start);
      bar.style.width =
        Math.max(0, frac(r.end) - frac(r.start)) * 100 + "%";
      const lbl = deadlineLabel(r.doc.deadline, r.doc.studied, now);
      bar.title = `${label.textContent}${lbl ? " — " + lbl : ""}`;
      bar.addEventListener("click", () =>
        navigate("reader", { wsId: state.currentWorkspaceId, docId: r.doc.id })
      );
      track.append(bar);

      const meta = document.createElement("span");
      meta.className = "gantt-meta";
      meta.textContent = r.doc.size ? formatBytes(r.doc.size) : "";

      const download = document.createElement("a");
      download.className = "gantt-dl";
      download.title = "Download PDF";
      download.textContent = "⬇";
      download.href = `/api/documents/${r.doc.id}/file`;
      download.setAttribute("download", r.doc.original_name || r.doc.title || "paper.pdf");

      row.append(label, track, meta, download);
      chart.append(row);
    });

    els.wsGantt.append(chart);
  }

  if (unscheduled.length) {
    const foot = document.createElement("div");
    foot.className = "gantt-unscheduled";
    const head = document.createElement("div");
    head.className = "gantt-unscheduled-head";
    head.textContent = `No deadline (${unscheduled.length})`;
    foot.append(head);
    unscheduled.forEach((d) => {
      const chip = document.createElement("button");
      chip.type = "button";
      chip.className = "gantt-unscheduled-chip";
      chip.textContent = d.title || d.original_name || "Untitled";
      chip.addEventListener("click", () =>
        navigate("reader", { wsId: state.currentWorkspaceId, docId: d.id })
      );
      foot.append(chip);
    });
    els.wsGantt.append(foot);
  }
}

// ── Study-deadline urgency ────────────────────────────────────────────────
// Single source of truth for the deadline color ramp, reused by the PDF card,
// the Gantt timeline, and the home workspace-card tint. Thresholds are in days
// remaining; tweak freely. A studied paper is always green; a paper with no
// deadline gets no tint ("none").
const URGENCY = { urgent: 1, soon: 3, approaching: 7, calm: 14 };
const DAY_MS = 24 * 60 * 60 * 1000;

// Whole days from `now` until the end of the deadline day (local time). A deadline
// of today → 0, tomorrow → 1, yesterday → -1.
function daysUntil(deadlineStr, now = Date.now()) {
  if (!deadlineStr) return null;
  const parts = String(deadlineStr).slice(0, 10).split("-").map(Number);
  if (parts.length !== 3 || parts.some((n) => !Number.isFinite(n))) return null;
  const end = new Date(parts[0], parts[1] - 1, parts[2]).getTime() + DAY_MS; // end of that day
  return Math.floor((end - now) / DAY_MS);
}

function urgencyLevelFromDate(deadlineStr, studied, now = Date.now()) {
  if (studied) return "studied";
  const d = daysUntil(deadlineStr, now);
  if (d === null) return "none";
  if (d < 0) return "overdue";
  if (d <= URGENCY.urgent) return "urgent";
  if (d <= URGENCY.soon) return "soon";
  if (d <= URGENCY.approaching) return "approaching";
  if (d <= URGENCY.calm) return "calm";
  return "none";
}

function urgencyLevel(doc, now = Date.now()) {
  return urgencyLevelFromDate(doc && doc.deadline, doc && doc.studied, now);
}

// Short human label for a deadline, e.g. "studied", "overdue 2d", "due today",
// "due in 5d". Returns "" when there's nothing to show.
function deadlineLabel(deadlineStr, studied, now = Date.now()) {
  if (studied) return "studied";
  const d = daysUntil(deadlineStr, now);
  if (d === null) return "";
  if (d < 0) return `overdue ${-d}d`;
  if (d === 0) return "due today";
  if (d === 1) return "due tomorrow";
  return `due in ${d}d`;
}

// ── Kanban board: categories as columns, PDF cards draggable between them ──

const UNCATEGORIZED = "__uncat__"; // sentinel column id for documents with no category

// Build one PDF card (draggable). Reused for every column.
function buildDocCard(doc) {
  const card = document.createElement("div");
  card.className = "doc-card u-" + urgencyLevel(doc);
  card.draggable = true;
  card.dataset.docId = doc.id;

  card.addEventListener("dragstart", (e) => {
    state.dragDocId = doc.id;
    card.classList.add("dragging");
    if (e.dataTransfer) {
      e.dataTransfer.effectAllowed = "move";
      try {
        e.dataTransfer.setData("text/plain", doc.id);
      } catch (_) {}
    }
  });
  card.addEventListener("dragend", () => {
    state.dragDocId = null;
    card.classList.remove("dragging");
    clearDropMarkers();
    document.querySelectorAll(".document-drop-target").forEach((el) =>
      el.classList.remove("document-drop-target")
    );
  });

  const body = document.createElement("button");
  body.type = "button";
  body.className = "doc-card-body";
  body.addEventListener("click", () =>
    navigate("reader", { wsId: doc.workspace_id, docId: doc.id })
  );

  const t = document.createElement("div");
  t.className = "doc-card-title";
  t.textContent = doc.title || doc.original_name || "Untitled";
  const m = document.createElement("div");
  m.className = "doc-card-meta";
  const metaParts = [doc.num_pages ? `${doc.num_pages} pages` : "PDF"];
  if (doc.size) metaParts.push(formatBytes(doc.size));
  const docStudied = formatDuration(doc.seconds_total);
  if (docStudied) metaParts.push(`⏱ ${docStudied}`);
  m.textContent = metaParts.join("  ·  ");
  body.append(t, m);

  const buttons = document.createElement("div");
  buttons.className = "doc-card-buttons";

  const download = document.createElement("a");
  download.className = "doc-card-dl";
  download.title = "Download PDF";
  download.textContent = "⬇";
  download.href = `/api/documents/${doc.id}/file`;
  download.setAttribute("download", doc.original_name || doc.title || "paper.pdf");
  download.addEventListener("click", (e) => e.stopPropagation());

  const rename = document.createElement("button");
  rename.type = "button";
  rename.className = "doc-card-rename";
  rename.title = "Rename PDF";
  rename.textContent = "✎";
  rename.addEventListener("click", (e) => {
    e.stopPropagation();
    renameDocument(doc).catch(console.error);
  });

  const del = document.createElement("button");
  del.type = "button";
  del.className = "doc-card-del";
  del.title = "Delete PDF";
  del.textContent = "⌫";
  del.addEventListener("click", (e) => {
    e.stopPropagation();
    deleteDocument(doc).catch(console.error);
  });

  buttons.append(download, rename, del);
  const move = document.createElement("button");
  move.type = "button";
  move.className = "ws-btn doc-move-btn";
  move.textContent = "Move to...";
  move.title = "Move PDF to another workspace or Uploaded";
  move.addEventListener("click", (e) => {
    e.stopPropagation();
    chooseDocumentWorkspace(doc).catch(showDocumentError);
  });

  // Study-schedule row: a "studied" toggle, a deadline date input, and a small
  // status chip. Everything here stops propagation so clicks don't open the reader.
  const sched = document.createElement("div");
  sched.className = "doc-card-sched";

  const studied = document.createElement("button");
  studied.type = "button";
  studied.className = "doc-sched-studied" + (doc.studied ? " on" : "");
  studied.title = doc.studied ? "Studied — click to unmark" : "Mark as studied";
  studied.textContent = doc.studied ? "✓ studied" : "mark studied";
  studied.addEventListener("click", (e) => {
    e.stopPropagation();
    setDocSchedule(doc, { studied: !doc.studied }).catch(console.error);
  });

  const date = document.createElement("input");
  date.type = "date";
  date.className = "doc-sched-date";
  date.title = "Set deadline";
  date.value = (doc.deadline || "").slice(0, 10);
  date.addEventListener("mousedown", (e) => e.stopPropagation());
  // Clicking anywhere on the field pops the calendar (not just the tiny indicator).
  date.addEventListener("click", (e) => {
    e.stopPropagation();
    try {
      date.showPicker();
    } catch (_) {}
  });
  date.addEventListener("change", (e) => {
    e.stopPropagation();
    setDocSchedule(doc, { deadline: date.value || null }).catch(console.error);
  });

  sched.append(studied, date);
  const label = deadlineLabel(doc.deadline, doc.studied);
  if (label) {
    const chip = document.createElement("span");
    chip.className = "doc-sched-chip";
    chip.textContent = label;
    sched.append(chip);
  }

  card.append(body, buttons, move, sched);
  return card;
}

// Persist a document's deadline/studied change, update local state, and re-render
// whichever workspace view is open (board or timeline) plus the home tint source.
async function setDocSchedule(doc, patch) {
  const res = await fetch(`/api/documents/${doc.id}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(patch),
  });
  if (!res.ok) {
    const data = await res.json();
    showDocumentError(new Error(data.detail || "Failed to update schedule"));
    return;
  }
  const data = await res.json();
  const updated = data && data.document;
  const list = state.wsDetail.documents || [];
  const idx = list.findIndex((d) => d.id === doc.id);
  if (idx >= 0) list[idx] = updated || { ...list[idx], ...patch };
  if (state.view === "home") {
    await fetchUploadedDocuments();
    renderUploaded();
  } else {
    renderWorkspaceDetail();
  }
}

function clearDropMarkers() {
  if (!els.wsBoard) return;
  els.wsBoard
    .querySelectorAll(".ws-col.drag-over")
    .forEach((el) => el.classList.remove("drag-over"));
}

function renderBoard() {
  if (!els.wsBoard) return;
  const docs = state.wsDetail.documents || [];
  const cats = (state.wsDetail.categories || [])
    .slice()
    .sort((a, b) => (a.position || 0) - (b.position || 0));

  // Group documents by category id (null → Uncategorized sentinel).
  const byCat = new Map();
  byCat.set(UNCATEGORIZED, []);
  cats.forEach((c) => byCat.set(c.id, []));
  docs.forEach((d) => {
    const key = d.category_id && byCat.has(d.category_id) ? d.category_id : UNCATEGORIZED;
    byCat.get(key).push(d);
  });
  // Documents already arrive ordered by position from the API; keep that order.

  const columns = [];
  cats.forEach((c) => columns.push(buildColumn(c.id, c.title, byCat.get(c.id) || [], c)));
  // Uncategorized column is always present and sits last.
  columns.push(buildColumn(UNCATEGORIZED, "Uncategorized", byCat.get(UNCATEGORIZED) || [], null));

  els.wsBoard.replaceChildren(...columns);
}

function buildColumn(colId, title, docs, category) {
  const col = document.createElement("div");
  col.className = "ws-col";
  col.dataset.colId = colId;

  const head = document.createElement("div");
  head.className = "ws-col-head";
  const label = document.createElement("div");
  label.className = "ws-col-title";
  label.textContent = title;
  if (category) {
    label.title = "Double-click to rename";
    label.classList.add("renamable");
    label.addEventListener("dblclick", () => renameCategory(category).catch(console.error));
  }
  const count = document.createElement("span");
  count.className = "ws-col-count";
  count.textContent = String(docs.length);
  head.append(label, count);

  if (category) {
    const actions = document.createElement("div");
    actions.className = "ws-col-actions";
    const rename = document.createElement("button");
    rename.type = "button";
    rename.className = "ws-col-btn";
    rename.title = "Rename category";
    rename.textContent = "✎";
    rename.addEventListener("click", (e) => {
      e.stopPropagation();
      renameCategory(category).catch(console.error);
    });
    const del = document.createElement("button");
    del.type = "button";
    del.className = "ws-col-btn danger";
    del.title = "Delete category";
    del.textContent = "⌫";
    del.addEventListener("click", (e) => {
      e.stopPropagation();
      deleteCategory(category).catch(console.error);
    });
    actions.append(rename, del);
    head.append(actions);
  }

  const bodyWrap = document.createElement("div");
  bodyWrap.className = "ws-col-body";
  if (docs.length) {
    docs.forEach((d) => bodyWrap.append(buildDocCard(d)));
  } else {
    const empty = document.createElement("div");
    empty.className = "ws-col-empty";
    empty.textContent = "Drop PDFs here";
    bodyWrap.append(empty);
  }

  const newCategoryId = colId === UNCATEGORIZED ? null : colId;

  // Drop target: the whole column. Accepts both an internal card drag (reorder /
  // move between columns) and an external file drag (upload PDFs into this column).
  col.addEventListener("dragover", (e) => {
    const isFile = e.dataTransfer && Array.from(e.dataTransfer.types || []).includes("Files");
    if (!state.dragDocId && !isFile) return;
    e.preventDefault();
    if (e.dataTransfer) e.dataTransfer.dropEffect = isFile ? "copy" : "move";
    col.classList.add("drag-over");
  });
  col.addEventListener("dragleave", (e) => {
    // Only clear when leaving the column entirely, not when crossing child elements.
    if (!col.contains(e.relatedTarget)) col.classList.remove("drag-over");
  });
  col.addEventListener("drop", (e) => {
    e.preventDefault();
    col.classList.remove("drag-over");
    // External files dropped from the OS → upload them into this column.
    const files = e.dataTransfer && e.dataTransfer.files;
    if (files && files.length) {
      state.dragDocId = null;
      uploadFilesToCategory(files, newCategoryId).catch(console.error);
      return;
    }
    const docId = state.dragDocId;
    state.dragDocId = null;
    if (!docId) return;
    const position = computeDropPosition(bodyWrap, newCategoryId, docId, e.clientY);
    moveDocument(docId, newCategoryId, position).catch(console.error);
  });

  col.append(head, bodyWrap);
  return col;
}

// Figure out the float position for a dropped card, based on where (vertically) it
// landed relative to the sibling cards already in the target column.
function computeDropPosition(bodyWrap, newCategoryId, draggedId, clientY) {
  const siblings = Array.from(bodyWrap.querySelectorAll(".doc-card"))
    .filter((el) => el.dataset.docId !== draggedId)
    .map((el) => state.wsDetail.documents.find((d) => d.id === el.dataset.docId))
    .filter(Boolean);

  // Find insertion index: first sibling whose vertical midpoint is below the cursor.
  const cards = Array.from(bodyWrap.querySelectorAll(".doc-card")).filter(
    (el) => el.dataset.docId !== draggedId
  );
  let index = siblings.length;
  for (let i = 0; i < cards.length; i += 1) {
    const rect = cards[i].getBoundingClientRect();
    if (clientY < rect.top + rect.height / 2) {
      index = i;
      break;
    }
  }

  const posOf = (d) => (typeof d.position === "number" ? d.position : 0);
  if (!siblings.length) return 1;
  if (index <= 0) return posOf(siblings[0]) - 1;
  if (index >= siblings.length) return posOf(siblings[siblings.length - 1]) + 1;
  return (posOf(siblings[index - 1]) + posOf(siblings[index])) / 2;
}

async function moveDocument(docId, categoryId, position) {
  const doc = state.wsDetail.documents.find((d) => d.id === docId);
  if (!doc) return;
  // Optimistic update, then persist; re-fetch on failure to resync.
  const prev = { category_id: doc.category_id, position: doc.position };
  doc.category_id = categoryId;
  doc.position = position;
  state.wsDetail.documents.sort((a, b) => (a.position || 0) - (b.position || 0));
  renderBoard();
  try {
    const res = await fetch(`/api/documents/${docId}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ category_id: categoryId, position }),
    });
    if (!res.ok) throw new Error("Move failed");
    const data = await res.json();
    if (data.document) Object.assign(doc, data.document);
  } catch (err) {
    console.error(err);
    doc.category_id = prev.category_id;
    doc.position = prev.position;
    await refreshWorkspaceDetail();
  }
}

async function createCategory() {
  const wsId = state.currentWorkspaceId;
  if (!wsId) return;
  const title = (await showInputModal("New category name") || "").trim();
  if (!title) return;
  try {
    const res = await fetch(`/api/workspaces/${wsId}/categories`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title }),
    });
    if (!res.ok) throw new Error("Create failed");
    await refreshWorkspaceDetail();
  } catch (err) {
    console.error(err);
  }
}

async function renameCategory(cat) {
  const title = (await showInputModal("Rename category", cat.title || "") || "").trim();
  if (!title || title === cat.title) return;
  try {
    const res = await fetch(`/api/categories/${cat.id}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title }),
    });
    if (!res.ok) throw new Error("Rename failed");
    await refreshWorkspaceDetail();
  } catch (err) {
    console.error(err);
  }
}

async function deleteCategory(cat) {
  if (!await showConfirmModal(`Delete category “${cat.title}”? Its PDFs move to Uncategorized.`)) return;
  try {
    const res = await fetch(`/api/categories/${cat.id}`, { method: "DELETE" });
    if (!res.ok) throw new Error("Delete failed");
    await refreshWorkspaceDetail();
  } catch (err) {
    console.error(err);
  }
}

async function refreshWorkspaceDetail() {
  await fetchWorkspaceDetail(state.currentWorkspaceId);
  renderWorkspaceDetail();
}

// Fill the workspace Settings block from the (masked) workspace object. The API key is
// never returned by the server; we only know whether one is set (ws.has_api_key).
function renderWorkspaceSettings(ws) {
  if (!els.wsSettingsForm) return;
  if (els.wsApiBaseUrl) els.wsApiBaseUrl.value = (ws && ws.api_base_url) || "";
  if (els.wsApiAuthType) els.wsApiAuthType.value = (ws && ws.api_auth_type) || "bearer";
  if (els.wsApiModel) els.wsApiModel.value = (ws && ws.api_model) || "";
  if (els.wsApiKey) {
    els.wsApiKey.value = "";
    els.wsApiKey.placeholder = ws && ws.has_api_key ? "•••••••• (configured — blank keeps it)" : "Leave blank to use server default";
  }
  if (els.wsSettingsStatus) els.wsSettingsStatus.textContent = "";
}

async function saveWorkspaceSettings(options = {}) {
  const ws = currentWorkspace() || state.wsDetail.workspace;
  if (!ws) return;
  const body = {
    api_base_url: els.wsApiBaseUrl ? els.wsApiBaseUrl.value.trim() : "",
    api_auth_type: els.wsApiAuthType ? els.wsApiAuthType.value : "bearer",
    api_model: els.wsApiModel ? els.wsApiModel.value.trim() : "",
  };
  if (options.clearKey) {
    body.clear_api_key = true;
  } else if (els.wsApiKey && els.wsApiKey.value.trim()) {
    body.api_key = els.wsApiKey.value.trim();
  }
  if (els.wsSettingsStatus) els.wsSettingsStatus.textContent = "Saving…";
  try {
    const res = await fetch(`/api/workspaces/${ws.id}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    const updated = data.workspace || null;
    if (updated) {
      state.wsDetail.workspace = updated;
      const idx = state.workspaces.findIndex((w) => w.id === updated.id);
      if (idx >= 0) state.workspaces[idx] = { ...state.workspaces[idx], ...updated };
    }
    renderWorkspaceSettings(updated || ws);
    if (els.wsSettingsStatus) els.wsSettingsStatus.textContent = options.clearKey ? "Key cleared." : "Saved.";
  } catch (err) {
    console.error(err);
    if (els.wsSettingsStatus) els.wsSettingsStatus.textContent = "Save failed.";
  }
}

async function renameWorkspace(ws) {
  const next = await showInputModal("Rename workspace", ws.title || "");
  if (next == null) return;
  const title = next.trim();
  if (!title || title === ws.title) return;
  try {
    const res = await fetch(`/api/workspaces/${ws.id}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title }),
    });
    if (!res.ok) {
      const data = await res.json().catch(() => ({}));
      throw new Error(data.detail || data.error || "Rename failed");
    }
    await fetchWorkspaces();
    if (state.view === "workspace" && state.currentWorkspaceId === ws.id) {
      await fetchWorkspaceDetail(ws.id);
    }
    refreshCurrentScreen();
  } catch (err) {
    window.alert(err.message);
  }
}

async function removeWorkspace(ws) {
  const warn = `Delete workspace "${ws.title}"?\nIts ${ws.document_count || 0} PDF(s), with all highlights and question trees, will be permanently deleted.`;
  if (!await showConfirmModal(warn)) return;
  try {
    const res = await fetch(`/api/workspaces/${ws.id}`, { method: "DELETE" });
    if (!res.ok) {
      const data = await res.json().catch(() => ({}));
      throw new Error(data.detail || data.error || "Delete failed");
    }
    if (state.currentWorkspaceId === ws.id) {
      state.currentWorkspaceId = null;
      try {
        localStorage.removeItem("currentWorkspaceId");
      } catch {}
    }
    await fetchWorkspaces();
    // If we deleted the workspace we're viewing → go home; otherwise refresh the current page.
    if (state.view !== "home" && parseRoute().wsId === ws.id) {
      navigate("home");
    } else {
      refreshCurrentScreen();
    }
  } catch (err) {
    window.alert(err.message);
  }
}

async function renameDocument(doc) {
  if (!doc) return;
  const next = await showInputModal("Rename PDF", doc.title || doc.original_name || "");
  if (!next) return;
  const title = next.trim();
  if (!title || title === (doc.title || doc.original_name)) return;
  
  try {
    const res = await fetch(`/api/documents/${doc.id}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title }),
    });
    if (!res.ok) {
      const data = await res.json().catch(() => ({}));
      throw new Error(data.detail || data.error || "Rename failed");
    }
    await applyRoute();
  } catch (err) {
    window.alert(err.message);
  }
}

// Upload a workspace .zip (exported by this app) and open the freshly imported copy.
async function importWorkspaceFile(fileObj) {
  if (!fileObj) return;
  const form = new FormData();
  form.append("file", fileObj);
  if (els.homeImportBtn) {
    els.homeImportBtn.disabled = true;
    els.homeImportBtn.textContent = "Importing…";
  }
  try {
    const res = await fetch("/api/workspaces/import", { method: "POST", body: form });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || data.error || "Import failed");
    await fetchWorkspaces();
    if (data.workspace && data.workspace.id) {
      navigate("workspace", { wsId: data.workspace.id });
    } else {
      refreshCurrentScreen();
    }
  } catch (err) {
    window.alert(err.message || "Import failed");
  } finally {
    if (els.homeImportBtn) {
      els.homeImportBtn.disabled = false;
      els.homeImportBtn.textContent = "Import";
    }
    if (els.homeImportInput) els.homeImportInput.value = "";
  }
}

async function deleteDocument(doc) {
  if (!doc) return;
  if (!await showConfirmModal(
    `Delete "${doc.title || doc.original_name}"?\nAll of its highlights and question nodes will be deleted too, and this can't be undone.`
  )) return;
  try {
    const res = await fetch(`/api/documents/${doc.id}`, { method: "DELETE" });
    if (!res.ok) {
      const data = await res.json().catch(() => ({}));
      throw new Error(data.detail || data.error || "Delete failed");
    }
    await applyRoute();
  } catch (err) {
    window.alert(err.message);
  }
}

async function fetchDocuments() {
  const wsId = state.currentWorkspaceId;
  try {
    const url = wsId ? `/api/documents?workspace_id=${encodeURIComponent(wsId)}` : "/api/documents?unassigned=true";
    const res = await fetch(url);
    const data = await res.json();
    state.documents = data.documents || [];
  } catch (err) {
    console.error(err);
    state.documents = [];
  }
  // Validate the current document: fall back to the first one (or null).
  if (state.currentDocId && !state.documents.some((d) => d.id === state.currentDocId)) {
    state.currentDocId = null;
  }
  if (!state.currentDocId && state.documents.length) {
    state.currentDocId = state.documents[0].id;
  }
  if (state.currentDocId) localStorage.setItem("currentDocId", state.currentDocId);
  else localStorage.removeItem("currentDocId");
}

function nodesForDocument(docId) {
  if (!docId) return [];
  return state.allNodes
    .filter((node) => node.document_id === docId)
    .sort((a, b) => String(a.created_at).localeCompare(String(b.created_at)));
}

async function fetchTree({ keepSelection = true } = {}) {
  const res = await fetch("/api/tree");
  const data = await res.json();
  state.allNodes = data.nodes || [];
  // Uploaded documents use the unassigned file scope, not every workspace's files.
  state.allFiles = data.files || [];
  state.files = state.currentWorkspaceId
    ? state.allFiles.filter((f) => f.workspace_id === state.currentWorkspaceId)
    : state.allFiles.filter((f) => !f.workspace_id);
  state.workDir = data.work_dir || "";
  state.nodes = nodesForDocument(state.currentDocId);
  rebuildIndexes();

  if (!keepSelection || (state.selectedId && !state.nodeById.has(state.selectedId))) {
    state.selectedId = null;
  }
  if (state.parentId && !state.nodeById.has(state.parentId)) {
    state.parentId = state.selectedId;
  }
  if (!state.selectedId && !state.newThread && state.nodes.length) {
    state.selectedId = state.nodes[0].id;
    state.parentId = state.selectedId;
  }
  render();
}

async function fetchHighlights() {
  if (!state.currentDocId) {
    state.highlights = [];
    renderHighlights();
    return;
  }
  try {
    const res = await fetch(`/api/documents/${state.currentDocId}/highlights`);
    const data = await res.json();
    state.highlights = data.highlights || [];
  } catch (err) {
    console.error(err);
    state.highlights = [];
  }
  renderHighlights();
}

async function selectDocument(docId, { keepNode = false } = {}) {
  state.currentDocId = docId || null;
  if (docId) localStorage.setItem("currentDocId", docId);
  else localStorage.removeItem("currentDocId");
  // Begin/continue time tracking for whichever document is now open (fire-and-forget).
  timeTrackStart(docId).catch(console.error);
  if (!keepNode) {
    state.selectedId = null;
    state.parentId = null;
    state.newThread = false; // a fresh document should default-select its own root
  }
  state.pendingSelection = null;
  state.activeHighlightId = null;
  await Promise.all([fetchTree({ keepSelection: keepNode }), fetchHighlights(), loadPdf()]);
  renderDocumentSelect();
  renderComposer();
}

function rebuildIndexes() {
  state.nodeById = new Map(state.nodes.map((node) => [node.id, node]));
  state.childrenByParent = new Map();
  for (const node of state.nodes) {
    const key = node.parent_id || "__root__";
    if (!state.childrenByParent.has(key)) state.childrenByParent.set(key, []);
    state.childrenByParent.get(key).push(node);
  }
  for (const children of state.childrenByParent.values()) {
    children.sort((a, b) => String(a.created_at).localeCompare(String(b.created_at)));
  }
}

function render() {
  layoutTree();
  computeSelectedPath();
  assignBranchColors();
  applyTransform();
  renderTree();
  renderMiniMap();
  renderConversation();
  renderNotePanel();
  renderComposer();
  renderBreadcrumb();
  renderDocumentSelect();
  renderDirectionControls();
  renderBackendControls();
  renderWebSearchControls();
  renderHighlights();
  els.emptyState.classList.toggle("visible", state.nodes.length === 0);
}

function currentDocument() {
  return state.documents.find((d) => d.id === state.currentDocId) || null;
}

function renderDocumentSelect() {
  if (!els.documentSelect) return;
  const options = [];
  if (!state.documents.length) {
    const empty = document.createElement("option");
    empty.value = "";
    empty.textContent = "Upload PDF →";
    options.push(empty);
  }
  for (const doc of state.documents) {
    const option = document.createElement("option");
    option.value = doc.id;
    option.textContent = compact(doc.title || doc.original_name || "Untitled", 36);
    options.push(option);
  }
  els.documentSelect.replaceChildren(...options);
  els.documentSelect.value = state.currentDocId || "";
  if (els.docDeleteBtn) els.docDeleteBtn.disabled = !state.currentDocId;
}

function layoutTree() {
  state.layout = new Map();
  const roots = state.nodes.filter((node) => !node.parent_id || !state.nodeById.has(node.parent_id));
  let leaf = 0;
  const visited = new Set();

  function walk(node, depth) {
    const breadthGap = state.treeDirection === "right" ? Y_GAP : X_GAP;
    if (!node || visited.has(node.id)) return leaf * breadthGap;
    visited.add(node.id);
    const children = state.childrenByParent.get(node.id) || [];
    let breadth;
    if (!children.length) {
      breadth = leaf * breadthGap;
      leaf += 1;
    } else {
      const positions = children.map((child) => walk(child, depth + 1));
      breadth = positions.reduce((sum, item) => sum + item, 0) / positions.length;
    }
    const pos = state.treeDirection === "right"
      ? { x: depth * X_GAP, y: breadth, depth }
      : { x: breadth, y: depth * Y_GAP, depth };
    state.layout.set(node.id, pos);
    return breadth;
  }

  for (const root of roots) {
    walk(root, 0);
    leaf += 0.6;
  }
}

function computeSelectedPath() {
  state.selectedPath = new Set();
  let current = selectedNode();
  while (current) {
    state.selectedPath.add(current.id);
    current = state.nodeById.get(current.parent_id);
  }
}

function branchKey(node) {
  let current = node;
  let parent = state.nodeById.get(current.parent_id);
  while (parent && parent.parent_id) {
    current = parent;
    parent = state.nodeById.get(parent.parent_id);
  }
  return current.id;
}

function assignBranchColors() {
  state.branchColors = new Map();
  let index = 0;
  const ordered = [...state.nodes].sort((a, b) => String(a.created_at).localeCompare(String(b.created_at)));
  for (const node of ordered) {
    const key = branchKey(node);
    if (!state.branchColors.has(key)) {
      state.branchColors.set(key, PALETTE[index % PALETTE.length]);
      index += 1;
    }
  }
}

function colorFor(node) {
  return state.branchColors.get(branchKey(node)) || PALETTE[0];
}

function matchesSearch(node) {
  const query = state.search.trim().toLowerCase();
  if (!query) return true;
  const text = `${node.title || ""} ${node.prompt || ""} ${node.answer || ""}`.toLowerCase();
  return text.includes(query);
}

function shouldDimNode(node) {
  if (state.search && !matchesSearch(node)) return true;
  if (isNodeActive(node)) return false;
  if (state.selectedId && state.selectedPath.size && !state.selectedPath.has(node.id)) {
    const selected = selectedNode();
    return selected && node.parent_id !== selected.id && selected.parent_id !== node.id;
  }
  return false;
}

function renderTree() {
  els.edgeLayer.replaceChildren();
  els.nodeLayer.replaceChildren();

  for (const node of state.nodes) {
    if (!node.parent_id) continue;
    const parent = state.nodeById.get(node.parent_id);
    if (!parent) continue;
    const from = state.layout.get(parent.id);
    const to = state.layout.get(node.id);
    if (!from || !to) continue;
    const path = svgEl("path");
    if (state.treeDirection === "right") {
      const sx = from.x + NODE_W;
      const sy = from.y + NODE_H / 2;
      const tx = to.x;
      const ty = to.y + NODE_H / 2;
      const midX = sx + (tx - sx) / 2;
      path.setAttribute("d", `M${sx},${sy} C${midX},${sy} ${midX},${ty} ${tx},${ty}`);
    } else {
      const sx = from.x + NODE_W / 2;
      const sy = from.y + NODE_H;
      const tx = to.x + NODE_W / 2;
      const ty = to.y;
      const midY = sy + (ty - sy) / 2;
      path.setAttribute("d", `M${sx},${sy} C${sx},${midY} ${tx},${midY} ${tx},${ty}`);
    }
    path.setAttribute("class", edgeClass(parent, node));
    path.style.setProperty("--edge-color", colorFor(node));
    els.edgeLayer.appendChild(path);
  }

  for (const node of state.nodes) {
    const pos = state.layout.get(node.id);
    if (!pos) continue;
    const foreign = svgEl("foreignObject");
    foreign.setAttribute("x", pos.x - NODE_OVERFLOW);
    foreign.setAttribute("y", pos.y - NODE_OVERFLOW);
    foreign.setAttribute("width", NODE_W + NODE_OVERFLOW * 2);
    foreign.setAttribute("height", NODE_H + NODE_OVERFLOW * 2);
    const card = makeNodeCard(node);
    card.style.margin = `${NODE_OVERFLOW}px`;
    foreign.appendChild(card);
    els.nodeLayer.appendChild(foreign);
  }
}

function edgeClass(parent, node) {
  const active = state.selectedPath.has(parent.id) && state.selectedPath.has(node.id);
  const dimmed = state.selectedId && !active;
  return ["edge", active ? "active" : "", dimmed ? "dimmed" : ""].filter(Boolean).join(" ");
}

function positionNodeNotePreview(target) {
  const rect = target.getBoundingClientRect();
  const preview = els.nodeNotePreview;
  const margin = 10;
  const width = preview.offsetWidth || 260;
  const height = preview.offsetHeight || 160;
  const left = clamp(rect.left, margin, window.innerWidth - width - margin);
  let top = rect.bottom + 8;
  if (top + height > window.innerHeight - margin) {
    top = rect.top - height - 8;
  }
  preview.style.left = `${left}px`;
  preview.style.top = `${clamp(top, margin, window.innerHeight - height - margin)}px`;
}

let nodeNotePreviewHideTimer = null;

function cancelNodeNotePreviewHide() {
  if (nodeNotePreviewHideTimer) {
    clearTimeout(nodeNotePreviewHideTimer);
    nodeNotePreviewHideTimer = null;
  }
}

function showNodeNotePreview(node, target) {
  const note = String(noteTextForNode(node) || "").trim();
  if (!note) return;
  cancelNodeNotePreviewHide();
  els.nodeNotePreview.replaceChildren(renderMarkdown(note));
  els.nodeNotePreview.hidden = false;
  positionNodeNotePreview(target);
}

// Short grace delay just bridges the ~8px visual gap between the node card and the
// preview so the cursor can transit onto the preview to scroll. Effectively instant.
function hideNodeNotePreview() {
  cancelNodeNotePreviewHide();
  nodeNotePreviewHideTimer = setTimeout(() => {
    els.nodeNotePreview.hidden = true;
    nodeNotePreviewHideTimer = null;
  }, 180);
}

function hideNodeNotePreviewImmediate() {
  cancelNodeNotePreviewHide();
  els.nodeNotePreview.hidden = true;
}

function noteTextForNode(node) {
  if (!node) return "";
  if (state.noteDraftNodeId === node.id) return state.noteDraft || "";
  return node.note_md || "";
}

function positionNodePromptPreview(target) {
  const rect = target.getBoundingClientRect();
  const preview = els.nodePromptPreview;
  const margin = 10;
  const width = preview.offsetWidth || 360;
  const height = preview.offsetHeight || 220;
  const left = clamp(rect.left, margin, window.innerWidth - width - margin);
  let top = rect.bottom + 8;
  if (top + height > window.innerHeight - margin) {
    top = rect.top - height - 8;
  }
  preview.style.left = `${left}px`;
  preview.style.top = `${clamp(top, margin, window.innerHeight - height - margin)}px`;
}

function showNodePromptPreview(node, target) {
  const prompt = String(node.prompt || "").trim();
  if (!prompt) return;
  const children = [];
  const hl = node.source_highlight_id ? highlightById(node.source_highlight_id) : null;
  const quote = hl ? String(hl.quote || "").trim() : "";
  if (quote) {
    const cite = document.createElement("blockquote");
    cite.className = "node-prompt-preview-quote";
    cite.textContent = quote;
    children.push(cite);
  }
  const pre = document.createElement("pre");
  pre.textContent = prompt;
  children.push(pre);
  els.nodePromptPreview.replaceChildren(...children);
  els.nodePromptPreview.hidden = false;
  positionNodePromptPreview(target);
}

function hideNodePromptPreview() {
  els.nodePromptPreview.hidden = true;
}

function openNodeNote(nodeId) {
  hideNodePromptPreview();
  selectNode(nodeId);
  revealNotes();
}

function makeNodeCard(node) {
  const card = document.createElement("div");
  card.setAttribute("xmlns", "http://www.w3.org/1999/xhtml");
  card.className = [
    "node-card",
    node.id === state.selectedId ? "selected" : "",
    shouldDimNode(node) ? "dimmed" : "",
    isNodeActive(node) ? "running" : "",
  ]
    .filter(Boolean)
    .join(" ");
  card.style.setProperty("--node-color", colorFor(node));
  card.dataset.nodeId = node.id;
  const noteText = String(noteTextForNode(node)).trim();

  card.addEventListener("mouseenter", (event) => {
    if (event.target.closest && event.target.closest(".node-note-button")) return;
    hideNodeNotePreviewImmediate();
    showNodePromptPreview(node, card);
  });
  card.addEventListener("mousemove", (event) => {
    if (event.target.closest && event.target.closest(".node-note-button")) {
      hideNodePromptPreview();
      return;
    }
    positionNodePromptPreview(card);
  });
  card.addEventListener("mouseleave", () => {
    hideNodePromptPreview();
    if (noteText) hideNodeNotePreview();
  });

  if (noteText) {
    const noteButton = document.createElement("button");
    noteButton.type = "button";
    noteButton.className = "node-note-button";
    noteButton.setAttribute("aria-label", "Notes");
    noteButton.setAttribute("title", "");
    noteButton.textContent = "N";
    noteButton.addEventListener("mouseenter", (event) => {
      hideNodePromptPreview();
      showNodeNotePreview(node, event.currentTarget);
    });
    noteButton.addEventListener("mousemove", (event) => positionNodeNotePreview(event.currentTarget));
    noteButton.addEventListener("click", (event) => {
      event.stopPropagation();
      hideNodeNotePreviewImmediate();
      openNodeNote(node.id);
    });
    card.appendChild(noteButton);
  }

  const top = document.createElement("div");
  top.className = "node-top";
  const title = document.createElement("div");
  title.className = "node-title";
  title.textContent = node.title || "Node";
  const markers = document.createElement("div");
  markers.className = "node-markers";
  const dot = document.createElement("span");
  dot.className = `status-dot status-${node.status || "queued"}`;
  markers.appendChild(dot);
  top.append(title, markers);

  const snippet = document.createElement("div");
  snippet.className = "node-snippet";
  snippet.textContent = compact(node.answer || node.error || node.prompt, 120);

  const bottom = document.createElement("div");
  bottom.className = "node-bottom";
  const badges = document.createElement("div");
  badges.className = "node-badges";
  const children = state.childrenByParent.get(node.id) || [];
  for (const value of [`${formatTokens(node.total_tokens)} tok`, `${node.tools_count || 0} tool`, `${children.length} fork`]) {
    const badge = document.createElement("span");
    badge.className = "badge";
    badge.textContent = value;
    badges.appendChild(badge);
  }
  const status = document.createElement("span");
  status.className = "node-status-label";
  status.textContent = statusText(node.status);
  bottom.append(badges, status);
  const content = document.createElement("div");
  content.className = "node-content";
  content.append(top, snippet, bottom);
  card.appendChild(content);

  card.addEventListener("click", (event) => {
    event.stopPropagation();
    selectNode(node.id);
  });
  card.addEventListener("dblclick", (event) => {
    event.stopPropagation();
    setParent(node.id);
  });
  return card;
}

function selectNode(id) {
  hideNodePromptPreview();
  hideNodeNotePreviewImmediate();
  state.noteHighlightId = null; // choosing a node exits highlight-note mode
  state.newThread = false; // choosing a node exits new-thread mode
  state.selectedId = id;
  state.parentId = id;
  state.scrollConversationToNode = id; // jump to this node's question in the conversation
  render();
  fetchWorkspaceFiles().catch(console.error);
  revealNodeSourceHighlight(state.nodeById.get(id));
}

function setParent(id) {
  if (id) state.newThread = false; // picking a parent means continuing, not a fresh thread
  state.parentId = id || null;
  state.selectedId = id || state.selectedId;
  renderComposer();
  els.promptInput.focus();
}

function applyTransform() {
  els.viewport.setAttribute("transform", `translate(${state.transform.x} ${state.transform.y}) scale(${state.transform.k})`);
}

const MIN_K = 0.05;
const MAX_K = 2.4;
// Zoom the default tree view settles on: cards render at full size so their
// question text and note previews are comfortably readable.
const DEFAULT_TREE_K = 1;

function zoomAt(factor, clientX, clientY) {
  const rect = els.treeSvg.getBoundingClientRect();
  const px = clientX - rect.left;
  const py = clientY - rect.top;
  const beforeX = (px - state.transform.x) / state.transform.k;
  const beforeY = (py - state.transform.y) / state.transform.k;
  const nextK = clamp(state.transform.k * factor, MIN_K, MAX_K);
  state.transform.x = px - beforeX * nextK;
  state.transform.y = py - beforeY * nextK;
  state.transform.k = nextK;
  applyTransform();
  renderMiniMap();
}

function fitTreeToView({ margin = 60, allowZoomIn = false } = {}) {
  if (!state.layout.size) return;
  const rect = els.canvasHost.getBoundingClientRect();
  const bounds = treeBounds();
  const fitK = Math.min(
    (rect.width - margin * 2) / Math.max(bounds.w, 1),
    (rect.height - margin * 2) / Math.max(bounds.h, 1),
  );
  const targetK = allowZoomIn ? fitK : Math.min(fitK, 1);
  state.transform.k = clamp(targetK, MIN_K, MAX_K);
  state.transform.x = rect.width / 2 - (bounds.x + bounds.w / 2) * state.transform.k;
  state.transform.y = rect.height / 2 - (bounds.y + bounds.h / 2) * state.transform.k;
  applyTransform();
  renderMiniMap();
}

function focusSelected() {
  fitTreeToView();
}

// Default view when opening a PDF or after adding/removing a node: center the
// selected node at a readable zoom rather than fitting the whole tree. Fitting
// the whole tree shrinks the scale below 1 once there are more than a couple of
// nodes, which makes each card and its note preview too small to read. Falls
// back to a whole-tree fit when nothing is selected.
function focusDefault() {
  const id = state.selectedId;
  if (id && state.layout.has(id)) {
    centerOnNode(id, { forceK: DEFAULT_TREE_K });
  } else {
    fitTreeToView();
  }
}

// Pan (and zoom in if the tree is far out) so a single node sits centered in
// the view. Used when jumping to a node from its linked PDF highlight and for
// the default view (with forceK, which pins the zoom regardless of the current
// scale instead of only zooming in from it).
function centerOnNode(id, { minK = 0.8, forceK = null } = {}) {
  const pos = state.layout.get(id);
  if (!pos) return;
  const rect = els.canvasHost.getBoundingClientRect();
  const targetK = clamp(forceK != null ? forceK : Math.max(state.transform.k, minK), MIN_K, MAX_K);
  state.transform.k = targetK;
  state.transform.x = rect.width / 2 - (pos.x + NODE_W / 2) * targetK;
  state.transform.y = rect.height / 2 - (pos.y + NODE_H / 2) * targetK;
  applyTransform();
  renderMiniMap();
}

function treeBounds() {
  if (!state.layout.size) return { x: 0, y: 0, w: NODE_W, h: NODE_H };
  const xs = [];
  const ys = [];
  for (const pos of state.layout.values()) {
    xs.push(pos.x, pos.x + NODE_W);
    ys.push(pos.y, pos.y + NODE_H);
  }
  const minX = Math.min(...xs);
  const maxX = Math.max(...xs);
  const minY = Math.min(...ys);
  const maxY = Math.max(...ys);
  return { x: minX, y: minY, w: maxX - minX, h: maxY - minY };
}

function miniMapGeometry() {
  const canvas = els.miniMap;
  const cssW = canvas.clientWidth || 180;
  const cssH = canvas.clientHeight || 116;
  if (!state.layout.size) return { cssW, cssH, scale: 0, tx: 0, ty: 0 };
  const bounds = treeBounds();
  const pad = 12;
  const scale = Math.min(
    (cssW - pad * 2) / Math.max(bounds.w, 1),
    (cssH - pad * 2) / Math.max(bounds.h, 1),
  );
  return {
    cssW,
    cssH,
    scale,
    tx: pad - bounds.x * scale,
    ty: pad - bounds.y * scale,
  };
}

function renderMiniMap() {
  const canvas = els.miniMap;
  const ctx = canvas.getContext("2d");
  const dpr = window.devicePixelRatio || 1;
  const geo = miniMapGeometry();
  const { cssW, cssH, scale, tx, ty } = geo;
  if (canvas.width !== cssW * dpr || canvas.height !== cssH * dpr) {
    canvas.width = cssW * dpr;
    canvas.height = cssH * dpr;
  }
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, cssW, cssH);
  ctx.fillStyle = "rgba(255, 253, 250, 0.92)";
  ctx.fillRect(0, 0, cssW, cssH);
  if (!state.layout.size) return;

  ctx.lineWidth = 1;
  for (const node of state.nodes) {
    const pos = state.layout.get(node.id);
    if (!pos) continue;
    ctx.fillStyle = node.id === state.selectedId ? colorFor(node) : "rgba(32, 33, 36, 0.34)";
    ctx.fillRect(tx + pos.x * scale, ty + pos.y * scale, Math.max(3, NODE_W * scale), Math.max(3, NODE_H * scale));
  }

  const host = els.canvasHost.getBoundingClientRect();
  const vx = (-state.transform.x / state.transform.k) * scale + tx;
  const vy = (-state.transform.y / state.transform.k) * scale + ty;
  const vw = (host.width / state.transform.k) * scale;
  const vh = (host.height / state.transform.k) * scale;
  ctx.strokeStyle = "#202124";
  ctx.strokeRect(vx, vy, vw, vh);
}

function selectedConversationPath() {
  const path = [];
  let current = selectedNode();
  const seen = new Set();
  while (current && !seen.has(current.id)) {
    seen.add(current.id);
    path.push(current);
    current = state.nodeById.get(current.parent_id);
  }
  return path.reverse();
}

function describeTool(item) {
  const type = item.type || "tool";
  if (type === "command_execution") {
    return {
      name: "Bash",
      detail: item.command || "Preparing to run a command",
      output: item.aggregated_output || "",
      status: item.status || "in_progress",
    };
  }
  if (type === "web_search") {
    const action = item.action || {};
    const query = item.query || action.query || (Array.isArray(action.queries) ? action.queries.join(", ") : "");
    return {
      name: "Search",
      detail: query || "Preparing to search",
      output: "",
      status: item.status || "in_progress",
    };
  }
  if (type === "summary") {
    const text = item.text || item.summary || item.content || item.message || "";
    return {
      name: "Context compaction",
      detail: "Codex automatically compacted the history to save context",
      output: text,
      status: item.status || "completed",
      kind: "summary",
    };
  }
  return {
    name: type.replaceAll("_", " "),
    detail: item.command || item.name || item.query || "",
    output: item.aggregated_output || "",
    status: item.status || "in_progress",
  };
}

function toolCallsForNode(node) {
  const calls = new Map();
  for (const event of node.raw_events || []) {
    const item = event.item;
    if (!item || typeof item !== "object") continue;
    const type = item.type || "";
    if (!["command_execution", "web_search", "summary"].includes(type) && !type.includes("tool")) continue;
    const key = item.id || `${type}-${calls.size}`;
    const described = describeTool(item);
    const eventType = event.type || "";
    calls.set(key, {
      ...described,
      status: eventType === "item.completed" ? "completed" : described.status,
    });
  }
  return [...calls.values()];
}

// Remembers each node's Tools & reasoning disclosure open/closed state so a
// background re-render (2.5s poll) or the running→done transition doesn't
// discard it. Keyed by node id; seeded from `active` on first render.
const toolDisclosureOpen = new Map();

function renderToolCalls(tools, active = false, nodeId = null) {
  if (!tools.length) return null;
  const list = document.createElement("div");
  list.className = "tool-list";
  for (const tool of tools) {
    const row = document.createElement("div");
    const classes = ["tool-call", tool.status === "completed" ? "completed" : "running"];
    if (tool.kind) classes.push(tool.kind);
    if (tool.kind === "summary") classes.push("collapsed");
    row.className = classes.join(" ");
    const spinner = document.createElement("span");
    spinner.className = "tool-spinner";
    const text = document.createElement("div");
    text.className = "tool-text";
    const title = document.createElement("div");
    title.className = "tool-title";
    if (tool.kind === "summary") {
      title.textContent = tool.name;
    } else {
      title.textContent = tool.status === "completed" ? `${tool.name} done` : `Calling ${tool.name}`;
    }
    const detail = document.createElement("div");
    detail.className = "tool-detail";
    detail.textContent = tool.detail || "-";
    text.append(title, detail);
    if (tool.output) {
      const output = document.createElement("pre");
      output.className = "tool-output";
      output.textContent = tool.kind === "summary" ? tool.output : compact(tool.output, 260);
      text.appendChild(output);
    }
    if (tool.kind === "summary") {
      row.addEventListener("click", () => row.classList.toggle("collapsed"));
    }
    row.append(spinner, text);
    list.appendChild(row);
  }
  // Fold the tool/reasoning activity into a disclosure so the final answer
  // stays the prominent message. Open by default while the node runs so live
  // activity is visible; the per-node state map below keeps the user's choice.
  const details = document.createElement("details");
  details.className = "tool-disclosure";
  // Default open while running; otherwise honor the remembered choice so the
  // panel survives re-renders and doesn't auto-close when the node finishes.
  let open = active;
  if (nodeId != null) {
    const remembered = toolDisclosureOpen.get(nodeId);
    if (remembered !== undefined) open = remembered;
    else toolDisclosureOpen.set(nodeId, open);
    details.addEventListener("toggle", () => toolDisclosureOpen.set(nodeId, details.open));
  }
  details.open = open;
  const summary = document.createElement("summary");
  summary.className = "tool-disclosure-summary";
  const running = tools.filter((t) => t.status !== "completed").length;
  const label = running
    ? `Tools & reasoning · ${running} running`
    : `Tools & reasoning · ${tools.length}`;
  summary.innerHTML = `<span class="tool-disclosure-caret" aria-hidden="true"></span><span class="tool-disclosure-label">${label}</span>`;
  details.append(summary, list);
  return details;
}

function makeTypingIndicator() {
  const dots = document.createElement("div");
  dots.className = "typing-dots";
  dots.setAttribute("aria-label", "Agent is running");
  for (let i = 0; i < 3; i += 1) {
    const dot = document.createElement("span");
    dots.appendChild(dot);
  }
  return dots;
}

function renderReferenceChips(attachments = [], workspaceRefs = []) {
  const refs = [
    ...attachments.map((item) => ({
      name: item.name || item.original_name || "",
      kind: fileKindForName(item.name || item.original_name || ""),
    })),
    ...workspaceRefs,
  ];
  if (!refs.length) return null;
  const wrap = document.createElement("div");
  wrap.className = "bubble-ref-list";
  for (const ref of refs) {
    wrap.appendChild(makeCompactFileChip(ref, false));
  }
  return wrap;
}

function makeBubble(role, text, meta = "", tools = [], active = false, attachments = [], workspaceRefs = [], node = null) {
  const row = document.createElement("div");
  row.className = ["bubble-row", role, active && role === "agent" ? "running" : ""].filter(Boolean).join(" ");
  const bubble = document.createElement("div");
  bubble.className = "chat-bubble";
  const label = document.createElement("div");
  label.className = "bubble-label";
  label.textContent = role === "user" ? "User" : "Agent";
  if (role === "agent" && node) {
    if ((node.raw_events || []).length) {
      const eventsBtn = document.createElement("button");
      eventsBtn.type = "button";
      eventsBtn.className = "bubble-events-btn";
      eventsBtn.textContent = "{ } JSON";
      eventsBtn.title = "View / download the raw agent events";
      eventsBtn.addEventListener("click", () => openEventsModal(node));
      label.appendChild(eventsBtn);
    }
    if (node.answer) {
      const viewBtn = document.createElement("button");
      viewBtn.type = "button";
      viewBtn.className = "bubble-events-btn";
      viewBtn.textContent = "View";
      viewBtn.title = "View full response";
      viewBtn.addEventListener("click", () => openAnswerModal(node.answer, node.title || `node-${node.id}`));
      label.appendChild(viewBtn);
    }
  }
  const toolList = role === "agent" ? renderToolCalls(tools, active, node ? node.id : null) : null;
  bubble.appendChild(label);
  if (toolList) bubble.appendChild(toolList);
  if (role === "agent") {
    bubble.appendChild(renderMarkdown(text || ""));
  } else {
    const body = document.createElement("pre");
    body.textContent = text || "";
    bubble.appendChild(body);
    const refs = renderReferenceChips(attachments, workspaceRefs);
    if (refs) bubble.appendChild(refs);
  }
  if (active && role === "agent") bubble.appendChild(makeTypingIndicator());
  if (meta) {
    const foot = document.createElement("div");
    foot.className = "bubble-meta";
    foot.textContent = meta;
    bubble.appendChild(foot);
  }
  row.appendChild(bubble);
  return row;
}

// ── Agent events JSON viewer ─────────────────────────────────────────────
// Lets the user review a node's raw agent events (tool calls, reasoning,
// search activity) in a modal and download them as a JSON file.
let _eventsModalJson = "";
let _eventsModalNode = null;

function openEventsModal(node) {
  _eventsModalNode = node;
  const events = node.raw_events || [];
  _eventsModalJson = JSON.stringify(events, null, 2);
  els.eventsModalBody.textContent = _eventsModalJson;
  els.eventsModal.hidden = false;
}

function closeEventsModal() {
  els.eventsModal.hidden = true;
  _eventsModalJson = "";
  _eventsModalNode = null;
}

function downloadEventsJson() {
  if (!_eventsModalNode) return;
  const blob = new Blob([_eventsModalJson], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  const base = (_eventsModalNode.title || `node-${_eventsModalNode.id}`)
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "") || `node-${_eventsModalNode.id}`;
  a.href = url;
  a.download = `${base}-events.json`;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

async function copyTextToClipboard(text) {
  // navigator.clipboard only exists in a secure context (https / localhost /
  // 127.0.0.1). When the app is opened over a LAN IP it is undefined, so fall
  // back to a hidden <textarea> + execCommand('copy').
  if (navigator.clipboard && window.isSecureContext) {
    await navigator.clipboard.writeText(text);
    return;
  }
  const ta = document.createElement("textarea");
  ta.value = text;
  ta.setAttribute("readonly", "");
  ta.style.position = "fixed";
  ta.style.top = "-9999px";
  ta.style.opacity = "0";
  document.body.appendChild(ta);
  ta.focus();
  ta.select();
  let ok = false;
  try {
    ok = document.execCommand("copy");
  } catch {
    ok = false;
  }
  ta.remove();
  if (!ok) throw new Error("copy command failed");
}

async function copyEventsJson() {
  try {
    await copyTextToClipboard(_eventsModalJson);
    els.eventsCopyBtn.textContent = "Copied";
    setTimeout(() => (els.eventsCopyBtn.textContent = "Copy"), 1200);
  } catch {
    els.eventsCopyBtn.textContent = "Copy failed";
    setTimeout(() => (els.eventsCopyBtn.textContent = "Copy"), 1200);
  }
}

// ── Full answer viewer ───────────────────────────────────────────────────
// Lets the user view the full agent response in a modal and download it as text.
let _answerModalText = "";
let _answerNodeTitle = null;

function openAnswerModal(text, nodeTitle = "node") {
  _answerModalText = text || "";
  _answerNodeTitle = nodeTitle;
  els.answerModalBody.textContent = _answerModalText;
  els.answerModal.hidden = false;
}

function closeAnswerModal() {
  els.answerModal.hidden = true;
  _answerModalText = "";
  _answerNodeTitle = null;
}

function downloadAnswerText() {
  if (!_answerModalText) return;
  const blob = new Blob([_answerModalText], { type: "text/plain" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  const base = (_answerNodeTitle || "response")
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "") || "response";
  a.href = url;
  a.download = `${base}-response.txt`;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

async function copyAnswerText() {
  try {
    await copyTextToClipboard(_answerModalText);
    els.answerCopyBtn.textContent = "Copied";
    setTimeout(() => (els.answerCopyBtn.textContent = "Copy"), 1200);
  } catch {
    els.answerCopyBtn.textContent = "Copy failed";
    setTimeout(() => (els.answerCopyBtn.textContent = "Copy"), 1200);
  }
}

// Notes are now their own pane (no longer a tab). Reveal it if collapsed and
// refresh its contents for the current target.
function revealNotes() {
  hideNoteContextMenu();
  if (!state.paneOpen.notes) setPaneOpen("notes", true);
  renderNotePanel();
}

// The note panel edits either the selected node's note or, when a highlight note is
// open, that highlight's note. Returns {kind, id, node|hl} or null.
function currentNoteTarget() {
  if (state.noteHighlightId) {
    const hl = highlightById(state.noteHighlightId);
    if (hl) return { kind: "highlight", id: hl.id, hl };
    state.noteHighlightId = null; // the highlight was deleted; fall back to the node
  }
  const node = selectedNode();
  return node ? { kind: "node", id: node.id, node } : null;
}

function noteTargetKey(target) {
  return target ? `${target.kind}:${target.id}` : null;
}

// Load the draft for the current target when it changes. Node notes are already in
// memory (node.note_md); highlight notes are fetched on demand and re-render on arrival.
// An unchanged target keeps any in-progress (dirty) draft intact.
function ensureNoteDraft() {
  const target = currentNoteTarget();
  const key = noteTargetKey(target);
  if (key === state.noteLoadedKey) return;
  state.noteLoadedKey = key;
  state.noteDraftNodeId = target && target.kind === "node" ? target.id : null;
  state.noteDirty = false;
  state.noteEditing = false;
  if (!target) {
    state.noteDraft = "";
    return;
  }
  if (target.kind === "node") {
    state.noteDraft = target.node.note_md || "";
    return;
  }
  state.noteDraft = "";
  fetch(`/api/notes/highlight/${target.id}`)
    .then((res) => res.json())
    .then((data) => {
      if (state.noteLoadedKey !== key) return; // target changed before the fetch landed
      state.noteDraft = (data.note && data.note.md) || "";
      renderNotePanel();
    })
    .catch(console.error);
}

// Fetch every note on the current PDF for the "All notes" block. Cached per document;
// `force` refetches after a save so the list stays current.
async function fetchDocNotes({ force = false } = {}) {
  const docId = state.currentDocId;
  if (!docId) {
    state.docNotes = [];
    state.docNotesDocId = null;
    return;
  }
  if (!force && state.docNotesDocId === docId) return;
  state.docNotesLoading = true;
  renderNotePanel();
  try {
    const res = await fetch(`/api/documents/${docId}/notes`);
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || data.error || "Load failed");
    if (state.currentDocId !== docId) return; // document changed mid-flight
    state.docNotes = data.notes || [];
    state.docNotesDocId = docId;
  } catch (err) {
    console.error(err);
    state.docNotes = [];
    state.docNotesDocId = null;
  } finally {
    state.docNotesLoading = false;
    renderNotePanel();
  }
}

// Open a note from the "All notes" block: jump the PDF viewer to the highlight it
// anchors to (a node note uses the node's source highlight), and open that note.
function jumpToDocNote(item) {
  if (!item) return;
  const hl = item.highlight_id ? highlightById(item.highlight_id) : null;
  // Open the note itself in the side panel.
  if (item.kind === "highlight" && hl) {
    openHighlightNote(hl);
  } else if (item.node_id && state.nodeById.has(item.node_id)) {
    selectNode(item.node_id); // also reveals the node's source highlight
    revealNotes();
  }
  // Jump the PDF viewer to where the note was taken. Open the pane first if needed,
  // then defer one frame so the just-shown pane has laid out before we measure.
  if (hl) {
    if (!state.paneOpen.pdf) setPaneOpen("pdf", true);
    requestAnimationFrame(() => scrollToHighlight(hl));
  }
}

// Collapsible "All notes" block listing every note on the current PDF. Each row is a
// button that jumps the viewer to where that note was taken.
function renderDocNotesBlock() {
  if (!state.currentDocId) return null;
  const details = document.createElement("details");
  details.className = "doc-notes";
  details.open = state.docNotesOpen;
  if (state.docNotesOpen && state.docNotesDocId !== state.currentDocId && !state.docNotesLoading) {
    fetchDocNotes();
  }

  const summary = document.createElement("summary");
  summary.className = "doc-notes-summary";
  const count = state.docNotesDocId === state.currentDocId ? state.docNotes.length : null;
  summary.textContent = count === null ? "All notes" : `All notes (${count})`;
  details.appendChild(summary);

  details.addEventListener("toggle", () => {
    if (details.open === state.docNotesOpen) return;
    state.docNotesOpen = details.open;
    try {
      localStorage.setItem("docNotesOpen", details.open ? "1" : "0");
    } catch {}
    if (details.open) fetchDocNotes();
  });

  const body = document.createElement("div");
  body.className = "doc-notes-body";
  if (state.docNotesLoading && state.docNotesDocId !== state.currentDocId) {
    body.innerHTML = '<div class="soft-label">Loading…</div>';
  } else if (!state.docNotes.length) {
    body.innerHTML = '<div class="soft-label">Nothing marked on this PDF yet</div>';
  } else {
    for (const item of state.docNotes) {
      const row = document.createElement("article");
      row.className = "doc-note-item";
      if (!item.has_note) row.classList.add("doc-note-item-bare");
      const button = document.createElement("button");
      button.type = "button";
      button.className = "doc-note-title";
      const badge = document.createElement("span");
      badge.className = `doc-note-kind doc-note-kind-${item.kind}`;
      badge.textContent = item.page != null ? `p${item.page + 1}` : item.kind === "node" ? "Q" : "HL";
      if (item.color) badge.style.setProperty("--hl-color", item.color);
      button.appendChild(badge);
      const label = document.createElement("span");
      label.className = "doc-note-label";
      // For a bare highlight the quote itself is the interesting bit; for a note the
      // title plus the note body carry it.
      label.textContent = item.title || (item.kind === "node" ? "Node" : "Highlight");
      button.appendChild(label);
      // A dot marks rows that have a written note; the note body itself shows when the
      // row is clicked, so the list stays compact.
      if (item.has_note) {
        const dot = document.createElement("span");
        dot.className = "doc-note-dot";
        dot.title = "Has a note";
        button.appendChild(dot);
      }
      if (!item.highlight_id) button.classList.add("doc-note-no-anchor");
      button.addEventListener("click", () => jumpToDocNote(item));
      row.appendChild(button);
      body.appendChild(row);
    }
  }
  details.appendChild(body);
  return details;
}

function renderNotePanel() {
  ensureNoteDraft();
  const target = currentNoteTarget();
  const disabled = !target;
  const isHighlight = Boolean(target && target.kind === "highlight");
  els.noteEditor.disabled = disabled || state.noteSaving;
  els.noteEditBtn.disabled = disabled || state.noteSaving;
  els.noteSaveBtn.disabled = disabled || state.noteSaving || !state.noteEditing;
  els.noteEditBtn.hidden = disabled || state.noteEditing;
  els.noteSaveBtn.hidden = disabled || !state.noteEditing;
  const label = isHighlight ? "Highlight notes" : "Node notes";
  els.noteStatus.textContent = disabled
    ? "say something"
    : state.noteSaving
      ? "Saving"
      : state.noteDirty
        ? `${label} unsaved`
        : state.noteEditing
          ? "Editing notes"
          : "";
  if (els.noteEditor.value !== state.noteDraft) {
    els.noteEditor.value = state.noteDraft;
  }
  els.noteEditor.hidden = !state.noteEditing;
  els.noteRendered.hidden = state.noteEditing;

  // The "All notes" list sits above the toolbar, in its own host, so it stays
  // put while the note body below scrolls.
  const docNotes = renderDocNotesBlock();
  els.docNotesHost.replaceChildren();
  els.docNotesHost.hidden = !docNotes;
  if (docNotes) els.docNotesHost.appendChild(docNotes);

  const rendered = document.createElement("div");
  rendered.className = "note-preview-section";
  if (isHighlight) {
    const quote = document.createElement("blockquote");
    quote.className = "note-highlight-quote";
    quote.textContent = target.hl.quote || "(highlight)";
    rendered.appendChild(quote);
  }
  const noteText = state.noteDraft.trim();
  if (noteText) {
    rendered.appendChild(renderMarkdown(noteText));
  } else {
    const empty = document.createElement("div");
    empty.className = "conversation-empty";
    empty.textContent = disabled
      ? "say something"
      : isHighlight
        ? "No note yet — click ✎ to add one"
        : "say something";
    rendered.appendChild(empty);
  }
  els.noteRendered.replaceChildren(rendered);
}

function renderConversation() {
  const node = selectedNode();
  const disabled = !node;
  els.renameBtn.disabled = disabled;
  els.deleteBtn.disabled = disabled;
  els.exportBtn.disabled = disabled;

  if (!node) {
    els.detailTitle.textContent = "say something";
    els.detailMeta.replaceChildren();
    const empty = document.createElement("div");
    empty.className = "conversation-empty";
    empty.textContent = "say something";
    els.conversationList.replaceChildren(empty);
    return;
  }

  els.detailTitle.textContent = node.title || "Node";

  const meta = [
    statusText(node.status),
    `${formatTokens(node.total_tokens)} tokens`,
    `${node.tools_count || 0} tools`,
    node.completed_at || node.created_at || "",
  ].filter(Boolean);
  const metaEls = meta.map((item) => {
    const span = document.createElement("span");
    span.className = "meta-pill";
    span.textContent = item;
    return span;
  });

  if (node.backend) {
    const backendPill = document.createElement("span");
    backendPill.className = `meta-pill backend-${node.backend}`;
    const backendLabels = { claude: "Claude", codex: "Codex", local: "Local" };
    backendPill.textContent = backendLabels[node.backend] || node.backend;
    metaEls.push(backendPill);
  }

  els.detailMeta.replaceChildren(...metaEls);

  const bubbles = [];
  for (const item of selectedConversationPath()) {
    const userBubble = makeBubble("user", item.prompt, item.created_at || "", [], false, item.attachments || [], item.workspace_refs || []);
    userBubble.dataset.nodeId = item.id; // anchor for jumping to where this node's question started
    bubbles.push(userBubble);
    const active = isNodeActive(item);
    const agentText = item.answer || item.error || (active ? "Working…" : item.status === "done" ? "" : statusText(item.status));
    bubbles.push(makeBubble("agent", agentText, item.completed_at || item.updated_at || "", toolCallsForNode(item), active, [], [], item));
  }
  els.conversationList.replaceChildren(...bubbles);
  if (state.scrollConversationToNode) {
    const target = els.conversationList.querySelector(`[data-node-id="${state.scrollConversationToNode}"]`);
    if (target) target.scrollIntoView({ behavior: "smooth", block: "start" });
    state.scrollConversationToNode = null;
    state.scrollConversationToLatest = false; // an explicit node jump overrides the scroll-to-bottom
  } else if (state.scrollConversationToLatest) {
    els.conversationList.scrollTop = els.conversationList.scrollHeight;
    state.scrollConversationToLatest = false;
  }
}

// Show whether the next question starts a new tree (root) or continues an
// existing node, and offer a one-click break-out to a fresh thread.
function renderThreadTarget() {
  if (!els.threadTarget) return;
  els.threadTarget.replaceChildren();
  const parent = state.parentId ? state.nodeById.get(state.parentId) : null;

  if (!parent) {
    const label = document.createElement("span");
    label.className = "thread-chip thread-chip-root";
    label.textContent = "🌱 New thread";
    label.title = "Your next question will start a separate tree for this PDF";
    els.threadTarget.appendChild(label);
    return;
  }

  const chip = document.createElement("span");
  chip.className = "thread-chip thread-chip-continue";
  const arrow = document.createElement("span");
  arrow.className = "thread-chip-arrow";
  arrow.textContent = "↳";
  const text = document.createElement("span");
  text.className = "thread-chip-text";
  text.textContent = compact(parent.title || parent.prompt || "question", 48);
  text.title = parent.prompt || parent.title || "";
  chip.append(arrow, document.createTextNode(" Continuing: "), text);

  const newThread = document.createElement("button");
  newThread.type = "button";
  newThread.className = "thread-new-btn";
  newThread.textContent = "+ New tree";
  newThread.title = "Ask an unrelated question as a separate tree instead";
  newThread.addEventListener("click", () => {
    state.parentId = null;
    state.selectedId = null;
    state.newThread = true;
    render();
    els.promptInput.focus();
  });

  els.threadTarget.append(chip, newThread);
}

function renderComposer() {
  renderThreadTarget();
  els.selectedFiles.replaceChildren();
  const sel = state.pendingSelection;
  if (sel && sel.quote) {
    const cite = document.createElement("div");
    cite.className = "pending-quote";
    const label = document.createElement("span");
    label.className = "pending-quote-label";
    label.textContent = `Source · p.${(sel.page || 0) + 1}`;
    const text = document.createElement("span");
    text.className = "pending-quote-text";
    text.textContent = compact(sel.quote, 160);
    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "pending-quote-remove";
    remove.textContent = "×";
    remove.title = "Remove citation";
    remove.addEventListener("click", () => {
      state.pendingSelection = null;
      renderComposer();
    });
    cite.append(label, text, remove);
    els.selectedFiles.appendChild(cite);
  }
  els.sendBtn.disabled = state.sending;
}

function workspaceIcon(file) {
  if (file.kind === "markdown") return "MD";
  if (file.kind === "pdf") return "PDF";
  if (file.kind === "text") return "TXT";
  return "FILE";
}

function compactFileIcon(file) {
  const kind = file.kind || fileKindForName(file.original_name || file.name);
  if (kind === "markdown") return "M";
  if (kind === "pdf") return "P";
  if (kind === "text") return "T";
  return "F";
}

function makeCompactFileChip(file, removable = false, onRemove = null) {
  const chip = document.createElement("span");
  chip.className = "file-chip compact-file-chip";
  chip.title = file.name || file.original_name || "";
  const icon = document.createElement("span");
  icon.className = "file-icon";
  icon.textContent = compactFileIcon(file);
  const name = document.createElement("span");
  name.textContent = compactFileName(file.name || file.original_name || "");
  chip.append(icon, name);
  if (removable) {
    const remove = document.createElement("button");
    remove.type = "button";
    remove.textContent = "×";
    remove.addEventListener("click", onRemove);
    chip.appendChild(remove);
  }
  return chip;
}

function renderWorkspaceFiles() {
  if (!els.workspaceFileList) return;
  if (state.workspaceLoading) {
    const loading = document.createElement("div");
    loading.className = "soft-label";
    loading.textContent = "Loading Workspace";
    els.workspaceFileList.replaceChildren(loading);
    return;
  }
  if (state.workspaceError) {
    const error = document.createElement("div");
    error.className = "soft-label error-label";
    error.textContent = state.workspaceError;
    els.workspaceFileList.replaceChildren(error);
    return;
  }
  if (!state.workspaceFiles.length) {
    const empty = document.createElement("div");
    empty.className = "soft-label";
    empty.textContent = "No Workspace files yet";
    els.workspaceFileList.replaceChildren(empty);
    return;
  }

  const rows = state.workspaceFiles.map((file) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "workspace-file-row";
    button.draggable = true;
    const icon = document.createElement("span");
    icon.className = `workspace-file-icon kind-${file.kind || "file"}`;
    icon.textContent = workspaceIcon(file);
    const main = document.createElement("span");
    main.className = "workspace-file-main";
    const name = document.createElement("span");
    name.className = "workspace-file-name";
    name.textContent = file.name;
    const sub = document.createElement("span");
    sub.className = "workspace-file-sub";
    sub.textContent = [
      file.source_title ? `from ${compact(file.source_title, 22)}` : "",
      file.dir || "workspace",
      formatBytes(file.size),
      file.modified_at || "",
    ].filter(Boolean).join(" · ");
    main.append(name, sub);
    button.append(icon, main);
    button.addEventListener("dragstart", (event) => {
      const reference = workspaceRefFromFile(file);
      event.dataTransfer.effectAllowed = "copy";
      event.dataTransfer.setData("application/x-workspace-ref", JSON.stringify(reference));
      event.dataTransfer.setData("text/plain", file.name);
      event.dataTransfer.setData("text/uri-list", file.absolute_path || file.path);
    });
    button.addEventListener("click", () => {
      openWorkspaceFile(file).catch((err) => window.alert(err.message));
    });
    return button;
  });
  els.workspaceFileList.replaceChildren(...rows);
}

function renderWorkspacePreviewShell(file) {
  els.workspacePreview.hidden = false;
  els.workspacePreviewTitle.textContent = file.name;
  els.workspacePreviewMeta.textContent = [file.path, formatBytes(file.size), file.mime || ""].filter(Boolean).join(" · ");
  els.workspaceOpenBtn.href = workspaceFileUrl(file);
  els.workspaceDownloadBtn.href = workspaceFileUrl(file, true);
  const loading = document.createElement("div");
  loading.className = "workspace-preview-loading";
  loading.textContent = "Loading";
  els.workspacePreviewBody.replaceChildren(loading);
}

async function openWorkspaceFile(file) {
  renderWorkspacePreviewShell(file);

  if (file.kind === "markdown" || file.kind === "text") {
    const res = await fetch(workspaceContentUrl(file));
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "Failed to read file");
    const body = document.createElement("div");
    if (file.kind === "markdown") {
      body.className = "workspace-markdown-preview";
      body.appendChild(renderMarkdown(data.content || ""));
    } else {
      const pre = document.createElement("pre");
      pre.className = "workspace-text-preview";
      pre.textContent = data.content || "";
      body.appendChild(pre);
    }
    if (data.truncated) {
      const notice = document.createElement("div");
      notice.className = "preview-notice";
      notice.textContent = "Large file — showing only the first portion";
      body.appendChild(notice);
    }
    els.workspacePreviewBody.replaceChildren(body);
    return;
  }

  if (file.kind === "pdf") {
    const frame = document.createElement("iframe");
    frame.className = "workspace-pdf-preview";
    frame.src = workspaceFileUrl(file);
    frame.title = file.name;
    els.workspacePreviewBody.replaceChildren(frame);
    return;
  }

  const fallback = document.createElement("div");
  fallback.className = "workspace-file-fallback";
  fallback.textContent = "This file type can't be previewed inline — open it in a new window or download it.";
  els.workspacePreviewBody.replaceChildren(fallback);
}

async function fetchWorkspaceFiles() {
  if (!els.workspaceFileList) return;
  const selectedId = state.selectedId;
  if (!selectedId) {
    state.workspaceFiles = [];
    state.workspaceLoading = false;
    state.workspaceError = "";
    renderWorkspaceFiles();
    return;
  }
  state.workspaceLoading = true;
  state.workspaceError = "";
  renderWorkspaceFiles();
  try {
    const res = await fetch(`/api/workspace/files?node_id=${encodeURIComponent(selectedId)}`);
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "Failed to load Workspace");
    if (selectedId !== state.selectedId) return;
    state.workspaceFiles = data.files || [];
  } catch (err) {
    state.workspaceError = err.message;
  } finally {
    state.workspaceLoading = false;
    renderWorkspaceFiles();
  }
}

function handlePromptDragOver(event) {
  const types = Array.from(event.dataTransfer.types || []);
  if (!types.includes("text/plain") && !types.includes("Files")) return;
  event.preventDefault();
  event.dataTransfer.dropEffect = "copy";
  els.promptInput.classList.add("drop-target");
}

function handlePromptDrop(event) {
  els.promptInput.classList.remove("drop-target");
  // Handle external file drops from OS
  if (event.dataTransfer.files && event.dataTransfer.files.length > 0) {
    event.preventDefault();
    event.stopPropagation();
    _dropOverlayCounter = 0;
    hideDropOverlay();
    uploadDroppedFiles(event.dataTransfer.files);
    return;
  }
  // Handle workspace ref drops
  const rawRef = event.dataTransfer.getData("application/x-workspace-ref");
  if (!rawRef) return;
  event.preventDefault();
  event.stopPropagation();
  try {
    const ref = JSON.parse(rawRef);
    if (!ref.path || state.workspaceRefs.some((item) => item.path === ref.path)) return;
    state.workspaceRefs.push(ref);
    renderComposer();
  } catch (err) {
    window.alert(err.message);
  }
}

/* ── Conversation pane drop zone for external files ── */
let _dropOverlayCounter = 0;

function showDropOverlay() {
  let overlay = els.conversationPane.querySelector(".drop-overlay");
  if (!overlay) {
    overlay = document.createElement("div");
    overlay.className = "drop-overlay";
    overlay.innerHTML = '<div class="drop-overlay-label">Drop to upload files</div>';
    els.conversationPane.appendChild(overlay);
  }
  overlay.hidden = false;
}

function hideDropOverlay() {
  const overlay = els.conversationPane.querySelector(".drop-overlay");
  if (overlay) overlay.hidden = true;
}

function handlePaneDragEnter(event) {
  const types = Array.from(event.dataTransfer.types || []);
  if (!types.includes("Files")) return;
  event.preventDefault();
  _dropOverlayCounter++;
  if (_dropOverlayCounter === 1) showDropOverlay();
}

function handlePaneDragOver(event) {
  const types = Array.from(event.dataTransfer.types || []);
  if (!types.includes("Files")) return;
  event.preventDefault();
  event.dataTransfer.dropEffect = "copy";
}

function handlePaneDragLeave(event) {
  _dropOverlayCounter--;
  if (_dropOverlayCounter <= 0) {
    _dropOverlayCounter = 0;
    hideDropOverlay();
  }
}

function handlePaneDrop(event) {
  _dropOverlayCounter = 0;
  hideDropOverlay();
  if (!event.dataTransfer.files || event.dataTransfer.files.length === 0) return;
  event.preventDefault();
  uploadDroppedFiles(event.dataTransfer.files);
}

async function uploadDroppedFiles(fileList) {
  const files = [...fileList];
  if (!files.length) return;
  const form = new FormData();
  for (const file of files) form.append("files", file);
  if (state.currentWorkspaceId) form.append("workspace_id", state.currentWorkspaceId);
  try {
    const res = await fetch("/api/upload", { method: "POST", body: form });
    const data = await res.json();
    if (!res.ok) {
      window.alert(data.error || "Upload failed");
      return;
    }
    for (const file of data.files || []) state.fileIds.add(file.id);
    await fetchTree();
    renderComposer();
  } catch (err) {
    window.alert(err.message);
  }
}

function renderDirectionControls() {
  for (const button of els.directionBtns) {
    button.classList.toggle("active", button.dataset.direction === state.treeDirection);
  }
}

function renderBackendControls() {
  for (const button of els.backendBtns) {
    button.classList.toggle("active", button.dataset.backend === state.selectedBackend);
  }
  renderBridgeStatus();
}

function renderWebSearchControls() {
  const current = state.enableWebSearch ? "on" : "off";
  for (const button of els.webSearchBtns) {
    button.classList.toggle("active", button.dataset.webSearch === current);
  }
}

// ── Local Claude Code bridge ────────────────────────────────────────────
// The "local" backend is answered in the browser: we POST the server-built prompt to a small
// helper on the user's machine (see bridge/server.py), which shells out to their local `claude`.
// The API key never leaves the user's machine. Events come back shaped like the app's own event
// stream and are written onto the node via /api/nodes/{id}/bridge-events.
let BRIDGE_URL = "http://127.0.0.1:8767";
(async () => {
  try {
    const cfg = await fetch("/static/bridge-config.json").then((r) => r.json());
    if (cfg && cfg.port) BRIDGE_URL = `http://127.0.0.1:${cfg.port}`;
  } catch {}
})();

function _rebuildCustomModelOptions() {
  const sel = els.localModelSelect;
  if (!sel) return;
  for (const opt of Array.from(sel.options)) {
    if (opt.dataset.custom) opt.remove();
  }
  for (const name of state.customModels) {
    const opt = document.createElement("option");
    opt.value = name;
    opt.textContent = name;
    opt.dataset.custom = "true";
    sel.appendChild(opt);
  }
}

function _saveCustomModels() {
  localStorage.setItem("customModels", JSON.stringify(state.customModels));
}

function _isCustomModel(name) {
  return name && state.customModels.includes(name);
}

function renderBridgeStatus() {
  const btn = els.bridgeStatusBtn;
  if (!btn) return;
  const isLocal = state.selectedBackend === "local";
  btn.hidden = !isLocal;
  if (els.localModelGroup) {
    els.localModelGroup.hidden = !isLocal;
    if (isLocal && els.localModelSelect) {
      _rebuildCustomModelOptions();
      els.localModelSelect.value = state.localModel;
      if (els.localModelRemoveBtn) {
        els.localModelRemoveBtn.hidden = !_isCustomModel(state.localModel);
      }
    }
  }
  if (!isLocal) return;
  const connected = state.bridgeConnected === true;
  btn.textContent = connected ? "Local Claude · Connected" : "Local Claude · Disconnected";
  btn.classList.toggle("connected", connected);
  btn.classList.toggle("disconnected", !connected);
}

async function checkBridgeHealth() {
  try {
    // Desktop app: the server itself runs `claude`, so ask it instead of the localhost bridge.
    const url = state.desktopMode ? "/api/local-claude/status" : `${BRIDGE_URL}/health`;
    const res = await fetch(url, { method: "GET" });
    const data = await res.json();
    state.bridgeConnected = !!data.ok && data.project === "readpaper";
  } catch {
    state.bridgeConnected = false;
  }
  renderBridgeStatus();
  return state.bridgeConnected;
}

function openBridgeModal() {
  if (els.bridgeModal) {
    els.bridgeModal.hidden = false;
    els.bridgeModal.style.display = "flex";
  }
}

function closeBridgeModal() {
  if (els.bridgeModal) {
    els.bridgeModal.style.display = "";
    els.bridgeModal.hidden = true;
  }
}

// Post the accumulated events onto the node through the normal lifecycle. `status` is
// "running" (interim) or "done"/"failed" (terminal). The server derives answer/tokens/tools.
async function flushBridgeEvents(nodeId, events, status, error) {
  const body = { events, status };
  if (error) body.error = error;
  try {
    await fetch(`/api/nodes/${nodeId}/bridge-events`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
  } catch (err) {
    console.error("bridge-events flush failed", err);
  }
}

// Drive one local-backend answer: stream from the bridge, flush events to the server, finalize.
async function runViaBridge(nodeId, prompt, model) {
  // Fetch the source PDF from the app server (using the session cookie) and include it in the
  // bridge request as base64 so the local claude process finds the file in its working directory.
  const files = [];
  if (state.currentDocId) {
    try {
      const doc = state.documents.find((d) => d.id === state.currentDocId);
      const r = await fetch(`/api/documents/${state.currentDocId}/file`);
      if (r.ok) {
        const blob = await r.blob();
        const base64 = await new Promise((resolve, reject) => {
          const reader = new FileReader();
          reader.onload = () => resolve(reader.result.split(",")[1]);
          reader.onerror = reject;
          reader.readAsDataURL(blob);
        });
        files.push({ name: doc?.original_name || "paper.pdf", data: base64 });
      }
    } catch {
      // Non-fatal: proceed without the file; the prompt still has any selected quote.
    }
  }

  let resp;
  try {
    const body = { prompt };
    if (model) body.model = model;
    if (files.length) body.files = files;
    const headers = { "Content-Type": "application/json" };
    // Optional shared secret: when the local bridge is started with READPAPER_BRIDGE_TOKEN,
    // set the same value in localStorage("bridgeToken") so the request is authorized.
    const bridgeToken = localStorage.getItem("bridgeToken");
    if (bridgeToken) headers["X-Bridge-Token"] = bridgeToken;
    resp = await fetch(`${BRIDGE_URL}/run`, {
      method: "POST",
      headers,
      body: JSON.stringify(body),
    });
  } catch {
    state.bridgeConnected = false;
    renderBridgeStatus();
    await flushBridgeEvents(nodeId, [], "failed", "无法连接本地 Claude 桥。请先运行 bridge/install.sh 启用。");
    await fetchTree();
    openBridgeModal();
    return;
  }
  if (!resp.ok || !resp.body) {
    await flushBridgeEvents(nodeId, [], "failed", `本地桥返回错误 (HTTP ${resp.status})`);
    await fetchTree();
    return;
  }
  state.bridgeConnected = true;
  renderBridgeStatus();

  const events = [];
  let bridgeError = null;
  let lastFlush = 0;
  const reader = resp.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let nl;
      while ((nl = buffer.indexOf("\n")) >= 0) {
        const line = buffer.slice(0, nl).trim();
        buffer = buffer.slice(nl + 1);
        if (!line) continue;
        let obj;
        try { obj = JSON.parse(line); } catch { continue; }
        if (obj.bridge === "done") continue;
        if (obj.bridge === "error") { bridgeError = obj.message || "bridge error"; continue; }
        events.push(obj);
        const now = Date.now();
        if (now - lastFlush > 1000) {
          lastFlush = now;
          flushBridgeEvents(nodeId, events, "running"); // fire-and-forget; poll surfaces it
        }
      }
    }
  } catch (err) {
    bridgeError = bridgeError || String(err && err.message || err);
  }

  if (bridgeError) {
    await flushBridgeEvents(nodeId, events, "failed", bridgeError);
  } else {
    await flushBridgeEvents(nodeId, events, "done"); // server downgrades to failed if no answer
  }
  await fetchTree();
}

async function sendPrompt(event) {
  event.preventDefault();
  const prompt = els.promptInput.value.trim();
  if (!prompt || state.sending) return;
  if (!state.currentDocId) {
    window.alert("Please upload and select a PDF first");
    return;
  }
  state.sending = true;
  renderComposer();
  try {
    // If an unsaved selection is cited, persist it as a highlight first so we can link it to the question node.
    let highlightId = state.pendingSelection ? state.pendingSelection.highlightId || null : null;
    if (state.pendingSelection && !highlightId) {
      highlightId = await persistHighlight(state.pendingSelection);
    }

    const res = await fetch("/api/ask", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        parent_id: state.parentId,
        prompt,
        backend: state.selectedBackend,
        enable_web_search: state.enableWebSearch,
        document_id: state.currentDocId,
        source_highlight_id: highlightId,
        // Desktop mode runs the local Claude Code server-side and needs the model up front.
        ...(state.desktopMode && state.selectedBackend === "local" && state.localModel
          ? { model: state.localModel }
          : {}),
      }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || data.error || "Send failed");
    state.selectedId = data.node.id;
    state.parentId = data.node.id;
    state.newThread = false; // the new node is now the active selection
    state.pendingSelection = null;
    els.promptInput.value = "";
    state.scrollConversationToLatest = true;
    await Promise.all([fetchTree(), fetchHighlights()]);
    focusDefault();
    if (state.selectedBackend === "local" && !state.desktopMode) {
      // Browser-driven: the server returned the built prompt but ran no worker. Drive the local
      // Claude Code bridge in the background; it writes results back onto the node. The composer
      // frees up immediately and the 2.5s poll surfaces live progress.
      runViaBridge(data.node.id, data.prompt, state.localModel || null).catch((err) => console.error(err));
    }
  } catch (err) {
    window.alert(err.message);
  } finally {
    state.sending = false;
    renderComposer();
  }
}

async function saveNote() {
  const target = currentNoteTarget();
  if (!target || state.noteSaving) return;
  state.noteSaving = true;
  renderNotePanel();
  try {
    const res = await fetch(`/api/notes/${target.kind}/${target.id}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ md: els.noteEditor.value }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || data.error || "Save failed");
    const savedMd = (data.note && data.note.md) || "";
    state.noteDirty = false;
    state.noteEditing = false;
    state.noteDraft = savedMd;
    state.noteLoadedKey = noteTargetKey(target);
    if (target.kind === "node") {
      state.noteDraftNodeId = target.id;
      const node = state.nodeById.get(target.id);
      if (node) node.note_md = savedMd; // keep the tree's note indicator in sync
      await fetchTree();
    } else {
      target.hl.has_note = Boolean(savedMd);
      drawHighlightsForPage(target.hl.page);
    }
    // Keep the "All notes" block current after an edit/add/remove.
    if (state.docNotesDocId === state.currentDocId) fetchDocNotes({ force: true });
  } catch (err) {
    window.alert(err.message);
  } finally {
    state.noteSaving = false;
    renderNotePanel();
  }
}

// Open a highlight's note in the notes pane (used by click + the highlight menu).
function openHighlightNote(hl) {
  if (!hl) return;
  state.noteHighlightId = hl.id;
  state.activeHighlightId = hl.id;
  revealNotes();
  drawHighlightsForPage(hl.page);
}

function cleanMarkdown(value) {
  return String(value || "")
    .replace(/[ \t]+\n/g, "\n")
    .replace(/\n{3,}/g, "\n\n")
    .trim();
}

function markdownChildren(node) {
  return Array.from(node.childNodes || []).map((child) => markdownFromNode(child)).join("");
}

function markdownFromNode(node) {
  if (node.nodeType === Node.TEXT_NODE) return node.textContent || "";
  if (node.nodeType === Node.DOCUMENT_FRAGMENT_NODE) return markdownChildren(node);
  if (node.nodeType !== Node.ELEMENT_NODE) return "";

  const el = node;
  const tag = el.tagName.toLowerCase();
  if (el.classList.contains("bubble-label") || el.classList.contains("bubble-meta")) return "";
  if (tag === "br") return "\n";
  if (tag === "hr") return "\n---\n";
  if (tag === "strong" || tag === "b") return `**${markdownChildren(el).trim()}**`;
  if (tag === "em" || tag === "i") return `*${markdownChildren(el).trim()}*`;
  if (tag === "code" && el.parentElement && el.parentElement.tagName.toLowerCase() !== "pre") {
    return `\`${el.textContent || ""}\``;
  }
  if (tag === "a") {
    const label = markdownChildren(el).trim() || el.textContent || "";
    const href = el.getAttribute("href") || "";
    return href ? `[${label}](${href})` : label;
  }
  if (tag === "pre") {
    const code = el.querySelector("code");
    const language = code && code.dataset.language ? code.dataset.language : "";
    const text = code ? code.textContent || "" : el.textContent || "";
    return code ? `\n\`\`\`${language}\n${text.replace(/\n$/, "")}\n\`\`\`\n` : `\n${text}\n`;
  }
  if (/^h[1-6]$/.test(tag)) {
    const level = Number(tag.slice(1));
    return `\n${"#".repeat(level)} ${markdownChildren(el).trim()}\n`;
  }
  if (tag === "p") return `\n${markdownChildren(el).trim()}\n`;
  if (tag === "blockquote") {
    const body = cleanMarkdown(markdownChildren(el));
    return `\n${body.split("\n").map((line) => `> ${line}`).join("\n")}\n`;
  }
  if (tag === "ul" || tag === "ol") {
    const items = Array.from(el.children).filter((child) => child.tagName.toLowerCase() === "li");
    return `\n${items.map((item, index) => {
      const marker = tag === "ol" ? `${index + 1}.` : "-";
      const body = cleanMarkdown(markdownChildren(item)).replace(/\n/g, "\n  ");
      return `${marker} ${body}`;
    }).join("\n")}\n`;
  }
  if (tag === "li") return markdownChildren(el);
  if (tag === "table") return tableToMarkdown(el);
  return markdownChildren(el);
}

function tableToMarkdown(table) {
  const rows = Array.from(table.querySelectorAll("tr")).filter((tr) => tr.cells && tr.cells.length);
  if (!rows.length) return "";

  const cellMarkdown = (cell) =>
    cleanMarkdown(markdownChildren(cell))
      .replace(/\|/g, "\\|")
      .replace(/\s*\n+\s*/g, " ")
      .trim() || " ";

  const rowCells = (tr) => Array.from(tr.cells).map(cellMarkdown);
  const headerCells = rowCells(rows[0]);
  const bodyRows = rows.slice(1).map(rowCells);
  const colCount = Math.max(headerCells.length, ...bodyRows.map((r) => r.length), 1);

  const pad = (cells) => {
    const out = cells.slice();
    while (out.length < colCount) out.push(" ");
    return out;
  };

  const lines = [];
  lines.push(`| ${pad(headerCells).join(" | ")} |`);
  lines.push(`| ${new Array(colCount).fill("---").join(" | ")} |`);
  for (const row of bodyRows) {
    lines.push(`| ${pad(row).join(" | ")} |`);
  }
  return `\n\n${lines.join("\n")}\n\n`;
}

function applyAncestorMarkdown(markdown, range) {
  let result = cleanMarkdown(markdown);
  if (!result) return "";
  let el = range.commonAncestorContainer.nodeType === Node.ELEMENT_NODE
    ? range.commonAncestorContainer
    : range.commonAncestorContainer.parentElement;
  while (el && el !== els.conversationList) {
    const tag = el.tagName.toLowerCase();
    if ((tag === "strong" || tag === "b") && !/^\*\*[\s\S]+\*\*$/.test(result)) {
      result = `**${result}**`;
    } else if ((tag === "em" || tag === "i") && !/^\*[\s\S]+\*$/.test(result)) {
      result = `*${result}*`;
    } else if (tag === "code" && el.parentElement && el.parentElement.tagName.toLowerCase() === "pre") {
      const language = el.dataset.language || "";
      result = `\`\`\`${language}\n${result}\n\`\`\``;
    } else if (tag === "code" && !/^`[\s\S]+`$/.test(result)) {
      result = `\`${result}\``;
    } else if (tag === "a" && !/^\[[\s\S]+\]\([^)]+\)$/.test(result)) {
      const href = el.getAttribute("href") || "";
      if (href) result = `[${result}](${href})`;
    } else if (/^h[1-6]$/.test(tag) && !/^#{1,6}\s/.test(result)) {
      result = `${"#".repeat(Number(tag.slice(1)))} ${result}`;
    } else if (tag === "li" && !/^(-|\d+\.)\s/.test(result)) {
      const parent = el.parentElement;
      const ordered = parent && parent.tagName.toLowerCase() === "ol";
      const siblings = parent ? Array.from(parent.children).filter((child) => child.tagName.toLowerCase() === "li") : [];
      const marker = ordered ? `${Math.max(1, siblings.indexOf(el) + 1)}.` : "-";
      result = `${marker} ${result.replace(/\n/g, "\n  ")}`;
    } else if (tag === "blockquote" && !/^>\s/m.test(result)) {
      result = result.split("\n").map((line) => `> ${line}`).join("\n");
    }
    el = el.parentElement;
  }
  return cleanMarkdown(result);
}

function selectedConversationMarkdown() {
  const selection = window.getSelection();
  if (!selection || selection.isCollapsed) return "";
  const anchor = selection.anchorNode && (selection.anchorNode.nodeType === Node.ELEMENT_NODE
    ? selection.anchorNode
    : selection.anchorNode.parentElement);
  const focus = selection.focusNode && (selection.focusNode.nodeType === Node.ELEMENT_NODE
    ? selection.focusNode
    : selection.focusNode.parentElement);
  if (!anchor || !focus) return "";
  if (!els.conversationList.contains(anchor) || !els.conversationList.contains(focus)) return "";
  const parts = [];
  for (let i = 0; i < selection.rangeCount; i += 1) {
    const range = selection.getRangeAt(i);
    const ancestor = range.commonAncestorContainer.nodeType === Node.ELEMENT_NODE
      ? range.commonAncestorContainer
      : range.commonAncestorContainer.parentElement;
    if (!ancestor || !els.conversationList.contains(ancestor)) continue;
    const markdown = applyAncestorMarkdown(markdownFromNode(range.cloneContents()), range);
    if (markdown) parts.push(markdown);
  }
  return cleanMarkdown(parts.join("\n\n")) || selection.toString().trim();
}

function showNoteContextMenu(event, text) {
  state.noteContextText = text;
  const menu = els.noteContextMenu;
  menu.hidden = false;
  const rect = menu.getBoundingClientRect();
  const left = clamp(event.clientX, 8, window.innerWidth - rect.width - 8);
  const top = clamp(event.clientY, 8, window.innerHeight - rect.height - 8);
  menu.style.left = `${left}px`;
  menu.style.top = `${top}px`;
}

function hideNoteContextMenu() {
  state.noteContextText = "";
  els.noteContextMenu.hidden = true;
}

async function appendSelectionToNote() {
  const node = selectedNode();
  const text = state.noteContextText.trim();
  hideNoteContextMenu();
  if (!node || !text) return;
  const res = await fetch(`/api/nodes/${node.id}/note/append`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ text }),
  });
  const data = await res.json();
  if (!res.ok) {
    window.alert(data.detail || data.error || "Append failed");
    return;
  }
  state.noteHighlightId = null; // the conversation selection belongs to the node
  state.noteDirty = false;
  state.noteEditing = false;
  state.noteDraftNodeId = data.node.id;
  state.noteDraft = data.node.note_md || "";
  state.noteLoadedKey = `node:${data.node.id}`;
  revealNotes();
  if (state.docNotesDocId === state.currentDocId) fetchDocNotes({ force: true });
  await fetchTree();
}

async function renameSelected() {
  const node = selectedNode();
  if (!node) return;
  const next = await showInputModal("Rename node", node.title || "");
  if (next == null) return;
  const title = next.trim();
  if (!title || title === node.title) return;
  try {
    const res = await fetch(`/api/nodes/${node.id}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title }),
    });
    if (!res.ok) {
      const data = await res.json().catch(() => ({}));
      throw new Error(data.detail || data.error || "Rename failed");
    }
    await fetchTree({ keepSelection: true });
  } catch (err) {
    window.alert(err.message);
  }
}

async function deleteSelected() {
  const node = selectedNode();
  if (!node) return;
  const children = state.childrenByParent.get(node.id) || [];
  const confirmed = await showConfirmModal(
    children.length
      ? "Delete this node and all nodes after it?"
      : "Delete this node?"
  );
  if (!confirmed) return;
  const fallbackParentId = node.parent_id || null;
  const res = await fetch(`/api/nodes/${node.id}`, { method: "DELETE" });
  const data = await res.json();
  if (!res.ok) {
    window.alert(data.error || "Delete failed");
    return;
  }
  if (fallbackParentId && state.nodeById.has(fallbackParentId)) {
    state.selectedId = fallbackParentId;
    state.parentId = fallbackParentId;
    state.selectedProjectId = rootIdForNode(fallbackParentId) || fallbackParentId;
  } else {
    state.selectedProjectId = "__new__";
    state.selectedId = null;
    state.parentId = null;
    state.newThread = true; // nothing left to fall back to: land in a clean new-thread state
  }
  localStorage.setItem("selectedProjectId", state.selectedProjectId);
  await fetchTree();
  focusDefault();
  // Deleting a node clears the back-link on any highlight it was asked from, so
  // refresh highlights to drop the now-stale "has-node" marker.
  await fetchHighlights();
  await fetchWorkspaceFiles();
}

function rootIdForNode(nodeId) {
  let current = state.nodeById.get(nodeId);
  const seen = new Set();
  while (current && current.parent_id && !seen.has(current.id)) {
    seen.add(current.id);
    const parent = state.nodeById.get(current.parent_id);
    if (!parent) break;
    current = parent;
  }
  return current ? current.id : null;
}

function exportSelected() {
  const node = selectedNode();
  if (!node) return;
  window.location.href = `/api/export/${node.id}`;
}

function maxSidePanelWidth() {
  return Math.max(MIN_SIDE_WIDTH, Math.min(MAX_SIDE_WIDTH, window.innerWidth - 280));
}

function applySidePanelWidth(width) {
  const safeWidth = clamp(Number(width) || DEFAULT_SIDE_WIDTH, MIN_SIDE_WIDTH, maxSidePanelWidth());
  state.sidePanelWidth = safeWidth;
  document.documentElement.style.setProperty("--side-panel-width", `${safeWidth}px`);
  renderMiniMap();
}

function initSidePanelWidth() {
  applySidePanelWidth(Number(localStorage.getItem(SIDE_WIDTH_KEY)) || DEFAULT_SIDE_WIDTH);
}

function startSidePanelResize(event) {
  if (!els.sideResizeHandle) return;
  event.preventDefault();
  state.resizingSidePanel = true;
  document.body.classList.add("resizing-side-panel");
}

function resizeSidePanel(event) {
  if (!state.resizingSidePanel) return;
  // The chat pane is no longer the rightmost pane: when the notes pane is open
  // its handle marks the chat pane's right edge, so measure the width from there
  // rather than from the window edge.
  const rightEdge =
    state.paneOpen.notes && els.notesResizeHandle
      ? els.notesResizeHandle.getBoundingClientRect().left
      : window.innerWidth;
  applySidePanelWidth(rightEdge - event.clientX);
}

function stopSidePanelResize() {
  if (!state.resizingSidePanel) return;
  state.resizingSidePanel = false;
  document.body.classList.remove("resizing-side-panel");
  localStorage.setItem(SIDE_WIDTH_KEY, String(Math.round(state.sidePanelWidth)));
}

function maxNotesPanelWidth() {
  return Math.max(MIN_SIDE_WIDTH, Math.min(MAX_SIDE_WIDTH, window.innerWidth - 280));
}

function applyNotesPanelWidth(width) {
  const safeWidth = clamp(Number(width) || DEFAULT_NOTES_WIDTH, MIN_SIDE_WIDTH, maxNotesPanelWidth());
  state.notesPanelWidth = safeWidth;
  document.documentElement.style.setProperty("--notes-panel-width", `${safeWidth}px`);
  renderMiniMap();
}

function initNotesPanelWidth() {
  applyNotesPanelWidth(Number(localStorage.getItem(NOTES_WIDTH_KEY)) || DEFAULT_NOTES_WIDTH);
}

function startNotesPanelResize(event) {
  if (!els.notesResizeHandle) return;
  event.preventDefault();
  state.resizingNotesPanel = true;
  document.body.classList.add("resizing-side-panel");
}

function resizeNotesPanel(event) {
  if (!state.resizingNotesPanel) return;
  // Notes is the rightmost pane, so its width runs from the pointer to the window edge.
  applyNotesPanelWidth(window.innerWidth - event.clientX);
}

function stopNotesPanelResize() {
  if (!state.resizingNotesPanel) return;
  state.resizingNotesPanel = false;
  document.body.classList.remove("resizing-side-panel");
  localStorage.setItem(NOTES_WIDTH_KEY, String(Math.round(state.notesPanelWidth)));
}

function pollIfNeeded() {
  const active = state.allNodes.some((node) => node.status === "running" || node.status === "queued");
  if (active) {
    fetchTree().catch(console.error);
    fetchWorkspaceFiles().catch(console.error);
  }
}

// ══════════════════════════════════════════════════════════════════════
//  PDF rendering + text selection + highlights
// ══════════════════════════════════════════════════════════════════════

const HL_COLORS = ["yellow", "green", "blue", "pink"];
let pdfSelColor = localStorage.getItem("hlColor") || "yellow";

if (window.pdfjsLib) {
  window.pdfjsLib.GlobalWorkerOptions.workerSrc = "/static/vendor/pdfjs/pdf.worker.min.js";
}

const PDF_RENDER_CONCURRENCY = 2;
const PDF_PAGE_CACHE_SIZE = 10;
const PDF_MAX_CANVAS_PIXELS = 4 * 1024 * 1024;
let pdfViewer = null;

function cancelPdfJob(job) {
  job.cancelled = true;
  if (job.task) job.task.cancel();
}

function disposePdfViewer() {
  clearTimeout(pdfZoomRenderTimer);
  pdfZoomRenderTimer = null;
  const viewer = pdfViewer;
  pdfViewer = null;
  state.pdfDoc = null;
  if (!viewer) return;
  viewer.nearObserver?.disconnect();
  viewer.visibleObserver?.disconnect();
  viewer.thumbObserver?.disconnect();
  for (const job of viewer.jobs.values()) cancelPdfJob(job);
  for (const entry of viewer.pages) {
    releasePdfPage(entry);
    for (const canvas of entry.thumb?.querySelectorAll("canvas") || []) {
      canvas.width = 0;
      canvas.height = 0;
    }
  }
  els.pdfMinimap?.replaceChildren();
  viewer.loadingTask.destroy().catch((err) => console.error("PDF cleanup failed", err));
}

async function loadPdf() {
  disposePdfViewer();
  state.pdfPageViewports = new Map();
  if (els.pdfPages) {
    els.pdfPages.replaceChildren();
    els.pdfPages.style.setProperty("--pdf-preview-scale", "1");
  }
  const docId = state.currentDocId;
  if (!docId || !window.pdfjsLib) {
    if (els.pdfEmpty) els.pdfEmpty.hidden = Boolean(docId);
    updatePdfPageInfo();
    return;
  }
  if (els.pdfEmpty) els.pdfEmpty.hidden = true;
  const viewer = {
    loadingTask: window.pdfjsLib.getDocument({ url: `/api/documents/${docId}/file` }),
    pages: [], jobs: new Map(), near: new Set(), visible: new Map(),
    thumbNear: new Set(), active: 0, clock: 0, generation: 0,
  };
  pdfViewer = viewer;
  try {
    const pdf = await viewer.loadingTask.promise;
    if (pdfViewer !== viewer) return;
    state.pdfDoc = pdf;
    await renderLoadedPdf(pdf, viewer);
  } catch (err) {
    if (pdfViewer !== viewer) return;
    console.error("PDF failed to load", err);
    const msg = document.createElement("div");
    msg.className = "pdf-error";
    msg.textContent = `PDF failed to load: ${err.message || err}`;
    els.pdfPages.replaceChildren(msg);
  }
}

function setPdfPageSize(entry, viewport) {
  const ratio = state.pdfScale / state.pdfRenderedScale;
  entry.el.style.width = `${viewport.width * ratio}px`;
  entry.el.style.height = `${viewport.height * ratio}px`;
  entry.el.style.setProperty("--scale-factor", String(viewport.scale));
  state.pdfPageViewports.set(entry.index, { width: viewport.width, height: viewport.height });
}

async function renderLoadedPdf(pdf, viewer) {
  const first = await pdf.getPage(1);
  if (pdfViewer !== viewer) return;
  state.pdfRenderedScale = state.pdfScale;
  const viewport = first.getViewport({ scale: state.pdfRenderedScale });
  const frag = document.createDocumentFragment();
  for (let index = 0; index < pdf.numPages; index += 1) {
    const el = document.createElement("div");
    el.className = "pdf-page";
    el.dataset.page = String(index);
    const entry = { index, el, scale: 0, used: 0, page: null, thumb: null };
    viewer.pages.push(entry);
    setPdfPageSize(entry, viewport);
    frag.appendChild(el);
  }
  els.pdfPages.replaceChildren(frag);
  applyPdfLayout();
  updatePdfPageInfo();
  viewer.nearObserver = new IntersectionObserver((entries) => {
    if (pdfViewer !== viewer) return;
    for (const entry of entries) {
      const index = Number(entry.target.dataset.page);
      if (entry.isIntersecting) viewer.near.add(index);
      else viewer.near.delete(index);
    }
    schedulePdfPages(viewer);
  }, { root: els.pdfViewport, rootMargin: "100%" });
  viewer.visibleObserver = new IntersectionObserver((entries) => {
    if (pdfViewer !== viewer) return;
    for (const entry of entries) {
      const index = Number(entry.target.dataset.page);
      if (entry.isIntersecting) viewer.visible.set(index, entry.intersectionRatio);
      else viewer.visible.delete(index);
    }
    updateMinimapActive();
    schedulePdfPages(viewer);
  }, { root: els.pdfViewport, threshold: [0, 0.25, 0.5, 0.75, 1] });
  for (const entry of viewer.pages) {
    viewer.nearObserver.observe(entry.el);
    viewer.visibleObserver.observe(entry.el);
  }
  buildPdfMinimap();
  // Only metadata is read in the background; no distant canvases or text DOM.
  hydratePdfPageSizes(pdf, viewer).catch((err) => {
    if (pdfViewer === viewer) console.error("PDF page dimensions failed to load", err);
  });
}

function capturePdfAnchor(viewer) {
  const entry = viewer.pages[viewer.active];
  if (!entry || !viewer.visible.size) return null;
  const rect = entry.el.getBoundingClientRect();
  return { entry, left: rect.left, top: rect.top };
}

function restorePdfAnchor(anchor) {
  if (!anchor) return;
  const rect = anchor.entry.el.getBoundingClientRect();
  els.pdfViewport.scrollLeft += rect.left - anchor.left;
  els.pdfViewport.scrollTop += rect.top - anchor.top;
}

async function hydratePdfPageSizes(pdf, viewer) {
  for (const entry of viewer.pages) {
    const page = await pdf.getPage(entry.index + 1);
    if (pdfViewer !== viewer) return;
    const viewport = page.getViewport({ scale: state.pdfRenderedScale });
    updatePdfPageSize(viewer, entry, viewport);
    if (entry.index % 20 === 0) await new Promise((resolve) => setTimeout(resolve, 0));
  }
}

function updatePdfPageSize(viewer, entry, viewport) {
  const old = state.pdfPageViewports.get(entry.index);
  if (old.width === viewport.width && old.height === viewport.height) return;
  const anchor = capturePdfAnchor(viewer);
  setPdfPageSize(entry, viewport);
  if (entry.thumb) entry.thumb.style.aspectRatio = `${viewport.width} / ${viewport.height}`;
  if (entry.scale) drawHighlightsForPage(entry.index);
  restorePdfAnchor(anchor);
}

function releasePdfPage(entry) {
  for (const canvas of entry.el.querySelectorAll("canvas")) {
    canvas.width = 0;
    canvas.height = 0;
  }
  entry.el.replaceChildren();
  entry.scale = 0;
  // PDF.js defers cleanup itself if another render is still using this page.
  entry.page?.cleanup();
  entry.page = null;
}

function schedulePdfPages(viewer = pdfViewer) {
  if (!viewer || pdfViewer !== viewer || !state.pdfDoc) return;
  for (const job of viewer.jobs.values()) {
    const wanted = job.thumbnail ? viewer.thumbNear.has(job.index) : viewer.near.has(job.index);
    if (!wanted) cancelPdfJob(job);
  }
  const nearby = [...viewer.near].sort((a, b) =>
    Number(viewer.visible.has(b)) - Number(viewer.visible.has(a)) ||
    Math.abs(a - viewer.active) - Math.abs(b - viewer.active));
  for (const index of nearby) viewer.pages[index].used = ++viewer.clock;
  const cached = viewer.pages.filter((entry) => entry.scale && !viewer.near.has(entry.index))
    .sort((a, b) => b.used - a.used);
  for (const entry of cached.slice(Math.max(0, PDF_PAGE_CACHE_SIZE - nearby.length))) {
    releasePdfPage(entry);
  }
  // Keep the scaled old bitmap during a gesture; sharpen only after settling.
  if (!pdfZoomRenderTimer) {
    for (const index of nearby) {
      const entry = viewer.pages[index];
      if (viewer.jobs.size >= PDF_RENDER_CONCURRENCY) break;
      if (entry.scale === state.pdfScale || entry.failed === viewer.generation || viewer.jobs.has(index)) continue;
      startPdfJob(viewer, entry, false);
    }
  }
  for (const index of viewer.thumbNear) {
    if (viewer.jobs.size >= PDF_RENDER_CONCURRENCY) break;
    const entry = viewer.pages[index];
    if (entry.thumbReady || entry.thumbFailed || viewer.jobs.has(`thumb-${index}`)) continue;
    startPdfJob(viewer, entry, true);
  }
}

function startPdfJob(viewer, entry, thumbnail) {
  const key = thumbnail ? `thumb-${entry.index}` : entry.index;
  const job = { index: entry.index, thumbnail, cancelled: false, task: null };
  const generation = viewer.generation;
  viewer.jobs.set(key, job);
  renderPdfPage(state.pdfDoc, entry, viewer, job).catch((err) => {
    if (job.cancelled || pdfViewer !== viewer) return;
    console.error(`PDF page ${entry.index + 1} failed to render`, err);
    if (thumbnail) entry.thumbFailed = true;
    else {
      entry.failed = generation;
      const msg = document.createElement("div");
      msg.className = "pdf-error";
      msg.textContent = `Page ${entry.index + 1} failed to render: ${err.message || err}`;
      entry.el.appendChild(msg);
    }
  }).finally(() => {
    viewer.jobs.delete(key);
    schedulePdfPages(viewer);
  });
}

async function renderPdfPage(pdf, entry, viewer, job) {
  const page = await pdf.getPage(entry.index + 1);
  if (job.cancelled || pdfViewer !== viewer) return;
  const scale = state.pdfScale;
  const viewport = page.getViewport({ scale: state.pdfRenderedScale });
  updatePdfPageSize(viewer, entry, viewport);
  const canvas = document.createElement("canvas");
  canvas.className = "pdf-canvas";
  const ratio = job.thumbnail ? MINIMAP_THUMB_WIDTH / viewport.width : Math.min(
    Math.min(window.devicePixelRatio || 1, 2) * scale / state.pdfRenderedScale,
    Math.sqrt(PDF_MAX_CANVAS_PIXELS / (viewport.width * viewport.height)),
  );
  canvas.width = Math.max(1, Math.floor(viewport.width * ratio));
  canvas.height = Math.max(1, Math.floor(viewport.height * ratio));
  canvas.style.width = `${viewport.width}px`;
  canvas.style.height = `${viewport.height}px`;
  let committed = false;
  try {
    job.task = page.render({
      canvasContext: canvas.getContext("2d"), viewport,
      transform: [ratio, 0, 0, ratio, 0, 0],
    });
    await job.task.promise;
    job.task = null;
    if (job.cancelled || pdfViewer !== viewer) return;
    if (job.thumbnail) {
      canvas.style.width = "100%";
      canvas.style.height = "auto";
      entry.thumb.replaceChildren(canvas);
      entry.thumbReady = true;
      committed = true;
      if (!entry.page) page.cleanup();
      return;
    }
    const textLayer = document.createElement("div");
    textLayer.className = "textLayer";
    // Text-layer measurements need a connected container (font size / scale).
    const content = document.createElement("div");
    content.className = "pdf-page-content";
    content.style.width = `${viewport.width}px`;
    content.style.height = `${viewport.height}px`;
    content.style.visibility = "hidden";
    content.appendChild(textLayer);
    entry.el.appendChild(content);
    try {
      try {
        const textContent = await page.getTextContent();
        if (job.cancelled || pdfViewer !== viewer) return;
        job.task = window.pdfjsLib.renderTextLayer({
          textContentSource: textContent, container: textLayer, viewport, textDivs: [],
        });
        await job.task.promise;
        job.task = null;
      } catch (err) {
        if (job.cancelled || pdfViewer !== viewer) return;
        console.warn(`Text layer for PDF page ${entry.index + 1} failed to render`, err);
        textLayer.replaceChildren();
      }
      if (job.cancelled || pdfViewer !== viewer) return;
      const hlLayer = document.createElement("div");
      hlLayer.className = "pdf-hl-layer";
      releasePdfPage(entry);
      content.style.visibility = "";
      content.prepend(canvas);
      entry.el.replaceChildren(content, hlLayer);
      entry.scale = scale;
      entry.page = page;
      committed = true;
      drawHighlightsForPage(entry.index);
    } finally {
      if (!committed) content.remove();
    }
  } finally {
    if (!committed) {
      canvas.width = 0;
      canvas.height = 0;
      if (!entry.page && pdfViewer === viewer) page.cleanup();
    }
  }
}

function rerenderPdf() {
  const viewer = pdfViewer;
  if (!viewer) return;
  viewer.generation += 1;
  for (const job of viewer.jobs.values()) {
    if (!job.thumbnail) cancelPdfJob(job);
  }
  schedulePdfPages(viewer);
}

function updatePdfPageInfo() {
  if (!els.pdfPageInfo) return;
  const n = state.pdfDoc ? state.pdfDoc.numPages : 0;
  els.pdfPageInfo.textContent = n ? `${n} pages · ${Math.round(state.pdfScale * 100)}%` : "";
}

function setPdfScale(scale) {
  state.pdfScale = clamp(scale, 0.5, 3);
  localStorage.setItem("pdfScale", String(state.pdfScale));
  const rect = els.pdfViewport.getBoundingClientRect();
  applyPdfZoomPreview(rect.left + rect.width / 2, rect.top + rect.height / 2);
  updatePdfPageInfo();
  schedulePdfZoomRender();
}

// Preview existing bitmaps during a gesture; sharpen nearby pages on settling.
let pdfZoomRenderTimer = null;
function schedulePdfZoomRender() {
  if (pdfZoomRenderTimer) clearTimeout(pdfZoomRenderTimer);
  if (pdfViewer) {
    for (const job of pdfViewer.jobs.values()) {
      if (!job.thumbnail) cancelPdfJob(job);
    }
  }
  pdfZoomRenderTimer = setTimeout(() => {
    pdfZoomRenderTimer = null;
    rerenderPdf();
  }, 140);
}

// Resize lightweight shells and transform their contents. Avoid CSS zoom:
// its client-rectangle coordinates differ between browser implementations.
function applyPdfZoomPreview(clientX, clientY) {
  const viewer = pdfViewer;
  if (!viewer || !viewer.pages.length || !els.pdfViewport) return;
  const vp = els.pdfViewport;
  const target = document.elementFromPoint(clientX, clientY)?.closest(".pdf-page");
  const anchor = target || viewer.pages[viewer.active].el;
  const before = anchor.getBoundingClientRect();
  const x = (clientX - before.left) / before.width;
  const y = (clientY - before.top) / before.height;
  const ratio = state.pdfScale / state.pdfRenderedScale;
  els.pdfPages.style.setProperty("--pdf-preview-scale", String(ratio));
  for (const entry of viewer.pages) {
    const size = state.pdfPageViewports.get(entry.index);
    entry.el.style.width = `${size.width * ratio}px`;
    entry.el.style.height = `${size.height * ratio}px`;
  }
  const after = anchor.getBoundingClientRect();
  vp.scrollLeft += after.left + x * after.width - clientX;
  vp.scrollTop += after.top + y * after.height - clientY;
  renderHighlights();
}

// ── PDF pan (hand tool) ──────────────────────────────────────────────────────

function setPdfPanMode(on) {
  state.pdfPanMode = on;
  if (els.pdfHandToolBtn) els.pdfHandToolBtn.classList.toggle("active", on);
  applyPdfPanCursor();
}

function applyPdfPanCursor(spaceHeld = false) {
  const vp = els.pdfViewport;
  if (!vp) return;
  const panActive = state.pdfPanMode || spaceHeld;
  vp.classList.toggle("pan-mode", panActive);
  vp.classList.toggle("panning", Boolean(state.pdfPanning));
}

function startPdfPan(event) {
  const vp = els.pdfViewport;
  if (!vp) return;
  event.preventDefault();
  state.pdfPanning = {
    startX: event.clientX,
    startY: event.clientY,
    scrollLeft: vp.scrollLeft,
    scrollTop: vp.scrollTop,
  };
  applyPdfPanCursor(state._spaceHeld);
}

function movePdfPan(event) {
  if (!state.pdfPanning) return;
  const vp = els.pdfViewport;
  if (!vp) return;
  vp.scrollLeft = state.pdfPanning.scrollLeft - (event.clientX - state.pdfPanning.startX);
  vp.scrollTop = state.pdfPanning.scrollTop - (event.clientY - state.pdfPanning.startY);
}

function endPdfPan() {
  state.pdfPanning = null;
  applyPdfPanCursor(state._spaceHeld);
}

// Trackpad pinch (and Ctrl/⌘ + wheel) fire wheel events with ctrlKey set — zoom
// the PDF instead of scrolling. Plain two-finger scroll is left untouched.
function handlePdfWheelZoom(event) {
  if (!event.ctrlKey) return;
  event.preventDefault();
  const next = clamp(state.pdfScale * Math.exp(-event.deltaY * 0.01), 0.5, 3);
  if (next === state.pdfScale) return;
  state.pdfScale = next;
  try {
    localStorage.setItem("pdfScale", String(next));
  } catch {}
  applyPdfZoomPreview(event.clientX, event.clientY);
  updatePdfPageInfo(); // live % feedback
  schedulePdfZoomRender();
}

// Toggle between the default vertical page stack (scroll down through pages)
// and a horizontal layout where pages sit side by side and scroll sideways,
// so one or two pages fit under the eye at once.
function applyPdfLayout() {
  if (els.pdfPages) els.pdfPages.classList.toggle("horizontal", state.pdfHorizontal);
  if (els.pdfViewport) els.pdfViewport.classList.toggle("horizontal", state.pdfHorizontal);
  if (els.pdfLayoutBtn) {
    els.pdfLayoutBtn.classList.toggle("active", state.pdfHorizontal);
    els.pdfLayoutBtn.title = state.pdfHorizontal
      ? "Switch to vertical scrolling"
      : "Switch to side-by-side pages";
  }
}

function togglePdfLayout() {
  state.pdfHorizontal = !state.pdfHorizontal;
  localStorage.setItem("pdfHorizontal", state.pdfHorizontal ? "1" : "0");
  applyPdfLayout();
}

// ── Page minimap ──────────────────────────────────────────────────────────
// Thumbnails have their own lazy, low-resolution renders and survive zooms.
const MINIMAP_THUMB_WIDTH = 80;

function applyMinimapVisibility() {
  if (els.pdfMinimap) els.pdfMinimap.hidden = !state.pdfMinimapOpen;
  if (els.pdfMinimapBtn) {
    els.pdfMinimapBtn.classList.toggle("active", state.pdfMinimapOpen);
    els.pdfMinimapBtn.title = state.pdfMinimapOpen ? "Hide page minimap" : "Show page minimap";
  }
}

function toggleMinimap() {
  state.pdfMinimapOpen = !state.pdfMinimapOpen;
  localStorage.setItem("pdfMinimapOpen", state.pdfMinimapOpen ? "1" : "0");
  applyMinimapVisibility();
  if (state.pdfMinimapOpen) {
    buildPdfMinimap();
    updateMinimapActive();
  }
}

function buildPdfMinimap() {
  const viewer = pdfViewer;
  if (!els.pdfMinimap || !viewer || !viewer.pages.length) return;
  applyMinimapVisibility();
  if (!state.pdfMinimapOpen) return; // skip the work while hidden
  if (viewer.thumbObserver) return;
  viewer.thumbObserver = new IntersectionObserver((entries) => {
    if (pdfViewer !== viewer) return;
    for (const entry of entries) {
      const index = Number(entry.target.dataset.page);
      if (entry.isIntersecting) viewer.thumbNear.add(index);
      else viewer.thumbNear.delete(index);
    }
    schedulePdfPages(viewer);
  }, { root: els.pdfMinimap, rootMargin: "200px" });
  const items = [];
  for (const entry of viewer.pages) {
    const item = document.createElement("button");
    item.type = "button";
    item.className = "pdf-minimap-item";
    item.dataset.page = String(entry.index);
    item.setAttribute("aria-label", `Page ${entry.index + 1}`);
    const thumb = document.createElement("div");
    const size = state.pdfPageViewports.get(entry.index);
    thumb.className = "pdf-minimap-thumb";
    thumb.style.aspectRatio = `${size.width} / ${size.height}`;
    entry.thumb = thumb;
    item.appendChild(thumb);
    const num = document.createElement("span");
    num.className = "pdf-minimap-num";
    num.textContent = String(entry.index + 1);
    item.appendChild(num);
    item.addEventListener("click", () => scrollPageIntoView(entry.index));
    items.push(item);
  }
  els.pdfMinimap.replaceChildren(...items);
  for (const item of items) viewer.thumbObserver.observe(item);
}

function scrollPageIntoView(page) {
  if (!els.pdfPages) return;
  const pageEl = els.pdfPages.querySelector(`.pdf-page[data-page="${page}"]`);
  if (pageEl) pageEl.scrollIntoView({ behavior: "smooth", block: "start", inline: "start" });
}

// Highlight the minimap thumbnail for whichever page is most in view.
function updateMinimapActive() {
  const viewer = pdfViewer;
  if (!viewer || !els.pdfViewport || !viewer.visible.size) return;
  const vp = els.pdfViewport.getBoundingClientRect();
  const vpCenter = state.pdfHorizontal ? vp.left + vp.width / 2 : vp.top + vp.height / 2;
  let best = viewer.active;
  let bestDist = Infinity;
  for (const index of viewer.visible.keys()) {
    const r = viewer.pages[index].el.getBoundingClientRect();
    const center = state.pdfHorizontal ? r.left + r.width / 2 : r.top + r.height / 2;
    const dist = Math.abs(center - vpCenter);
    if (dist < bestDist) {
      bestDist = dist;
      best = index;
    }
  }
  viewer.active = best;
  if (!els.pdfMinimap || !state.pdfMinimapOpen) return;
  const item = els.pdfMinimap.children[best];
  if (!item || item.classList.contains("active")) return;
  els.pdfMinimap.querySelector(".active")?.classList.remove("active");
  item.classList.add("active");
  item.scrollIntoView({ block: "nearest" });
}

// ── Text selection → floating toolbar ────────────────────────────────────

function pageElForNode(node) {
  const el = node && node.nodeType === 1 ? node : node && node.parentElement;
  return el ? el.closest(".pdf-page") : null;
}

function handlePdfMouseUp() {
  // Ignore mouseup that ended a pan drag — no text was selected intentionally.
  if (state.pdfPanMode || state._spaceHeld) return;
  // Defer until the selection has settled before reading it.
  setTimeout(() => {
    const sel = window.getSelection();
    if (!sel || sel.isCollapsed || !sel.rangeCount) {
      if (!state.pendingSelection) hideSelectionToolbar();
      return;
    }
    const range = sel.getRangeAt(0);
    const quote = sel.toString().trim();
    if (!quote) {
      hideSelectionToolbar();
      return;
    }
    const pageEl = pageElForNode(range.startContainer) || pageElForNode(range.endContainer);
    if (!pageEl) {
      hideSelectionToolbar();
      return;
    }
    const page = Number(pageEl.dataset.page);
    const pageRect = pageEl.getBoundingClientRect();
    const rects = [];
    for (const r of range.getClientRects()) {
      // Keep only the rects that fall within this page.
      const cx = r.left + r.width / 2;
      const cy = r.top + r.height / 2;
      if (cx < pageRect.left || cx > pageRect.right || cy < pageRect.top || cy > pageRect.bottom) continue;
      if (r.width < 1 || r.height < 1) continue;
      rects.push({
        x: (r.left - pageRect.left) / pageRect.width,
        y: (r.top - pageRect.top) / pageRect.height,
        w: r.width / pageRect.width,
        h: r.height / pageRect.height,
      });
    }
    if (!rects.length) {
      hideSelectionToolbar();
      return;
    }
    state.pendingSelection = { quote, page, rects, color: pdfSelColor };
    showSelectionToolbar(range);
  }, 0);
}

function showSelectionToolbar(range) {
  const bar = els.selectionToolbar;
  if (!bar) return;
  const rects = range.getClientRects();
  const last = rects[rects.length - 1] || range.getBoundingClientRect();
  bar.hidden = false;
  syncSelColorButtons(bar);
  const barRect = bar.getBoundingClientRect();
  let left = last.left + last.width / 2 - barRect.width / 2;
  let top = last.bottom + 8;
  left = clamp(left, 8, window.innerWidth - barRect.width - 8);
  if (top + barRect.height > window.innerHeight - 8) top = last.top - barRect.height - 8;
  bar.style.left = `${left}px`;
  bar.style.top = `${top}px`;
}

function hideSelectionToolbar() {
  if (els.selectionToolbar) els.selectionToolbar.hidden = true;
}

function syncSelColorButtons(container) {
  container.querySelectorAll(".hl-color").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.color === pdfSelColor);
  });
}

async function persistHighlight(sel) {
  const res = await fetch(`/api/documents/${state.currentDocId}/highlights`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ page: sel.page, rects: sel.rects, quote: sel.quote, color: sel.color || pdfSelColor }),
  });
  const data = await res.json();
  if (!res.ok) throw new Error(data.detail || data.error || "Failed to save highlight");
  state.highlights.push(data.highlight);
  drawHighlightsForPage(sel.page);
  return data.highlight.id;
}

async function highlightSelection() {
  if (!state.pendingSelection) return;
  try {
    await persistHighlight(state.pendingSelection);
  } catch (err) {
    window.alert(err.message);
    return;
  }
  state.pendingSelection = null;
  hideSelectionToolbar();
  window.getSelection()?.removeAllRanges();
}

function askFromSelection() {
  if (!state.pendingSelection) return;
  hideSelectionToolbar();
  window.getSelection()?.removeAllRanges();
  renderComposer();
  if (!state.paneOpen.chat) setPaneOpen("chat", true);
  els.promptInput.focus();
}

// ── Highlight overlay rendering ──────────────────────────────────────────

function renderHighlights() {
  if (!state.pdfDoc) return;
  const pages = new Set(state.highlights.map((h) => h.page));
  for (const page of pages) drawHighlightsForPage(page);
  // Also clear pages that no longer have any highlights.
  if (els.pdfPages) {
    els.pdfPages.querySelectorAll(".pdf-page").forEach((pageEl) => {
      const page = Number(pageEl.dataset.page);
      if (!pages.has(page)) {
        const layer = pageEl.querySelector(".pdf-hl-layer");
        if (layer) layer.replaceChildren();
      }
    });
  }
}

function drawHighlightsForPage(page) {
  if (!els.pdfPages) return;
  const pageEl = els.pdfPages.querySelector(`.pdf-page[data-page="${page}"]`);
  if (!pageEl) return;
  const layer = pageEl.querySelector(".pdf-hl-layer");
  if (!layer) return;
  const w = pageEl.clientWidth;
  const h = pageEl.clientHeight;
  const boxes = [];
  for (const hl of state.highlights) {
    if (hl.page !== page) continue;
    for (const rect of hl.rects || []) {
      const box = document.createElement("div");
      box.className = `pdf-hl hl-${hl.color || "yellow"}`;
      if (hl.node_id) box.classList.add("has-node");
      if (hl.has_note) box.classList.add("annotated");
      if (hl.id === state.activeHighlightId) box.classList.add("active");
      box.style.left = `${rect.x * w}px`;
      box.style.top = `${rect.y * h}px`;
      box.style.width = `${rect.w * w}px`;
      box.style.height = `${rect.h * h}px`;
      box.dataset.highlightId = hl.id;
      box.title = hl.node_id
        ? "Click: go to question node · Right-click: menu"
        : hl.has_note
          ? "Click: open note · Right-click: menu"
          : "Click: add note · Right-click: menu";
      boxes.push(box);
    }
  }
  layer.replaceChildren(...boxes);
}

function highlightById(id) {
  return state.highlights.find((h) => h.id === id) || null;
}

// Scroll the PDF viewer so a highlight's first rect is centered, mark it active,
// and briefly flash it. Used when selecting a node asked from a quote and when
// jumping to a note. Centers on both axes off live geometry (getBoundingClientRect
// forces a reflow, so it is correct right after a pane opens or zoom changes) so it
// works in the vertical and horizontal PDF layouts alike.
function scrollToHighlight(hl) {
  if (!hl || !els.pdfViewport || !els.pdfPages) return;
  const pageEl = els.pdfPages.querySelector(`.pdf-page[data-page="${hl.page}"]`);
  if (!pageEl) return;
  state.activeHighlightId = hl.id;
  drawHighlightsForPage(hl.page);
  const rect = (hl.rects || [])[0];
  const viewport = els.pdfViewport;
  const vpRect = viewport.getBoundingClientRect();
  const pageRect = pageEl.getBoundingClientRect();
  // Highlight rect offset within the page, in current (zoomed) pixels.
  const relX = rect ? rect.x * pageRect.width : 0;
  const relY = rect ? rect.y * pageRect.height : 0;
  const rectW = rect ? rect.w * pageRect.width : 0;
  const rectH = rect ? rect.h * pageRect.height : 0;
  // Absolute position of the rect within the scrollable content.
  const contentY = pageRect.top - vpRect.top + viewport.scrollTop + relY;
  const contentX = pageRect.left - vpRect.left + viewport.scrollLeft + relX;
  viewport.scrollTo({
    top: Math.max(0, contentY - viewport.clientHeight / 2 + rectH / 2),
    left: Math.max(0, contentX - viewport.clientWidth / 2 + rectW / 2),
    behavior: "smooth",
  });
}

// When a node is linked to a source highlight, reveal and jump to that quote.
function revealNodeSourceHighlight(node) {
  if (!node || !node.source_highlight_id) return;
  const hl = highlightById(node.source_highlight_id);
  if (!hl) return;
  if (!state.paneOpen.pdf) setPaneOpen("pdf", true);
  // Defer so a just-opened PDF pane has laid out before we measure/scroll.
  requestAnimationFrame(() => scrollToHighlight(hl));
}

function onHighlightClick(event) {
  const box = event.target.closest(".pdf-hl");
  if (!box) return;
  const hl = highlightById(box.dataset.highlightId);
  if (!hl) return;
  event.stopPropagation();
  if (hl.node_id && state.nodeById.has(hl.node_id)) {
    if (!state.paneOpen.tree) setPaneOpen("tree", true);
    selectNode(hl.node_id);
    requestAnimationFrame(() => centerOnNode(hl.node_id));
  } else {
    // A highlight with no question node: open (or start) its note in the side panel.
    openHighlightNote(hl);
  }
}

function onHighlightContextMenu(event) {
  const box = event.target.closest(".pdf-hl");
  if (!box) return;
  event.preventDefault();
  event.stopPropagation();
  const hl = highlightById(box.dataset.highlightId);
  if (!hl) return;
  state.activeHighlightId = hl.id;
  const menu = els.highlightMenu;
  menu.hidden = false;
  syncSelColorButtons(menu);
  if (els.hlGotoNodeBtn) els.hlGotoNodeBtn.hidden = !(hl.node_id && state.nodeById.has(hl.node_id));
  const rect = menu.getBoundingClientRect();
  let left = clamp(event.clientX, 8, window.innerWidth - rect.width - 8);
  let top = clamp(event.clientY, 8, window.innerHeight - rect.height - 8);
  menu.style.left = `${left}px`;
  menu.style.top = `${top}px`;
}

function hideHighlightMenu() {
  if (els.highlightMenu) els.highlightMenu.hidden = true;
}

async function recolorActiveHighlight(color) {
  const hl = highlightById(state.activeHighlightId);
  if (!hl) return;
  try {
    const res = await fetch(`/api/highlights/${hl.id}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ color }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || data.error || "Update failed");
    hl.color = color;
    drawHighlightsForPage(hl.page);
  } catch (err) {
    window.alert(err.message);
  }
}

async function deleteActiveHighlight() {
  const hl = highlightById(state.activeHighlightId);
  if (!hl) return;
  try {
    const res = await fetch(`/api/highlights/${hl.id}`, { method: "DELETE" });
    if (!res.ok) {
      const data = await res.json().catch(() => ({}));
      throw new Error(data.detail || data.error || "Delete failed");
    }
    const page = hl.page;
    state.highlights = state.highlights.filter((h) => h.id !== hl.id);
    state.activeHighlightId = null;
    drawHighlightsForPage(page);
  } catch (err) {
    window.alert(err.message);
  }
}

// ── Pane show/hide and width ─────────────────────────────────────────────

function setPaneOpen(pane, open) {
  state.paneOpen[pane] = open;
  try {
    localStorage.setItem("paneOpen", JSON.stringify(state.paneOpen));
  } catch {}
  renderPanes();
  setTimeout(renderMiniMap, 180);
}

function renderPanes() {
  const map = { pdf: els.pdfPane, tree: els.treePane, chat: els.sidePanel, notes: els.notesPanel };
  const toggles = { pdf: els.togglePdfBtn, tree: els.toggleTreeBtn, chat: els.toggleChatBtn, notes: els.toggleNotesBtn };
  for (const key of PANE_KEYS) {
    const open = state.paneOpen[key];
    if (map[key]) map[key].classList.toggle("collapsed", !open);
    if (toggles[key]) toggles[key].classList.toggle("active", open);
  }
  // Keep the PDF handle available whenever the PDF pane is open: when the
  // neighbouring panes are collapsed to rails, dragging it widens the PDF into
  // the free space to its right.
  if (els.pdfResizeHandle) els.pdfResizeHandle.style.display = state.paneOpen.pdf ? "" : "none";
  // The chat↔notes handle needs the chat pane open and a left neighbour to pull
  // from; the tree↔chat handle needs the chat pane and one of its left neighbours.
  if (els.sideResizeHandle) els.sideResizeHandle.style.display = state.paneOpen.chat && (state.paneOpen.tree || state.paneOpen.pdf) ? "" : "none";
  if (els.notesResizeHandle)
    els.notesResizeHandle.style.display =
      state.paneOpen.notes && (state.paneOpen.chat || state.paneOpen.tree || state.paneOpen.pdf) ? "" : "none";
}

function initPdfPaneWidth() {
  const stored = Number(localStorage.getItem("pdfPaneWidth"));
  if (stored && els.pdfPane) els.pdfPane.style.flexBasis = `${clamp(stored, 320, 2400)}px`;
}

let resizingPdf = false;
function startPdfResize(event) {
  resizingPdf = true;
  event.preventDefault();
}
function movePdfResize(event) {
  if (!resizingPdf || !els.pdfPane) return;
  const left = els.pdfPane.getBoundingClientRect().left;
  // Allow the PDF pane to grow across (almost) the whole row so it can expand
  // into the space freed when the tree/chat panes are collapsed to rails.
  const parent = els.pdfPane.parentElement;
  const maxWidth = parent ? Math.max(320, parent.getBoundingClientRect().right - left - 80) : 1200;
  const width = clamp(event.clientX - left, 320, maxWidth);
  els.pdfPane.style.flexBasis = `${width}px`;
}
function stopPdfResize() {
  if (!resizingPdf) return;
  resizingPdf = false;
  if (els.pdfPane) {
    const width = els.pdfPane.getBoundingClientRect().width;
    localStorage.setItem("pdfPaneWidth", String(Math.round(width)));
  }
  renderMiniMap();
}

function applyPdfChrome() {
  if (els.pdfPane) els.pdfPane.classList.toggle("chrome-hidden", state.pdfChromeHidden);
  if (els.pdfChromeToggle) {
    els.pdfChromeToggle.title = state.pdfChromeHidden
      ? "Show toolbar"
      : "Hide toolbar for more reading space";
  }
}

function setPdfChromeHidden(hidden) {
  state.pdfChromeHidden = hidden;
  try {
    localStorage.setItem("pdfChromeHidden", hidden ? "1" : "0");
  } catch {}
  applyPdfChrome();
}

function applyTopbarFold() {
  if (els.appShell) els.appShell.classList.toggle("topbar-folded", state.topbarFolded);
  if (els.topbarFoldBtn) {
    els.topbarFoldBtn.title = state.topbarFolded ? "Show top bar" : "Hide top bar for more space";
  }
}

function setTopbarFolded(folded) {
  state.topbarFolded = folded;
  try {
    localStorage.setItem("topbarFolded", folded ? "1" : "0");
  } catch {}
  applyTopbarFold();
}

function applyDarkMode() {
  document.documentElement.setAttribute("data-theme", state.darkMode ? "dark" : "light");
}

function setDarkMode(dark) {
  state.darkMode = dark;
  try {
    localStorage.setItem("darkMode", dark ? "1" : "0");
  } catch {}
  applyDarkMode();
}

async function uploadPdf(file, categoryId = null) {
  if (!file || !state.currentWorkspaceId) return;
  const wsId = state.currentWorkspaceId;
  const form = new FormData();
  form.append("file", file);
  form.append("workspace_id", wsId);
  if (categoryId) form.append("category_id", categoryId);
  try {
    const res = await fetch("/api/documents", { method: "POST", body: form });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || data.error || "Upload failed");
    await fetchWorkspaces();
    if (state.view === "reader") {
      // Adding a PDF from inside the reader → open it immediately.
      navigate("reader", { wsId, docId: data.document.id });
    } else {
      // Adding a PDF from the workspace page → stay on the list and refresh.
      await fetchWorkspaceDetail(wsId);
      refreshCurrentScreen();
    }
  } catch (err) {
    window.alert(err.message);
  }
}

// Upload one or more OS-dropped files into a specific board column (categoryId,
// or null for Uncategorized). Non-PDF files are skipped with a notice.
async function uploadFilesToCategory(fileList, categoryId) {
  const files = Array.from(fileList || []);
  const pdfs = files.filter(
    (f) => f.type === "application/pdf" || /\.pdf$/i.test(f.name || "")
  );
  const skipped = files.length - pdfs.length;
  if (skipped > 0) {
    window.alert(`${skipped} non-PDF file${skipped > 1 ? "s were" : " was"} ignored. Only PDFs can be added as papers.`);
  }
  for (const f of pdfs) {
    await uploadPdf(f, categoryId);
  }
}

function wireEvents() {
  els.composer.addEventListener("submit", sendPrompt);
  els.noteEditor.addEventListener("input", () => {
    const target = currentNoteTarget();
    state.noteDraft = els.noteEditor.value;
    state.noteDirty = Boolean(target);
    if (target && target.kind === "node") {
      state.noteDraftNodeId = target.id;
      renderTree(); // live-updates the tree's note indicator while typing
    }
    renderNotePanel();
  });
  els.noteEditBtn.addEventListener("click", () => {
    if (!currentNoteTarget()) return;
    state.noteEditing = true;
    renderNotePanel();
    els.noteEditor.focus();
  });
  els.noteSaveBtn.addEventListener("click", saveNote);
  els.conversationList.addEventListener("contextmenu", (event) => {
    const text = selectedConversationMarkdown();
    if (!text || !selectedNode()) return;
    event.preventDefault();
    showNoteContextMenu(event, text);
  });
  els.noteContextAppendBtn.addEventListener("click", appendSelectionToNote);
  document.addEventListener("click", (event) => {
    if (!els.noteContextMenu.hidden && !els.noteContextMenu.contains(event.target)) {
      hideNoteContextMenu();
    }
  });
  els.sideResizeHandle.addEventListener("pointerdown", startSidePanelResize);
  window.addEventListener("pointermove", resizeSidePanel);
  window.addEventListener("pointerup", stopSidePanelResize);
  if (els.notesResizeHandle) els.notesResizeHandle.addEventListener("pointerdown", startNotesPanelResize);
  window.addEventListener("pointermove", resizeNotesPanel);
  window.addEventListener("pointerup", stopNotesPanelResize);
  window.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      hideSelectionToolbar();
      hideHighlightMenu();
      hideNoteContextMenu();
      hideNodeNotePreviewImmediate();
      hideNodePromptPreview();
    }
    if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "s" && state.paneOpen.notes && currentNoteTarget()) {
      event.preventDefault();
      saveNote();
    }
  });
  els.promptInput.addEventListener("dragover", handlePromptDragOver);
  els.promptInput.addEventListener("dragleave", () => els.promptInput.classList.remove("drop-target"));
  els.promptInput.addEventListener("drop", handlePromptDrop);
  els.conversationPane.addEventListener("dragenter", handlePaneDragEnter);
  els.conversationPane.addEventListener("dragover", handlePaneDragOver);
  els.conversationPane.addEventListener("dragleave", handlePaneDragLeave);
  els.conversationPane.addEventListener("drop", handlePaneDrop);
  els.promptInput.addEventListener("keydown", (event) => {
    if (event.key !== "Enter" || event.shiftKey || event.isComposing) return;
    event.preventDefault();
    if (!state.sending && els.promptInput.value.trim()) {
      els.composer.requestSubmit();
    }
  });
  els.searchInput.addEventListener("input", () => {
    state.search = els.searchInput.value;
    renderTree();
  });
  for (const button of els.directionBtns) {
    button.addEventListener("click", () => {
      const direction = button.dataset.direction === "right" ? "right" : "down";
      if (direction === state.treeDirection) return;
      state.treeDirection = direction;
      localStorage.setItem("treeDirection", direction);
      render();
      focusSelected();
    });
  }
  for (const button of els.backendBtns) {
    button.addEventListener("click", () => {
      const backend = button.dataset.backend;
      if (!["codex", "claude", "local"].includes(backend)) return;
      if (backend === state.selectedBackend) return;
      state.selectedBackend = backend;
      localStorage.setItem("askBackend", backend);
      renderBackendControls();
      if (backend === "local") checkBridgeHealth();
    });
  }
  if (els.bridgeStatusBtn) {
    els.bridgeStatusBtn.addEventListener("click", async () => {
      const ok = await checkBridgeHealth();
      if (!ok) openBridgeModal();
    });
  }
  if (els.bridgeRetryBtn) {
    els.bridgeRetryBtn.addEventListener("click", async () => {
      const ok = await checkBridgeHealth();
      if (ok) closeBridgeModal();
    });
  }
  if (els.bridgeCloseBtn) els.bridgeCloseBtn.addEventListener("click", closeBridgeModal);

  // Inline dialog (prompt/confirm replacement)
  const appDialogEl = document.getElementById("appDialog");
  const appDialogOk = document.getElementById("appDialogOk");
  const appDialogInput = document.getElementById("appDialogInput");
  const appDialogSelect = document.getElementById("appDialogSelect");
  if (appDialogOk) appDialogOk.addEventListener("click", () => {
    const inputEl = document.getElementById("appDialogInput");
    _closeDialog(!appDialogSelect.hidden ? appDialogSelect.value :
      inputEl && !inputEl.hidden ? inputEl.value : true);
  });
  appDialogSelect.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      _closeDialog(appDialogSelect.value);
    }
  });
  if (appDialogInput) appDialogInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      _closeDialog(appDialogInput.value);
    } else if (e.key === "Escape") {
      e.preventDefault();
      _closeDialog(null);
    }
  });
  if (appDialogEl) appDialogEl.addEventListener("click", (e) => {
    if (e.target && e.target.hasAttribute && e.target.hasAttribute("data-dialog-cancel")) {
      const inputEl = document.getElementById("appDialogInput");
      _closeDialog(inputEl && !inputEl.hidden ? null : false);
    }
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && appDialogEl && !appDialogEl.hidden) {
      e.preventDefault();
      const inputEl = document.getElementById("appDialogInput");
      _closeDialog(inputEl && !inputEl.hidden ? null : false);
    }
  });
  if (els.localModelSelect) {
    _rebuildCustomModelOptions();
    els.localModelSelect.addEventListener("change", () => {
      state.localModel = els.localModelSelect.value;
      localStorage.setItem("localModel", state.localModel);
      if (els.localModelRemoveBtn) {
        els.localModelRemoveBtn.hidden = !_isCustomModel(state.localModel);
      }
    });
  }
  if (els.localModelRemoveBtn) {
    els.localModelRemoveBtn.addEventListener("click", () => {
      const name = state.localModel;
      state.customModels = state.customModels.filter((m) => m !== name);
      _saveCustomModels();
      state.localModel = "";
      localStorage.setItem("localModel", "");
      _rebuildCustomModelOptions();
      els.localModelSelect.value = "";
      els.localModelRemoveBtn.hidden = true;
    });
  }
  if (els.localModelAddBtn) {
    els.localModelAddBtn.addEventListener("click", () => {
      els.localModelAddForm.hidden = false;
      els.localModelAddBtn.hidden = true;
      els.localModelAddInput.value = "";
      els.localModelAddInput.focus();
    });
  }
  function _confirmAddModel() {
    const name = els.localModelAddInput.value.trim();
    if (name && !state.customModels.includes(name)) {
      state.customModels.push(name);
      _saveCustomModels();
      _rebuildCustomModelOptions();
      els.localModelSelect.value = name;
      state.localModel = name;
      localStorage.setItem("localModel", name);
      if (els.localModelRemoveBtn) els.localModelRemoveBtn.hidden = false;
    }
    els.localModelAddForm.hidden = true;
    els.localModelAddBtn.hidden = false;
  }
  function _cancelAddModel() {
    els.localModelAddForm.hidden = true;
    els.localModelAddBtn.hidden = false;
  }
  if (els.localModelAddConfirm) {
    els.localModelAddConfirm.addEventListener("click", _confirmAddModel);
  }
  if (els.localModelAddCancel) {
    els.localModelAddCancel.addEventListener("click", _cancelAddModel);
  }
  if (els.localModelAddInput) {
    els.localModelAddInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter") _confirmAddModel();
      if (e.key === "Escape") _cancelAddModel();
    });
  }
  if (els.bridgeModal) {
    els.bridgeModal.addEventListener("click", (e) => {
      if (e.target && e.target.hasAttribute && e.target.hasAttribute("data-bridge-close")) closeBridgeModal();
    });
  }
  for (const button of els.webSearchBtns) {
    button.addEventListener("click", () => {
      const enabled = button.dataset.webSearch === "on";
      if (enabled === state.enableWebSearch) return;
      state.enableWebSearch = enabled;
      localStorage.setItem("askWebSearch", enabled ? "on" : "off");
      renderWebSearchControls();
    });
  }
  // ── Navigation / home / workspace detail ──
  window.addEventListener("hashchange", () => applyRoute().catch(console.error));
  if (els.homeBtn) els.homeBtn.addEventListener("click", () => navigate("home"));
  if (els.homeNewBtn) {
    els.homeNewBtn.addEventListener("click", async () => {
      const title = await showInputModal("New workspace name");
      if (title == null) return;
      const created = await createWorkspace(title);
      if (created) navigate("workspace", { wsId: created.id });
    });
  }
  if (els.homeAddCategoryBtn)
    els.homeAddCategoryBtn.addEventListener("click", () =>
      createWorkspaceCategory().catch(console.error)
    );
  if (els.homeImportBtn && els.homeImportInput) {
    els.homeImportBtn.addEventListener("click", () => els.homeImportInput.click());
    els.homeImportInput.addEventListener("change", () => {
      const fileObj = els.homeImportInput.files && els.homeImportInput.files[0];
      if (fileObj) importWorkspaceFile(fileObj).catch(console.error);
    });
  }
  if (els.wsRenameBtn) {
    els.wsRenameBtn.addEventListener("click", () => {
      const ws = currentWorkspace() || state.wsDetail.workspace;
      if (ws) renameWorkspace(ws).catch(console.error);
    });
  }
  if (els.wsAddPdfBtn) els.wsAddPdfBtn.addEventListener("click", () => els.docUploadInput.click());
  els.uploadedChooseBtn.addEventListener("click", () => els.uploadedInput.click());
  els.uploadedInput.addEventListener("change", () => {
    const files = Array.from(els.uploadedInput.files);
    els.uploadedInput.value = "";
    uploadToInbox(files).catch(showDocumentError);
  });
  els.uploadedInbox.addEventListener("dragover", (e) => {
    if (!Array.from(e.dataTransfer.types).includes("Files") && !state.dragDocId) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = state.dragDocId ? "move" : "copy";
    els.uploadedInbox.classList.add("document-drop-target");
  });
  els.uploadedInbox.addEventListener("dragleave", (e) => {
    if (!els.uploadedInbox.contains(e.relatedTarget)) {
      els.uploadedInbox.classList.remove("document-drop-target");
    }
  });
  els.uploadedInbox.addEventListener("drop", (e) => {
    e.preventDefault();
    els.uploadedInbox.classList.remove("document-drop-target");
    if (e.dataTransfer.files.length) {
      uploadToInbox(e.dataTransfer.files).catch(showDocumentError);
    } else if (state.dragDocId) {
      const docId = state.dragDocId;
      state.dragDocId = null;
      transferDocument(docId, null).catch(showDocumentError);
    }
  });
  if (els.wsAddCategoryBtn)
    els.wsAddCategoryBtn.addEventListener("click", () => createCategory().catch(console.error));
  if (els.wsSettingsFold) {
    // Restore the collapsed/expanded state (collapsed by default) and persist changes.
    els.wsSettingsFold.open = localStorage.getItem("wsSettingsOpen") === "1";
    els.wsSettingsFold.addEventListener("toggle", () => {
      try {
        localStorage.setItem("wsSettingsOpen", els.wsSettingsFold.open ? "1" : "0");
      } catch {}
    });
  }

  if (els.wsSettingsForm) {
    els.wsSettingsForm.addEventListener("submit", (e) => {
      e.preventDefault();
      saveWorkspaceSettings().catch(console.error);
    });
  }
  if (els.wsSettingsClearKey) {
    els.wsSettingsClearKey.addEventListener("click", () => saveWorkspaceSettings({ clearKey: true }).catch(console.error));
  }

  // ── Document upload (one hidden input, shared by the workspace page and the reader's empty state) ──
  if (els.documentSelect) {
    els.documentSelect.addEventListener("change", () => {
      const value = els.documentSelect.value;
      if (value) navigate("reader", { wsId: state.currentWorkspaceId, docId: value });
    });
  }
  els.docUploadInput.addEventListener("change", () => {
    const file = els.docUploadInput.files && els.docUploadInput.files[0];
    els.docUploadInput.value = "";
    if (file) uploadPdf(file).catch(console.error);
  });
  if (els.pdfEmptyUploadBtn) els.pdfEmptyUploadBtn.addEventListener("click", () => els.docUploadInput.click());

  // ── PDF zoom / selection / highlights ──
  els.pdfZoomInBtn.addEventListener("click", () => setPdfScale(state.pdfScale * 1.15));
  els.pdfZoomOutBtn.addEventListener("click", () => setPdfScale(state.pdfScale / 1.15));
  if (els.pdfViewport) els.pdfViewport.addEventListener("wheel", handlePdfWheelZoom, { passive: false });
  if (els.pdfLayoutBtn) els.pdfLayoutBtn.addEventListener("click", togglePdfLayout);
  if (els.pdfMinimapBtn) els.pdfMinimapBtn.addEventListener("click", toggleMinimap);
  if (els.pdfTimerBtn) els.pdfTimerBtn.addEventListener("click", pomoToggleLauncher);
  if (els.pdfHandToolBtn) els.pdfHandToolBtn.addEventListener("click", () => setPdfPanMode(!state.pdfPanMode));

  // Pan via mousedown on the viewport (hand tool mode or space held).
  if (els.pdfViewport) {
    els.pdfViewport.addEventListener("mousedown", (event) => {
      if (event.button !== 0) return;
      if (state.pdfPanMode || state._spaceHeld) startPdfPan(event);
    });
  }
  document.addEventListener("mousemove", (event) => { if (state.pdfPanning) movePdfPan(event); });
  document.addEventListener("mouseup", () => { if (state.pdfPanning) endPdfPan(); });

  // Space bar: hold to temporarily activate hand tool.
  document.addEventListener("keydown", (event) => {
    if (event.code !== "Space" || state._spaceHeld) return;
    const tag = document.activeElement?.tagName;
    if (tag === "INPUT" || tag === "TEXTAREA" || document.activeElement?.isContentEditable) return;
    if (!els.pdfViewport) return;
    event.preventDefault();
    state._spaceHeld = true;
    applyPdfPanCursor(true);
  });
  document.addEventListener("keyup", (event) => {
    if (event.code !== "Space" || !state._spaceHeld) return;
    state._spaceHeld = false;
    if (state.pdfPanning) endPdfPan();
    applyPdfPanCursor(false);
  });
  if (els.pdfChromeToggle) els.pdfChromeToggle.addEventListener("click", () => setPdfChromeHidden(true));
  if (els.pdfChromeRestore) els.pdfChromeRestore.addEventListener("click", () => setPdfChromeHidden(false));
  if (els.topbarFoldBtn) els.topbarFoldBtn.addEventListener("click", () => setTopbarFolded(true));
  if (els.topbarRestore) els.topbarRestore.addEventListener("click", () => setTopbarFolded(false));
  if (els.themeToggleBtn) els.themeToggleBtn.addEventListener("click", () => setDarkMode(!state.darkMode));
  if (els.pdfViewport) {
    let minimapRaf = 0;
    els.pdfViewport.addEventListener("scroll", () => {
      if (minimapRaf) return;
      minimapRaf = requestAnimationFrame(() => {
        minimapRaf = 0;
        updateMinimapActive();
      });
    });
  }
  applyPdfLayout();
  applyMinimapVisibility();
  els.pdfPages.addEventListener("mouseup", handlePdfMouseUp);
  els.pdfPages.addEventListener("click", onHighlightClick);
  els.pdfPages.addEventListener("contextmenu", onHighlightContextMenu);
  els.selHighlightBtn.addEventListener("click", () => highlightSelection().catch(console.error));
  els.selAskBtn.addEventListener("click", askFromSelection);
  els.selectionToolbar.querySelectorAll(".hl-color").forEach((btn) => {
    btn.addEventListener("mousedown", (event) => {
      event.preventDefault(); // keep the current text selection alive
      pdfSelColor = btn.dataset.color;
      localStorage.setItem("hlColor", pdfSelColor);
      if (state.pendingSelection) state.pendingSelection.color = pdfSelColor;
      syncSelColorButtons(els.selectionToolbar);
      // Clicking a color swatch highlights the selection immediately in that color.
      highlightSelection().catch(console.error);
    });
  });
  els.highlightMenu.querySelectorAll(".hl-color").forEach((btn) => {
    btn.addEventListener("click", () => {
      recolorActiveHighlight(btn.dataset.color).catch(console.error);
      hideHighlightMenu();
    });
  });
  if (els.hlGotoNodeBtn) {
    els.hlGotoNodeBtn.addEventListener("click", () => {
      const hl = highlightById(state.activeHighlightId);
      hideHighlightMenu();
      if (hl && hl.node_id && state.nodeById.has(hl.node_id)) {
        if (!state.paneOpen.tree) setPaneOpen("tree", true);
        selectNode(hl.node_id);
        requestAnimationFrame(() => centerOnNode(hl.node_id));
      }
    });
  }
  if (els.hlNoteBtn) {
    els.hlNoteBtn.addEventListener("click", () => {
      const hl = highlightById(state.activeHighlightId);
      hideHighlightMenu();
      openHighlightNote(hl);
    });
  }
  els.hlDeleteBtn.addEventListener("click", () => {
    deleteActiveHighlight().catch(console.error);
    hideHighlightMenu();
  });
  document.addEventListener("click", (event) => {
    if (!els.highlightMenu.hidden && !els.highlightMenu.contains(event.target) && !event.target.closest(".pdf-hl")) {
      hideHighlightMenu();
    }
    if (!els.selectionToolbar.hidden && !els.selectionToolbar.contains(event.target)) {
      const sel = window.getSelection();
      if (!sel || sel.isCollapsed) hideSelectionToolbar();
    }
  });

  // ── Pane show/hide and PDF-width drag ──
  els.togglePdfBtn.addEventListener("click", () => setPaneOpen("pdf", !state.paneOpen.pdf));
  els.toggleTreeBtn.addEventListener("click", () => setPaneOpen("tree", !state.paneOpen.tree));
  els.toggleChatBtn.addEventListener("click", () => setPaneOpen("chat", !state.paneOpen.chat));
  els.toggleNotesBtn.addEventListener("click", () => setPaneOpen("notes", !state.paneOpen.notes));
  document.querySelectorAll(".pane-collapse").forEach((btn) => {
    btn.addEventListener("click", () => setPaneOpen(btn.dataset.pane, false));
  });
  document.querySelectorAll(".pane-rail").forEach((rail) => {
    rail.addEventListener("click", () => setPaneOpen(rail.dataset.pane, true));
  });
  els.pdfResizeHandle.addEventListener("pointerdown", (event) => {
    startPdfResize(event);
    els.pdfResizeHandle.setPointerCapture(event.pointerId);
  });
  window.addEventListener("pointermove", movePdfResize);
  window.addEventListener("pointerup", stopPdfResize);

  els.emptyState.addEventListener("click", () => {
    els.promptInput.focus();
  });
  els.refreshBtn.addEventListener("click", () => {
    applyRoute().catch(console.error);
  });

  if (els.miniMap) {
    let dragging = false;
    const moveViewportTo = (clientX, clientY) => {
      const geo = miniMapGeometry();
      if (!geo.scale) return;
      const rect = els.miniMap.getBoundingClientRect();
      const mx = clientX - rect.left;
      const my = clientY - rect.top;
      const treeX = (mx - geo.tx) / geo.scale;
      const treeY = (my - geo.ty) / geo.scale;
      const host = els.canvasHost.getBoundingClientRect();
      state.transform.x = host.width / 2 - treeX * state.transform.k;
      state.transform.y = host.height / 2 - treeY * state.transform.k;
      applyTransform();
      renderMiniMap();
    };
    els.miniMap.addEventListener("pointerdown", (event) => {
      event.preventDefault();
      dragging = true;
      els.miniMap.setPointerCapture(event.pointerId);
      els.miniMap.classList.add("dragging");
      moveViewportTo(event.clientX, event.clientY);
    });
    els.miniMap.addEventListener("pointermove", (event) => {
      if (!dragging) return;
      moveViewportTo(event.clientX, event.clientY);
    });
    const endDrag = (event) => {
      if (!dragging) return;
      dragging = false;
      els.miniMap.classList.remove("dragging");
      try { els.miniMap.releasePointerCapture(event.pointerId); } catch {}
    };
    els.miniMap.addEventListener("pointerup", endDrag);
    els.miniMap.addEventListener("pointercancel", endDrag);
  }
  els.focusBtn.addEventListener("click", focusSelected);
  els.zoomInBtn.addEventListener("click", () => {
    const rect = els.canvasHost.getBoundingClientRect();
    zoomAt(1.16, rect.left + rect.width / 2, rect.top + rect.height / 2);
  });
  els.zoomOutBtn.addEventListener("click", () => {
    const rect = els.canvasHost.getBoundingClientRect();
    zoomAt(0.86, rect.left + rect.width / 2, rect.top + rect.height / 2);
  });
  els.renameBtn.addEventListener("click", renameSelected);
  els.deleteBtn.addEventListener("click", deleteSelected);
  els.exportBtn.addEventListener("click", exportSelected);

  els.eventsDownloadBtn.addEventListener("click", downloadEventsJson);
  els.eventsCopyBtn.addEventListener("click", copyEventsJson);
  els.eventsCloseBtn.addEventListener("click", closeEventsModal);
  els.eventsModal.addEventListener("click", (event) => {
    if (event.target.closest("[data-events-close]")) closeEventsModal();
  });

  els.answerDownloadBtn.addEventListener("click", downloadAnswerText);
  els.answerCopyBtn.addEventListener("click", copyAnswerText);
  els.answerCloseBtn.addEventListener("click", closeAnswerModal);
  els.answerModal.addEventListener("click", (event) => {
    if (event.target.closest("[data-answer-close]")) closeAnswerModal();
  });

  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      if (!els.eventsModal.hidden) closeEventsModal();
      if (!els.answerModal.hidden) closeAnswerModal();
    }
  });

  els.treeSvg.addEventListener("wheel", (event) => {
    event.preventDefault();
    // Trackpads fire many wheel events per gesture with small deltaY each;
    // map magnitude → factor so the gesture feels continuous instead of stepping.
    const dy = Math.max(-80, Math.min(80, event.deltaY));
    const factor = Math.exp(-dy * 0.0035);
    zoomAt(factor, event.clientX, event.clientY);
  }, { passive: false });

  if (els.nodeNotePreview) {
    els.nodeNotePreview.addEventListener("mouseenter", cancelNodeNotePreviewHide);
    els.nodeNotePreview.addEventListener("mouseleave", hideNodeNotePreviewImmediate);
  }
  els.treeSvg.addEventListener("pointerdown", (event) => {
    if (event.target.closest && event.target.closest(".node-card")) return;
    state.dragging = true;
    state.dragStart = {
      x: event.clientX,
      y: event.clientY,
      tx: state.transform.x,
      ty: state.transform.y,
    };
    els.treeSvg.setPointerCapture(event.pointerId);
  });
  els.treeSvg.addEventListener("pointermove", (event) => {
    if (!state.dragging || !state.dragStart) return;
    state.transform.x = state.dragStart.tx + event.clientX - state.dragStart.x;
    state.transform.y = state.dragStart.ty + event.clientY - state.dragStart.y;
    applyTransform();
    renderMiniMap();
  });
  els.treeSvg.addEventListener("pointerup", (event) => {
    state.dragging = false;
    state.dragStart = null;
    try {
      els.treeSvg.releasePointerCapture(event.pointerId);
    } catch {
      // Pointer capture may already be released by the browser.
    }
  });
  window.addEventListener("resize", () => {
    applySidePanelWidth(state.sidePanelWidth);
    renderMiniMap();
  });
}

initSidePanelWidth();
initNotesPanelWidth();
initPdfPaneWidth();
applyPdfChrome();
applyTopbarFold();
applyDarkMode();
wireEvents();
renderPanes();

// ── Authentication ─────────────────────────────────────────────────────

let authEnabled = false;
let authenticated = false;

async function checkAuthStatus() {
  try {
    const response = await fetch("/api/auth/status");
    const data = await response.json();
    authEnabled = data.auth_enabled;
    // Native macOS app: "local" is answered server-side (no bridge) — see app/desktop.py.
    state.desktopMode = !!data.desktop;

    if (authEnabled) {
      await verifyAuthentication();
    }
  } catch (err) {
    console.error("Failed to check auth status:", err);
  }
}

async function verifyAuthentication() {
  try {
    const response = await fetch("/api/auth/verify");
    const data = await response.json();
    authenticated = data.authenticated;
    
    if (!authenticated) {
      showLoginScreen();
    }
  } catch (err) {
    console.error("Failed to verify authentication:", err);
    authenticated = false;
    showLoginScreen();
  }
}

function showLoginScreen() {
  const loginScreen = document.getElementById("loginScreen");
  const appContent = document.getElementById("appContent");
  const logoutBtn = document.getElementById("logoutBtn");
  if (loginScreen && appContent) {
    loginScreen.style.display = "flex";
    appContent.style.display = "none";
  }
  if (logoutBtn) {
    logoutBtn.style.display = "none";
  }
}

function hideLoginScreen() {
  const loginScreen = document.getElementById("loginScreen");
  const appContent = document.getElementById("appContent");
  const logoutBtn = document.getElementById("logoutBtn");
  if (loginScreen && appContent) {
    loginScreen.style.display = "none";
    appContent.style.display = "block";
  }
  if (logoutBtn && authEnabled) {
    logoutBtn.style.display = "block";
  }
}

async function handleLogin(event) {
  event.preventDefault();
  
  const email = document.getElementById("loginEmail").value.trim();
  const password = document.getElementById("loginPassword").value.trim();
  const errorDiv = document.getElementById("loginError");
  const submitBtn = document.getElementById("loginSubmitBtn");
  
  if (!email || !password) {
    errorDiv.textContent = "Email and password are required";
    errorDiv.style.display = "block";
    return;
  }
  
  submitBtn.disabled = true;
  submitBtn.textContent = "Signing in...";
  errorDiv.style.display = "none";
  
  try {
    const response = await fetch("/api/auth/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ email, password }),
    });
    
    if (!response.ok) {
      const data = await response.json();
      throw new Error(data.detail || "Login failed");
    }
    
    authenticated = true;
    hideLoginScreen();
    document.getElementById("loginEmail").value = "";
    document.getElementById("loginPassword").value = "";
    
    // Initialize the app now that the user is authenticated
    await setupApp();
  } catch (err) {
    errorDiv.textContent = err.message || "Login failed. Please check your credentials.";
    errorDiv.style.display = "block";
  } finally {
    submitBtn.disabled = false;
    submitBtn.textContent = "Sign In";
  }
}

async function handleLogout() {
  try {
    await fetch("/api/auth/logout", { method: "POST" });
    authenticated = false;
    showLoginScreen();
    document.getElementById("loginEmail").value = "";
    document.getElementById("loginPassword").value = "";
  } catch (err) {
    console.error("Logout failed:", err);
  }
}

// ── Time tracking: passive reading + Pomodoro focus intervals ──────────────
// A "session" is one contiguous counted interval for the current document. The client owns a
// monotonic activeSeconds counter that advances only while the reader is genuinely in use
// (tab visible + window focused + recent input, and not idle); it is flushed to the server,
// which stores the max it sees (robust to dropped/stale beats). Idle grace is trimmed so
// staring-away time doesn't stick. Pomodoro work (phase 4) flips `mode` to relax the
// input requirement during a focus sprint and tags the interval as kind "pomodoro".

const TT_IDLE_MS = 120000; // no input for this long while focused → stop counting (idle)
const TT_BEAT_MS = 20000; // how often to flush activeSeconds to the server
const TT_IDLE_SECONDS = Math.round(TT_IDLE_MS / 1000);

const tt = {
  docId: null,
  sessionId: null,
  kind: "passive",
  mode: "passive", // "passive" | "pomodoro"
  activeSeconds: 0,
  lastBeatSeconds: 0,
  lastInputAt: Date.now(),
  wasLive: false,
  starting: false,
  tickTimer: null,
  beatTimer: null,
};

function ttMarkInput() {
  tt.lastInputAt = Date.now();
}

// Is the reader genuinely in use right now? Passive mode needs recent input; a Pomodoro work
// sprint counts through quiet reading but still pauses when you leave the tab.
function ttIsLive() {
  if (!tt.sessionId) return false;
  if (document.visibilityState !== "visible") return false;
  if (!document.hasFocus()) return false;
  if (tt.mode === "pomodoro") return true;
  return Date.now() - tt.lastInputAt < TT_IDLE_MS;
}

function ttTick() {
  const live = ttIsLive();
  if (live) {
    tt.activeSeconds += 1;
  } else if (tt.wasLive && tt.mode === "passive") {
    // Live→idle transition. If it was the idle timeout (still visible + focused, just no
    // input), trim the grace window we counted since the last input so it doesn't count.
    if (document.visibilityState === "visible" && document.hasFocus()) {
      const grace = Math.min(TT_IDLE_SECONDS, Math.round((Date.now() - tt.lastInputAt) / 1000));
      tt.activeSeconds = Math.max(0, tt.activeSeconds - grace);
    }
  }
  tt.wasLive = live;
}

function ttClearTimers() {
  if (tt.tickTimer) clearInterval(tt.tickTimer);
  if (tt.beatTimer) clearInterval(tt.beatTimer);
  tt.tickTimer = null;
  tt.beatTimer = null;
}

function ttStartTimers() {
  ttClearTimers();
  tt.tickTimer = setInterval(ttTick, 1000);
  tt.beatTimer = setInterval(ttBeat, TT_BEAT_MS);
}

async function ttBeat() {
  if (!tt.sessionId || tt.activeSeconds === tt.lastBeatSeconds) return;
  const secs = tt.activeSeconds;
  try {
    await fetch(`/api/sessions/${tt.sessionId}/beat`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ active_seconds: secs }),
    });
    tt.lastBeatSeconds = secs;
  } catch {}
}

async function ttOpenSession(docId, kind) {
  tt.starting = true;
  try {
    const res = await fetch(`/api/documents/${docId}/sessions`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ kind }),
    });
    if (!res.ok) throw new Error(`start ${res.status}`);
    const data = await res.json();
    tt.sessionId = data.session.id;
    tt.docId = docId;
    tt.kind = kind;
    tt.activeSeconds = 0;
    tt.lastBeatSeconds = 0;
    tt.lastInputAt = Date.now();
    tt.wasLive = false;
  } catch (err) {
    console.error("time: open session", err);
    tt.sessionId = null;
  } finally {
    tt.starting = false;
  }
}

// Close the open session (async flush). Safe to call when nothing is open.
async function ttStop() {
  ttClearTimers();
  const sid = tt.sessionId;
  const secs = tt.activeSeconds;
  tt.sessionId = null;
  tt.docId = null;
  tt.mode = "passive";
  if (!sid) return;
  try {
    await fetch(`/api/sessions/${sid}/stop`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ active_seconds: secs }),
    });
  } catch {}
}

// Begin (or switch to) passive tracking for a document. Called whenever a doc becomes active.
async function timeTrackStart(docId) {
  if (!docId) return;
  if (tt.docId === docId && tt.sessionId) return; // already tracking this doc
  await ttStop();
  tt.mode = "passive";
  await ttOpenSession(docId, "passive");
  if (tt.sessionId) ttStartTimers();
}

// Reopen the current document's session under a different kind ("passive" ↔ "pomodoro"),
// preserving which document is tracked. Used by the Pomodoro widget at phase transitions.
async function ttSwitchKind(kind) {
  const docId = tt.docId || state.currentDocId;
  if (!docId) return;
  const desiredMode = kind === "pomodoro" ? "pomodoro" : "passive";
  if (tt.sessionId && tt.docId === docId && tt.mode === desiredMode) return; // already right
  await ttStop();
  tt.mode = desiredMode;
  await ttOpenSession(docId, kind);
  if (tt.sessionId) ttStartTimers();
}

// Final flush on tab close / reload — fetch won't survive unload, so use sendBeacon.
function ttFlushOnUnload() {
  if (!tt.sessionId) return;
  try {
    const blob = new Blob([JSON.stringify({ active_seconds: tt.activeSeconds })], {
      type: "application/json",
    });
    navigator.sendBeacon(`/api/sessions/${tt.sessionId}/stop`, blob);
    tt.sessionId = null;
  } catch {}
}

let ttInitialized = false;
function ttInit() {
  if (ttInitialized) return;
  ttInitialized = true;
  // Any of these count as "still reading" and refresh the idle clock.
  for (const ev of ["pointerdown", "pointermove", "keydown", "wheel", "scroll"]) {
    window.addEventListener(ev, ttMarkInput, { passive: true, capture: true });
  }
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") ttMarkInput();
    else ttBeat(); // flush the latest before the tab goes background
  });
  window.addEventListener("focus", ttMarkInput);
  window.addEventListener("blur", ttBeat);
  window.addEventListener("pagehide", ttFlushOnUnload);
}

// ── Pomodoro (classic, configurable) ───────────────────────────────────────
// A focus timer that cycles work → short break → (every `interval` pomodoros) long break.
// Durations and auto-start/sound are user config in localStorage. The countdown is driven by
// an absolute end timestamp (not a tick count) so it stays correct in a throttled background
// tab. Running a WORK phase in the reader attributes time to the current paper as kind
// "pomodoro" (via ttSwitchKind); breaks are not counted; stopping resumes passive reading.

const POMO_DEFAULTS = {
  work: 25,
  short: 5,
  long: 15,
  interval: 4, // long break after this many work pomodoros
  autoStartBreaks: true,
  autoStartWork: false,
  sound: true,
};

function loadPomoConfig() {
  try {
    const raw = JSON.parse(localStorage.getItem("pomodoroConfig") || "{}");
    const cfg = { ...POMO_DEFAULTS, ...(raw && typeof raw === "object" ? raw : {}) };
    for (const k of ["work", "short", "long", "interval"]) {
      cfg[k] = Math.max(1, Math.min(180, Math.round(Number(cfg[k]) || POMO_DEFAULTS[k])));
    }
    cfg.autoStartBreaks = !!cfg.autoStartBreaks;
    cfg.autoStartWork = !!cfg.autoStartWork;
    cfg.sound = !!cfg.sound;
    return cfg;
  } catch {
    return { ...POMO_DEFAULTS };
  }
}

function savePomoConfig() {
  try {
    localStorage.setItem("pomodoroConfig", JSON.stringify(pomo.config));
  } catch {}
}

const POMO_LABELS = { work: "Focus", short: "Short break", long: "Long break" };

const pomo = {
  config: loadPomoConfig(),
  phase: "work", // "work" | "short" | "long"
  running: false,
  // "Engaged": the user has explicitly started a focus session and not yet stopped/reset it.
  // While engaged, the automatic passive tracker stays fully off (focus, breaks, and pauses)
  // so the two never run at once — a focus phase logs as "pomodoro", everything else logs
  // nothing. Disengaging (reset/stop) hands timekeeping back to passive reading.
  active: false,
  remaining: 0, // seconds left in the current phase
  endsAt: 0, // epoch ms the phase ends at (while running)
  completed: 0, // work pomodoros finished in this cycle
  open: localStorage.getItem("pomodoroOpen") === "1",
  settingsOpen: false,
  timer: null,
  el: null,
  // Quick-start popover (anchored under the reader's ⏱ toolbar button).
  launcher: null,
  launcherOpen: false,
  launchFocus: 0, // pending focus minutes selected in the popover
  launchBreak: 0, // pending short-break minutes selected in the popover
};

function pomoPhaseSeconds(phase) {
  return pomo.config[phase === "work" ? "work" : phase] * 60;
}

function pomoFmt(secs) {
  const s = Math.max(0, Math.round(secs));
  const m = Math.floor(s / 60);
  const r = s % 60;
  return `${String(m).padStart(2, "0")}:${String(r).padStart(2, "0")}`;
}

// Keep the time tracker in step with the current Pomodoro state.
function pomoSyncTracker() {
  if (state.view !== "reader" || !state.currentDocId) return;
  if (pomo.active) {
    // A manual focus session is engaged → auto passive tracking stays off until it ends.
    if (pomo.running && pomo.phase === "work") {
      ttSwitchKind("pomodoro").catch(console.error);
    } else {
      ttStop().catch(console.error); // break or paused — log nothing, don't resume passive
    }
  } else {
    timeTrackStart(state.currentDocId).catch(console.error); // no session → passive reading
  }
}

function pomoStart() {
  if (pomo.running) return;
  if (pomo.remaining <= 0) pomo.remaining = pomoPhaseSeconds(pomo.phase);
  pomo.active = true; // starting engages the session (suspends auto-tracking)
  pomo.running = true;
  pomo.endsAt = Date.now() + pomo.remaining * 1000;
  pomoRunTimer();
  pomoSyncTracker();
  renderPomodoro();
  renderLauncher();
}

function pomoPause() {
  if (!pomo.running) return;
  pomo.remaining = Math.max(0, Math.round((pomo.endsAt - Date.now()) / 1000));
  pomo.running = false;
  // Stays engaged while paused — auto-tracking remains off until an explicit stop/reset.
  pomoStopTimer();
  pomoSyncTracker();
  renderPomodoro();
  renderLauncher();
}

// Stop and disengage the session. Hands timekeeping back to passive reading.
function pomoReset() {
  pomo.running = false;
  pomo.active = false;
  pomo.phase = "work";
  pomo.completed = 0;
  pomo.remaining = pomoPhaseSeconds("work");
  pomoStopTimer();
  pomoSyncTracker();
  renderPomodoro();
  renderLauncher();
}

// Advance to the next phase without finishing the current one (user "skip").
function pomoSkip() {
  pomoAdvance(false);
}

function pomoAdvance(completedNaturally) {
  const wasWork = pomo.phase === "work";
  if (wasWork && completedNaturally) pomo.completed += 1;
  if (wasWork) {
    const dueLong = pomo.completed > 0 && pomo.completed % pomo.config.interval === 0;
    pomo.phase = dueLong ? "long" : "short";
  } else {
    pomo.phase = "work";
  }
  pomo.remaining = pomoPhaseSeconds(pomo.phase);
  const autoStart = pomo.phase === "work" ? pomo.config.autoStartWork : pomo.config.autoStartBreaks;
  pomo.running = false;
  pomoStopTimer();
  if (autoStart) {
    pomoStart();
  } else {
    pomoSyncTracker();
    renderPomodoro();
    renderLauncher();
  }
}

function pomoRunTimer() {
  pomoStopTimer();
  pomo.timer = setInterval(() => {
    pomo.remaining = Math.max(0, Math.round((pomo.endsAt - Date.now()) / 1000));
    if (pomo.remaining <= 0) {
      pomoPhaseComplete();
    } else {
      renderPomodoro();
      if (pomo.launcherOpen) renderLauncher(); // keep the popover's live time in sync
    }
  }, 1000);
}

function pomoStopTimer() {
  if (pomo.timer) clearInterval(pomo.timer);
  pomo.timer = null;
}

function pomoPhaseComplete() {
  pomoStopTimer();
  const finished = pomo.phase;
  pomoChime();
  pomoNotify(finished);
  pomoAdvance(true);
}

// A short two-tone chime via the Web Audio API (no asset needed). Silent if config.sound off.
function pomoChime() {
  if (!pomo.config.sound) return;
  try {
    const Ctx = window.AudioContext || window.webkitAudioContext;
    if (!Ctx) return;
    const ctx = new Ctx();
    const notes = pomo.phase === "work" ? [660, 880] : [880, 660];
    notes.forEach((freq, i) => {
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.frequency.value = freq;
      osc.type = "sine";
      const t = ctx.currentTime + i * 0.18;
      gain.gain.setValueAtTime(0.0001, t);
      gain.gain.exponentialRampToValueAtTime(0.25, t + 0.02);
      gain.gain.exponentialRampToValueAtTime(0.0001, t + 0.16);
      osc.connect(gain).connect(ctx.destination);
      osc.start(t);
      osc.stop(t + 0.18);
    });
    setTimeout(() => ctx.close().catch(() => {}), 800);
  } catch {}
}

function pomoNotify(finishedPhase) {
  const next = pomo.phase;
  const msg =
    finishedPhase === "work"
      ? `Focus done — time for a ${next === "long" ? "long" : "short"} break.`
      : "Break over — back to focus.";
  try {
    if ("Notification" in window && Notification.permission === "granted") {
      new Notification("Pomodoro", { body: msg });
    }
  } catch {}
  // No desktop notification permission → the chime and the widget advancing to the next
  // phase are the cue (a blocking alert would interrupt a focus session).
}

function pomoMaybeAskNotify() {
  try {
    if ("Notification" in window && Notification.permission === "default") {
      Notification.requestPermission().catch(() => {});
    }
  } catch {}
}

// ── Quick-start popover (⏱ toolbar button) ─────────────────────────────────

const POMO_FOCUS_PRESETS = [15, 25, 45, 50];
const pomoClampMin = (v) => Math.max(1, Math.min(180, Math.round(Number(v) || 0)));

// Begin a fresh manual focus session with the chosen focus/break lengths. These override the
// stored defaults (and persist), then the classic cycle runs with them.
function pomoStartManual(focusMin, breakMin) {
  pomo.config.work = pomoClampMin(focusMin) || POMO_DEFAULTS.work;
  if (breakMin) pomo.config.short = pomoClampMin(breakMin) || POMO_DEFAULTS.short;
  savePomoConfig();
  pomoStopTimer();
  pomo.phase = "work";
  pomo.completed = 0;
  pomo.running = false;
  pomo.remaining = pomoPhaseSeconds("work");
  pomo.open = true; // reveal the floating widget so the live countdown has a home
  try {
    localStorage.setItem("pomodoroOpen", "1");
  } catch {}
  pomoMaybeAskNotify();
  pomoStart(); // engages + runs
  pomoCloseLauncher();
}

function pomoToggleLauncher() {
  pomo.launcherOpen = !pomo.launcherOpen;
  if (pomo.launcherOpen) {
    pomo.launchFocus = pomo.config.work;
    pomo.launchBreak = pomo.config.short;
    pomoMaybeAskNotify();
  }
  renderLauncher();
}

function pomoCloseLauncher() {
  if (!pomo.launcherOpen) return;
  pomo.launcherOpen = false;
  renderLauncher();
}

function renderLauncher() {
  const el = pomo.launcher;
  if (!el) return;
  if (!pomo.launcherOpen || state.view !== "reader") {
    el.hidden = true;
    return;
  }
  el.hidden = false;

  // Anchor the popover just under the ⏱ button, right-aligned to it, kept within the viewport.
  const btn = els.pdfTimerBtn;
  if (btn) {
    const r = btn.getBoundingClientRect();
    const width = 236;
    let left = Math.min(r.right - width, window.innerWidth - width - 8);
    left = Math.max(8, left);
    el.style.left = `${left}px`;
    el.style.top = `${r.bottom + 8}px`;
  }

  if (pomo.active) {
    // A session is engaged — the popover doubles as a quick control.
    const liveRemaining = pomo.running
      ? Math.max(0, Math.round((pomo.endsAt - Date.now()) / 1000))
      : pomo.remaining;
    el.innerHTML = `
      <div class="pomo-pop-status">
        <span class="pomo-pop-phase" data-phase="${pomo.phase}">${POMO_LABELS[pomo.phase]}</span>
        <span class="pomo-pop-time">${pomoFmt(liveRemaining)}</span>
      </div>
      <div class="pomo-pop-actions">
        ${pomo.running
          ? `<button type="button" class="pomo-btn primary" data-launch="pause">Pause</button>`
          : `<button type="button" class="pomo-btn primary" data-launch="resume">Resume</button>`}
        <button type="button" class="pomo-btn" data-launch="stop">Stop</button>
      </div>`;
    return;
  }

  const focus = pomo.launchFocus || pomo.config.work;
  const chips = POMO_FOCUS_PRESETS.map(
    (m) => `<button type="button" class="pomo-chip${m === focus ? " on" : ""}" data-focus="${m}">${m}</button>`
  ).join("");
  el.innerHTML = `
    <div class="pomo-pop-title">Start a focus session</div>
    <div class="pomo-pop-label">Focus (min)</div>
    <div class="pomo-chips">${chips}</div>
    <div class="pomo-pop-row">
      <label>Custom <input type="number" min="1" max="180" data-launch-focus value="${focus}"></label>
      <label>Break <input type="number" min="1" max="180" data-launch-break value="${pomo.launchBreak || pomo.config.short}"></label>
    </div>
    <button type="button" class="pomo-btn primary pomo-pop-start" data-launch="start">Start focus</button>`;
}

function pomoInit() {
  if (pomo.el) return;
  pomo.remaining = pomoPhaseSeconds("work");
  const el = document.createElement("div");
  el.className = "pomodoro";
  el.hidden = true;
  document.body.appendChild(el);
  pomo.el = el;
  el.addEventListener("click", (e) => {
    const action = e.target.closest("[data-pomo]")?.dataset.pomo;
    if (!action) return;
    if (action === "toggle-open") {
      pomo.open = !pomo.open;
      try {
        localStorage.setItem("pomodoroOpen", pomo.open ? "1" : "0");
      } catch {}
      if (pomo.open) pomoMaybeAskNotify();
    } else if (action === "start") {
      pomoMaybeAskNotify();
      pomoStart();
      return;
    } else if (action === "pause") {
      pomoPause();
      return;
    } else if (action === "skip") {
      pomoSkip();
      return;
    } else if (action === "reset") {
      pomoReset();
      return;
    } else if (action === "settings") {
      pomo.settingsOpen = !pomo.settingsOpen;
    }
    renderPomodoro();
  });
  el.addEventListener("change", (e) => {
    const field = e.target.dataset.pomoCfg;
    if (!field) return;
    if (e.target.type === "checkbox") {
      pomo.config[field] = e.target.checked;
    } else {
      const v = Math.max(1, Math.min(180, Math.round(Number(e.target.value) || POMO_DEFAULTS[field])));
      pomo.config[field] = v;
      e.target.value = v;
    }
    savePomoConfig();
    if (!pomo.running) {
      pomo.remaining = pomoPhaseSeconds(pomo.phase); // reflect new duration immediately
      renderPomodoro();
    }
  });

  // Quick-start popover, anchored under the reader's ⏱ toolbar button.
  const launcher = document.createElement("div");
  launcher.className = "pomo-launcher";
  launcher.hidden = true;
  document.body.appendChild(launcher);
  pomo.launcher = launcher;
  launcher.addEventListener("click", (e) => {
    const chip = e.target.closest("[data-focus]");
    if (chip) {
      pomo.launchFocus = Number(chip.dataset.focus);
      renderLauncher();
      return;
    }
    const action = e.target.closest("[data-launch]")?.dataset.launch;
    if (!action) return;
    if (action === "start") {
      const f = launcher.querySelector("[data-launch-focus]");
      const b = launcher.querySelector("[data-launch-break]");
      pomoStartManual(f ? f.value : pomo.config.work, b ? b.value : pomo.config.short);
    } else if (action === "pause") {
      pomoPause();
    } else if (action === "resume") {
      pomoStart();
    } else if (action === "stop") {
      pomoReset();
    }
  });
  launcher.addEventListener("input", (e) => {
    if (e.target.matches("[data-launch-focus]")) pomo.launchFocus = pomoClampMin(e.target.value);
    else if (e.target.matches("[data-launch-break]")) pomo.launchBreak = pomoClampMin(e.target.value);
  });
  // Dismiss on outside click or Esc.
  document.addEventListener("pointerdown", (e) => {
    if (!pomo.launcherOpen) return;
    if (launcher.contains(e.target) || (els.pdfTimerBtn && els.pdfTimerBtn.contains(e.target))) return;
    pomoCloseLauncher();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && pomo.launcherOpen) pomoCloseLauncher();
  });

  renderPomodoro();
}

function renderPomodoro() {
  const el = pomo.el;
  if (!el) return;
  const show = state.view === "reader";
  el.hidden = !show;
  // The ⏱ toolbar button lights up while a focus session is engaged.
  if (els.pdfTimerBtn) els.pdfTimerBtn.classList.toggle("active", !!pomo.active);
  if (!show) {
    renderLauncher(); // hides itself outside the reader
    return;
  }

  el.classList.toggle("open", pomo.open);
  el.classList.toggle("running", pomo.running);
  el.dataset.phase = pomo.phase;

  const liveRemaining = pomo.running
    ? Math.max(0, Math.round((pomo.endsAt - Date.now()) / 1000))
    : pomo.remaining;
  const label = POMO_LABELS[pomo.phase];
  // Filled dots = pomodoros done in the current cycle. On a long break the whole set is done.
  const inCycle = pomo.phase === "long" ? pomo.config.interval : pomo.completed % pomo.config.interval;
  const dots = Array.from({ length: pomo.config.interval }, (_, i) =>
    `<span class="pomo-dot${i < inCycle ? " on" : ""}"></span>`
  ).join("");

  if (!pomo.open) {
    el.innerHTML = `
      <button type="button" class="pomo-pill" data-pomo="toggle-open" title="Pomodoro">
        <span class="pomo-pill-dot"></span>
        <span class="pomo-pill-time">${pomoFmt(liveRemaining)}</span>
      </button>`;
    return;
  }

  const cfg = pomo.config;
  const settings = pomo.settingsOpen
    ? `
      <div class="pomo-settings">
        <label>Focus <input type="number" min="1" max="180" data-pomo-cfg="work" value="${cfg.work}"> min</label>
        <label>Short break <input type="number" min="1" max="180" data-pomo-cfg="short" value="${cfg.short}"> min</label>
        <label>Long break <input type="number" min="1" max="180" data-pomo-cfg="long" value="${cfg.long}"> min</label>
        <label>Long break every <input type="number" min="1" max="12" data-pomo-cfg="interval" value="${cfg.interval}"> pomodoros</label>
        <label class="pomo-check"><input type="checkbox" data-pomo-cfg="autoStartBreaks" ${cfg.autoStartBreaks ? "checked" : ""}> Auto-start breaks</label>
        <label class="pomo-check"><input type="checkbox" data-pomo-cfg="autoStartWork" ${cfg.autoStartWork ? "checked" : ""}> Auto-start focus</label>
        <label class="pomo-check"><input type="checkbox" data-pomo-cfg="sound" ${cfg.sound ? "checked" : ""}> Sound</label>
      </div>`
    : "";

  el.innerHTML = `
    <div class="pomo-head">
      <span class="pomo-phase">${label}</span>
      <button type="button" class="pomo-icon" data-pomo="settings" title="Settings">⚙</button>
      <button type="button" class="pomo-icon" data-pomo="toggle-open" title="Collapse">▾</button>
    </div>
    <div class="pomo-time">${pomoFmt(liveRemaining)}</div>
    <div class="pomo-dots">${dots}</div>
    <div class="pomo-controls">
      ${pomo.running
        ? `<button type="button" class="pomo-btn primary" data-pomo="pause">Pause</button>`
        : `<button type="button" class="pomo-btn primary" data-pomo="start">Start</button>`}
      <button type="button" class="pomo-btn" data-pomo="skip" title="Skip to next phase">Skip</button>
      <button type="button" class="pomo-btn" data-pomo="reset" title="Reset">Reset</button>
    </div>
    ${settings}`;
}

async function setupApp() {
  ttInit();
  pomoInit();
  try {
    // With no hash, restore the last location you were at; otherwise default to home.
    let delegatedToHashChange = false;
    if (!location.hash) {
      let last = "#/";
      try {
        last = localStorage.getItem("lastRoute") || "#/";
      } catch {}
      if (last && last !== "#/") {
        location.hash = last; // triggers hashchange → applyRoute
        delegatedToHashChange = true;
      }
    }
    if (!delegatedToHashChange) {
      await applyRoute();
      if (state.view === "reader" && state.nodes.length) focusDefault();
    }
  } catch (err) {
    console.error(err);
    navigate("home");
  }

  if (state.selectedBackend === "local") checkBridgeHealth();
  setInterval(pollIfNeeded, 2500);
}

// Initialize authentication on page load
document.addEventListener("DOMContentLoaded", async () => {
  // Setup login form and logout button handlers first
  const loginForm = document.getElementById("loginForm");
  if (loginForm) loginForm.addEventListener("submit", handleLogin);
  
  const logoutBtn = document.getElementById("logoutBtn");
  if (logoutBtn) logoutBtn.addEventListener("click", handleLogout);
  
  // Check authentication status
  await checkAuthStatus();
  
  if (authEnabled && authenticated) {
    // Auth is enabled and user is authenticated, load the app
    hideLoginScreen();
    setupApp();
  } else if (authEnabled) {
    // Auth is enabled but user is not authenticated, show login screen
    showLoginScreen();
  } else {
    // Auth is disabled, load the app
    hideLoginScreen();
    setupApp();
  }
});
