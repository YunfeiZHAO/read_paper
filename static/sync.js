// Google Drive sync & sharing UI. Loaded after app.js; uses its globals (state, els,
// highlightById, drawHighlightsForPage, parseRoute) where it needs the reader's state, and
// otherwise owns its own DOM (a top-bar pill, a sync panel, a share dialog).
(function () {
  "use strict";

  const syncState = { status: null, pollTimer: null, connecting: false };

  function h(tag, attrs = {}, ...children) {
    const el = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (v == null || v === false) continue;
      if (k === "class") el.className = v;
      else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
      else el.setAttribute(k, v === true ? "" : v);
    }
    for (const c of children.flat()) {
      if (c == null || c === false) continue;
      el.append(c instanceof Node ? c : document.createTextNode(String(c)));
    }
    return el;
  }

  async function api(method, url, body) {
    const res = await fetch(url, {
      method,
      headers: body ? { "Content-Type": "application/json" } : {},
      body: body ? JSON.stringify(body) : undefined,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || `Request failed (${res.status})`);
    return data;
  }

  function ago(iso) {
    if (!iso) return "never";
    const s = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000);
    if (s < 60) return "just now";
    if (s < 3600) return `${Math.round(s / 60)} min ago`;
    if (s < 86400) return `${Math.round(s / 3600)} h ago`;
    return new Date(iso).toLocaleDateString();
  }

  // app.js's in-page confirm (window.confirm is unreliable in the Mac web view / some browsers).
  function confirmBox(message) {
    return typeof showConfirmModal === "function" ? showConfirmModal(message) : Promise.resolve(window.confirm(message));
  }
  function alertBox(message) {
    if (typeof showConfirmModal === "function") showConfirmModal(message); else window.alert(message);
  }

  const ROLE_LABEL = { owner: "Owner", writer: "Can edit", reader: "Can view" };

  // ── top-bar pill ──
  const pill = h("button", { id: "syncPill", class: "sync-pill", type: "button", title: "Google Drive sync" }, "☁ Sync");
  pill.addEventListener("click", () => openPanel());
  const actions = document.querySelector(".topbar-actions");
  if (actions) actions.insertBefore(pill, document.getElementById("refreshBtn"));

  function renderPill() {
    const st = syncState.status;
    pill.classList.remove("ok", "busy", "err");
    if (!st || !st.connected) {
      pill.textContent = "☁ Sync";
      pill.title = "Sync with Google Drive";
      return;
    }
    if (st.last_error) {
      pill.classList.add("err");
      pill.textContent = "☁ Sync issue";
      pill.title = st.last_error;
    } else if (st.running || st.pending_changes > 0) {
      pill.classList.add("busy");
      pill.textContent = "☁ Syncing…";
      pill.title = `${st.pending_changes} change(s) waiting`;
    } else if (syncState.updatesWaiting) {
      pill.classList.add("busy");
      pill.textContent = "☁ Updates — press ↻";
      pill.title = "Changes from another device arrived; press ↻ to show them";
    } else {
      pill.classList.add("ok");
      pill.textContent = "☁ Synced";
      pill.title = `Synced ${ago(st.last_sync_at)} as ${st.email}`;
    }
  }

  async function refreshStatus() {
    const before = syncState.status && syncState.status.remote_generation;
    try {
      syncState.status = await api("GET", "/api/sync/status");
    } catch (_) {
      return syncState.status;
    }
    // Another device's changes just landed: reload the current view (same as the ↻ button).
    // Lists refresh by themselves; the reader only gets a hint so an open note or a scroll
    // position is never yanked away mid-read.
    if (before != null && syncState.status.remote_generation > before) {
      let view = "home";
      try { view = parseRoute().view; } catch (_) {}
      if (view === "reader") syncState.updatesWaiting = true;
      else document.getElementById("refreshBtn")?.click();
    }
    renderPill();
    renderWorkspaceBadge();
    if (!modal.hidden && modal.dataset.kind === "panel") renderPanel();
    return syncState.status;
  }

  function schedulePoll() {
    clearTimeout(syncState.pollTimer);
    const fast = syncState.connecting || (syncState.status && (syncState.status.running || syncState.status.pending_changes));
    syncState.pollTimer = setTimeout(async () => {
      await refreshStatus();
      if (syncState.connecting && syncState.status && syncState.status.connected) syncState.connecting = false;
      schedulePoll();
    }, fast ? 2000 : 30000);
  }

  // ── modal shell ──
  const modal = h("div", { class: "sync-modal", hidden: true, role: "dialog", "aria-modal": "true" });
  const card = h("div", { class: "sync-card" });
  modal.append(h("div", { class: "sync-backdrop", onclick: closeModal }), card);
  document.body.append(modal);
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !modal.hidden) closeModal(); });

  function closeModal() { modal.hidden = true; }
  function showModal(kind, title, ...content) {
    modal.dataset.kind = kind;
    card.replaceChildren(
      h("div", { class: "sync-head" },
        h("div", { class: "sync-title" }, title),
        h("button", { class: "sync-close", type: "button", "aria-label": "Close", onclick: closeModal }, "✕")),
      ...content.filter((c) => c != null && c !== false),
    );
    modal.hidden = false;
  }
  function errorLine(err) { return h("p", { class: "sync-error" }, err.message || String(err)); }

  // ── sync panel ──
  async function openPanel() {
    await refreshStatus();
    renderPanel();
  }

  function renderPanel() {
    const st = syncState.status || {};
    if (!st.configured) {
      return showModal("panel", "Google Drive sync",
        h("p", {}, "Sync isn't set up on this installation yet."),
        h("p", { class: "sync-muted" }, "Set GOOGLE_OAUTH_CLIENT_ID and GOOGLE_OAUTH_CLIENT_SECRET (see docs/sync-plan.md), then restart."));
    }
    if (!st.connected) {
      return showModal("panel", "Google Drive sync",
        h("p", {}, "Keep your workspaces — PDFs, highlights, questions and notes — in your own Google Drive, and use them on every device signed in to the same account."),
        h("p", { class: "sync-muted" }, "API keys and run logs stay on this device."),
        h("div", { class: "sync-actions" },
          h("button", { class: "ws-btn primary", type: "button", onclick: connect },
            syncState.connecting ? "Waiting for Google…" : "Connect Google Drive")));
    }
    const links = st.links || [];
    const linkList = h("ul", { class: "sync-list" },
      links.length ? links.map((l) => h("li", {},
        h("div", { class: "sync-row-main" },
          h("strong", {}, l.title || "(removed workspace)"),
          h("span", { class: "sync-muted" }, `${ROLE_LABEL[l.role] || l.role}${l.joined ? ` · shared by ${l.owner_email || "someone"}` : ""}`),
          l.last_error ? h("span", { class: "sync-error" }, l.last_error) : h("span", { class: "sync-muted" }, `synced ${ago(l.last_sync_at)}`)),
        h("button", {
          class: "ws-btn", type: "button",
          title: l.joined ? "Remove this shared workspace from this device" : "Keep it local and stop syncing",
          onclick: () => unlink(l),
        }, l.joined ? "Leave" : "Stop syncing"),
      )) : h("li", { class: "sync-muted" }, "No workspaces synced yet."));

    const sharedBox = h("div", { class: "sync-shared" }, h("p", { class: "sync-muted" }, "Loading…"));
    const joinInput = h("input", { class: "app-dialog-input", type: "url", placeholder: "Paste a Google Drive folder link" });
    showModal("panel", "Google Drive sync",
      h("p", {}, "Signed in as ", h("strong", {}, st.email), h("span", { class: "sync-muted" }, ` · this device: ${st.device_name || st.device_id}`)),
      h("p", { class: st.last_error ? "sync-error" : "sync-muted" },
        st.last_error ? st.last_error : `Last sync ${ago(st.last_sync_at)}${st.pending_changes ? ` · ${st.pending_changes} change(s) waiting` : ""}`),
      h("div", { class: "sync-actions" },
        h("button", { class: "ws-btn primary", type: "button", onclick: syncNow }, st.running ? "Syncing…" : "Sync now"),
        h("button", { class: "ws-btn", type: "button", onclick: disconnect }, "Disconnect")),
      h("h3", { class: "sync-section" }, "Synced workspaces"),
      linkList,
      h("h3", { class: "sync-section" }, "Shared with me"),
      sharedBox,
      h("form", { class: "sync-join", onsubmit: (e) => { e.preventDefault(); join(joinInput.value); } },
        joinInput, h("button", { class: "ws-btn", type: "submit" }, "Open")),
      st.sharing_enabled ? null : h("p", { class: "sync-muted" },
        "Workspaces shared by other people need full Drive access (READPAPER_DRIVE_SHARING=1)."),
    );
    loadShared(sharedBox);
  }

  async function loadShared(box) {
    try {
      const { folders } = await api("GET", "/api/sync/shared");
      const pending = folders.filter((f) => !f.joined);
      box.replaceChildren(pending.length
        ? h("ul", { class: "sync-list" }, pending.map((f) => h("li", {},
            h("div", { class: "sync-row-main" },
              h("strong", {}, f.title),
              h("span", { class: "sync-muted" }, `from ${f.owner || "unknown"} · ${f.can_edit ? "can edit" : "can view"}`)),
            h("button", { class: "ws-btn primary", type: "button", onclick: () => join(f.folder_id) }, "Add"))))
        : h("p", { class: "sync-muted" }, "Nothing new shared with you."));
    } catch (err) {
      box.replaceChildren(h("p", { class: "sync-muted" }, err.message));
    }
  }

  async function connect() {
    try {
      const { auth_url } = await api("POST", "/api/sync/google/connect");
      syncState.connecting = true;
      // In the Mac app this opens the system browser (Google blocks sign-in in embedded views).
      window.open(auth_url, "_blank", "noopener");
      renderPanel();
      schedulePoll();
    } catch (err) {
      card.append(errorLine(err));
    }
  }

  async function syncNow() {
    try { syncState.status = await api("POST", "/api/sync/now"); } catch (err) { card.append(errorLine(err)); return; }
    renderPanel();
    schedulePoll();
  }

  async function disconnect() {
    if (!(await confirmBox("Disconnect Google Drive? Your workspaces stay on this device and in Drive; they just stop syncing."))) return;
    try { syncState.status = await api("POST", "/api/sync/disconnect"); } catch (err) { card.append(errorLine(err)); return; }
    renderPill();
    renderPanel();
  }

  async function unlink(link) {
    const msg = link.joined
      ? `Remove "${link.title}" from this device? It stays in ${link.owner_email || "the owner"}'s Drive.`
      : `Stop syncing "${link.title}"? It stays on this device and in Drive.`;
    if (!(await confirmBox(msg))) return;
    try { await api("DELETE", `/api/sync/workspaces/${link.workspace_id}/link`); } catch (err) { card.append(errorLine(err)); return; }
    await refreshStatus();
    if (link.joined && typeof parseRoute === "function" && parseRoute().wsId === link.workspace_id) location.hash = "#/";
  }

  async function join(folderOrLink) {
    const value = String(folderOrLink || "").trim();
    if (!value) return;
    try {
      await api("POST", "/api/sync/shared/join", value.includes("/") ? { link: value } : { folder_id: value });
    } catch (err) { card.append(errorLine(err)); return; }
    await refreshStatus();
    schedulePoll();
  }

  // ── share dialog (workspace screen) ──
  const shareBtn = h("button", { id: "wsShareBtn", class: "ws-btn", type: "button" }, "Share");
  shareBtn.addEventListener("click", () => openShare(currentWorkspaceId()));
  const wsActions = document.querySelector("#workspaceScreen .screen-head-actions");
  if (wsActions) wsActions.prepend(shareBtn);
  const roleBadge = h("span", { class: "sync-role-badge", hidden: true });
  const wsTitle = document.getElementById("wsTitle");
  if (wsTitle) wsTitle.after(roleBadge);

  function currentWorkspaceId() {
    try { return parseRoute().wsId || null; } catch (_) { return null; }
  }

  function linkFor(wsId) {
    return ((syncState.status && syncState.status.links) || []).find((l) => l.workspace_id === wsId) || null;
  }

  function renderWorkspaceBadge() {
    const link = linkFor(currentWorkspaceId());
    roleBadge.hidden = !link || link.role === "owner";
    if (link) roleBadge.textContent = link.role === "reader" ? `View only · shared by ${link.owner_email}` : `Shared by ${link.owner_email}`;
    shareBtn.hidden = !!(link && link.role === "reader");
  }
  window.addEventListener("hashchange", () => setTimeout(renderWorkspaceBadge, 0));
  document.getElementById("refreshBtn")?.addEventListener("click", () => {
    syncState.updatesWaiting = false;
    renderPill();
  });

  async function openShare(wsId) {
    if (!wsId) return;
    const st = await refreshStatus();
    if (!st || !st.connected) {
      return showModal("share", "Share workspace",
        h("p", {}, "Sharing works through Google Drive. Connect Drive first; this workspace will sync to a folder you can share."),
        h("div", { class: "sync-actions" }, h("button", { class: "ws-btn primary", type: "button", onclick: openPanel }, "Set up sync")));
    }
    if (!linkFor(wsId)) {
      return showModal("share", "Share workspace",
        h("p", {}, "This workspace isn't in Google Drive yet. It will be after the next sync."),
        h("div", { class: "sync-actions" }, h("button", { class: "ws-btn primary", type: "button", onclick: async () => { await syncNow(); openShare(wsId); } }, "Sync now")));
    }
    const list = h("ul", { class: "sync-list" }, h("li", { class: "sync-muted" }, "Loading…"));
    const email = h("input", { class: "app-dialog-input", type: "email", placeholder: "name@example.com", required: true });
    const role = h("select", { class: "app-dialog-input sync-role" },
      h("option", { value: "writer" }, "Can edit"), h("option", { value: "reader" }, "Can view"));
    const linkBox = h("div", { class: "sync-linkbox" });
    showModal("share", "Share workspace",
      h("form", { class: "sync-join", onsubmit: async (e) => {
        e.preventDefault();
        try { render(await api("POST", `/api/sync/workspaces/${wsId}/shares`, { email: email.value, role: role.value })); email.value = ""; }
        catch (err) { card.append(errorLine(err)); }
      } }, email, role, h("button", { class: "ws-btn primary", type: "submit" }, "Share")),
      h("p", { class: "sync-muted" }, "They get an email from Google Drive, then add it from Sync → Shared with me. Questions they ask use their own API key."),
      list,
      linkBox,
    );

    function render(data) {
      const perms = data.permissions || [];
      const anyone = perms.find((p) => p.type === "anyone");
      list.replaceChildren(...perms.filter((p) => p.type !== "anyone").map((p) => h("li", {},
        h("div", { class: "sync-row-main" },
          h("strong", {}, p.displayName || p.emailAddress || p.type),
          h("span", { class: "sync-muted" }, `${p.emailAddress || ""} · ${ROLE_LABEL[p.role] || p.role}`)),
        p.role === "owner" ? null : h("button", { class: "ws-btn", type: "button", onclick: async () => {
          try { render(await api("DELETE", `/api/sync/workspaces/${wsId}/shares/${p.id}`)); } catch (err) { card.append(errorLine(err)); }
        } }, "Remove"))));
      const url = data.folder_url;
      linkBox.replaceChildren(
        h("label", { class: "sync-check" },
          h("input", { type: "checkbox", checked: !!anyone, onchange: async (e) => {
            try {
              render(e.target.checked
                ? await api("POST", `/api/sync/workspaces/${wsId}/shares`, { anyone: true, role: "reader" })
                : await api("DELETE", `/api/sync/workspaces/${wsId}/shares/${anyone.id}`));
            } catch (err) { card.append(errorLine(err)); }
          } }),
          " Anyone with the link can view"),
        h("div", { class: "sync-join" },
          h("input", { class: "app-dialog-input", readonly: true, value: url }),
          h("button", { class: "ws-btn", type: "button", onclick: () => navigator.clipboard && navigator.clipboard.writeText(url) }, "Copy link")),
      );
    }
    try { render(await api("GET", `/api/sync/workspaces/${wsId}/shares`)); }
    catch (err) { list.replaceChildren(h("li", {}, errorLine(err))); }
  }

  // ── private / shared toggle in the highlight menu ──
  const menu = document.getElementById("highlightMenu");
  const visBtn = document.getElementById("hlVisibilityBtn");
  function activeHighlight() {
    try { return highlightById(state.activeHighlightId); } catch (_) { return null; }
  }
  if (menu && visBtn) {
    new MutationObserver(() => {
      if (menu.hidden) return;
      const hl = activeHighlight();
      visBtn.textContent = hl && hl.visibility === "private" ? "Make shared" : "Make private";
      visBtn.title = hl && hl.visibility === "private"
        ? "Collaborators will see this highlight and its note"
        : "Only you (on your devices) will see this highlight and its note";
    }).observe(menu, { attributes: true, attributeFilter: ["hidden"] });
    visBtn.addEventListener("click", async () => {
      const hl = activeHighlight();
      menu.hidden = true;
      if (!hl) return;
      const visibility = hl.visibility === "private" ? "shared" : "private";
      try {
        const data = await api("PATCH", `/api/highlights/${hl.id}`, { visibility });
        Object.assign(hl, data.highlight || { visibility });
        if (typeof drawHighlightsForPage === "function") drawHighlightsForPage(hl.page);
      } catch (err) { alertBox(err.message); }
    });
  }

  // Native shell hook: the Mac app calls this when the window becomes active.
  window.readpaperSyncNow = function () {
    if (syncState.status && syncState.status.connected) api("POST", "/api/sync/now").then(refreshStatus).catch(() => {});
  };
  window.readpaperOpenSync = openPanel;

  refreshStatus().then(schedulePoll);
})();
