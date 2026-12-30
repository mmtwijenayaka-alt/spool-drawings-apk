(() => {
  const SETTINGS_KEY = "spool_checker_settings_v1";

  const PAGE_SIZE = 100;
  let drawings = [];
  let filteredDrawings = [];
  let visibleCount = PAGE_SIZE;
  let cachedPdfMap = new Map();
  let currentDrawing = null;
  let currentBlobUrl = null;
  let currentPdfBase64 = null;

  const els = {
    connectionBadge: document.getElementById("connectionBadge"),
    syncCloudBtn: document.getElementById("syncCloudBtn"),
    downloadAllBtn: document.getElementById("downloadAllBtn"),
    settingsBtn: document.getElementById("settingsBtn"),
    syncProgressBanner: document.getElementById("syncProgressBanner"),
    syncProgressText: document.getElementById("syncProgressText"),
    syncProgressBar: document.getElementById("syncProgressBar"),
    statTotal: document.getElementById("statTotal"),
    statChecked: document.getElementById("statChecked"),
    statPending: document.getElementById("statPending"),
    statIssue: document.getElementById("statIssue"),
    statOffline: document.getElementById("statOffline"),
    searchInput: document.getElementById("searchInput"),
    folderFilter: document.getElementById("folderFilter"),
    statusFilter: document.getElementById("statusFilter"),
    emptyState: document.getElementById("emptyState"),
    drawingsList: document.getElementById("drawingsList"),
    viewerModal: document.getElementById("viewerModal"),
    viewerTitle: document.getElementById("viewerTitle"),
    viewerMeta: document.getElementById("viewerMeta"),
    closeViewerBtn: document.getElementById("closeViewerBtn"),
    pdfStatusMsg: document.getElementById("pdfStatusMsg"),
    pdfFrame: document.getElementById("pdfFrame"),
    openNativePdfBtn: document.getElementById("openNativePdfBtn"),
    downloadPdfLink: document.getElementById("downloadPdfLink"),
    checkStatusSelect: document.getElementById("checkStatusSelect"),
    inspectorInput: document.getElementById("inspectorInput"),
    remarksInput: document.getElementById("remarksInput"),
    saveCheckBtn: document.getElementById("saveCheckBtn"),
    checkSavedMsg: document.getElementById("checkSavedMsg"),
    settingsModal: document.getElementById("settingsModal"),
    closeSettingsBtn: document.getElementById("closeSettingsBtn"),
    cfgUrl: document.getElementById("cfgUrl"),
    cfgKey: document.getElementById("cfgKey"),
    cfgBucket: document.getElementById("cfgBucket"),
    cfgTable: document.getElementById("cfgTable"),
    cfgInspector: document.getElementById("cfgInspector"),
    saveSettingsBtn: document.getElementById("saveSettingsBtn")
  };

  function getSettings() {
    const defaults = window.SPOOL_APP_CONFIG || {};
    let saved = {};
    try {
      saved = JSON.parse(localStorage.getItem(SETTINGS_KEY) || "{}");
    } catch (_) {}
    return {
      supabaseUrl: (saved.supabaseUrl || defaults.supabaseUrl || "").replace(/\/+$/, ""),
      supabaseAnonKey: saved.supabaseAnonKey || defaults.supabaseAnonKey || "",
      bucketName: saved.bucketName || defaults.bucketName || "spool-pdfs",
      tableName: saved.tableName || defaults.tableName || "spool_drawings",
      inspectorName: saved.inspectorName || ""
    };
  }

  function saveSettings(next) {
    localStorage.setItem(SETTINGS_KEY, JSON.stringify(next));
  }

  function updateConnectionBadge() {
    const cfg = getSettings();
    const online = navigator.onLine;
    const configured = Boolean(cfg.supabaseUrl && cfg.supabaseAnonKey);
    if (!configured) {
      els.connectionBadge.textContent = "Cloud not configured — open Settings";
      return;
    }
    els.connectionBadge.textContent = online
      ? "Online (Mobile Data / Wi-Fi ready)"
      : "Offline Mode — opening saved drawings without laptop";
  }

  function formatBytes(bytes) {
    if (!bytes) return "0 KB";
    if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} KB`;
    return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
  }

  function encodeStoragePath(path) {
    return path.split("/").map(encodeURIComponent).join("/");
  }

  function supabaseHeaders(cfg, extra = {}) {
    return {
      apikey: cfg.supabaseAnonKey,
      Authorization: `Bearer ${cfg.supabaseAnonKey}`,
      ...extra
    };
  }

  async function pushPendingUpdates(cfg) {
    const pending = await window.SpoolDB.getPendingUpdates();
    for (const upd of pending) {
      const url = `${cfg.supabaseUrl}/rest/v1/${encodeURIComponent(cfg.tableName)}?id=eq.${encodeURIComponent(upd.id)}`;
      const resp = await fetch(url, {
        method: "PATCH",
        headers: supabaseHeaders(cfg, {
          "Content-Type": "application/json",
          Prefer: "return=minimal"
        }),
        body: JSON.stringify({
          status: upd.status,
          remarks: upd.remarks,
          checked_by: upd.checked_by,
          checked_at: upd.checked_at
        })
      });
      if (resp.ok) {
        await window.SpoolDB.removePendingUpdate(upd.id);
      }
    }
  }

  async function syncFromCloud() {
    const cfg = getSettings();
    if (!cfg.supabaseUrl || !cfg.supabaseAnonKey) {
      openSettingsModal();
      return;
    }
    if (!navigator.onLine) {
      alert("You are currently offline. You can still open all previously cached drawings!");
      return;
    }

    els.syncCloudBtn.disabled = true;
    showProgress("Pushing pending checks & syncing drawing list...", 10);
    try {
      await pushPendingUpdates(cfg);

      const pageSize = 1000;
      let offset = 0;
      const allRows = [];
      while (true) {
        const url = `${cfg.supabaseUrl}/rest/v1/${encodeURIComponent(cfg.tableName)}?select=*&order=id.asc`;
        const resp = await fetch(url, {
          headers: supabaseHeaders(cfg, {
            Range: `${offset}-${offset + pageSize - 1}`
          })
        });
        if (!resp.ok) {
          throw new Error(`Supabase error ${resp.status}: ${await resp.text()}`);
        }
        const page = await resp.json();
        allRows.push(...page);
        showProgress(`Fetched ${allRows.length} drawing(s) from cloud...`, 50);
        if (page.length < pageSize) break;
        offset += pageSize;
      }

      showProgress(`Saving ${allRows.length} drawing(s) locally...`, 85);
      await window.SpoolDB.replaceDrawings(allRows);
      await loadLocalState();
      showProgress(`Synced ${allRows.length} drawing(s) from cloud.`, 100);
      setTimeout(hideProgress, 2000);
    } catch (err) {
      hideProgress();
      alert(`Cloud sync failed: ${err.message}`);
    } finally {
      els.syncCloudBtn.disabled = false;
    }
  }

  async function fetchPdfBlobFromCloud(cfg, drawing) {
    const publicUrl = `${cfg.supabaseUrl}/storage/v1/object/public/${encodeURIComponent(cfg.bucketName)}/${encodeStoragePath(drawing.storage_path)}`;
    let resp = await fetch(publicUrl);
    if (!resp.ok) {
      const authUrl = `${cfg.supabaseUrl}/storage/v1/object/authenticated/${encodeURIComponent(cfg.bucketName)}/${encodeStoragePath(drawing.storage_path)}`;
      resp = await fetch(authUrl, { headers: supabaseHeaders(cfg) });
    }
    if (!resp.ok) {
      throw new Error(`Failed to download PDF (${resp.status})`);
    }
    return await resp.blob();
  }

  async function downloadAllOffline() {
    const cfg = getSettings();
    if (!cfg.supabaseUrl || !cfg.supabaseAnonKey) {
      openSettingsModal();
      return;
    }
    if (!navigator.onLine) {
      alert("Connect to mobile data or Wi-Fi to download drawings for offline use.");
      return;
    }
    if (!drawings.length) {
      await syncFromCloud();
    }

    const targetList = filteredDrawings.length ? filteredDrawings : drawings;
    const toDownload = targetList.filter((d) => {
      const cached = cachedPdfMap.get(d.id);
      return !cached || cached.file_hash !== d.file_hash;
    });

    if (!toDownload.length) {
      alert("All matching drawings are already saved offline on this device!");
      return;
    }

    if (toDownload.length > 500) {
      const ok = confirm(
        `You are about to download ${toDownload.length} PDFs for offline use. ` +
        `Tip: Filter by a specific folder first to download smaller batches.\n\nContinue downloading ${toDownload.length} PDFs?`
      );
      if (!ok) return;
    }

    els.downloadAllBtn.disabled = true;
    let done = 0;
    let failed = 0;
    for (const item of toDownload) {
      showProgress(`Downloading offline PDF ${done + 1}/${toDownload.length}: ${item.spool_name}`, (done / toDownload.length) * 100);
      try {
        const blob = await fetchPdfBlobFromCloud(cfg, item);
        await window.SpoolDB.savePdfRecord({
          id: item.id,
          file_hash: item.file_hash,
          blob,
          cached_at: new Date().toISOString()
        });
      } catch (_) {
        failed += 1;
      }
      done += 1;
    }
    await loadLocalState();
    showProgress(`Offline sync complete (${done - failed} saved, ${failed} failed).`, 100);
    setTimeout(hideProgress, 2500);
    els.downloadAllBtn.disabled = false;
  }

  function showProgress(text, pct) {
    els.syncProgressBanner.classList.remove("hidden");
    els.syncProgressText.textContent = text;
    els.syncProgressBar.style.width = `${Math.min(100, Math.max(0, pct))}%`;
  }

  function hideProgress() {
    els.syncProgressBanner.classList.add("hidden");
  }

  async function loadLocalState() {
    drawings = await window.SpoolDB.getAllDrawings();
    const pdfs = await window.SpoolDB.getAllPdfRecords();
    cachedPdfMap = new Map(pdfs.map((p) => [p.id, p]));
    populateFolderFilter();
    renderStats();
    renderList();
  }

  function populateFolderFilter() {
    const current = els.folderFilter.value;
    const folders = [...new Set(drawings.map((d) => d.folder_label))].sort();
    els.folderFilter.innerHTML = '<option value="">All Folders</option>';
    for (const f of folders) {
      const opt = document.createElement("option");
      opt.value = f;
      opt.textContent = f;
      els.folderFilter.appendChild(opt);
    }
    if (folders.includes(current)) {
      els.folderFilter.value = current;
    }
  }

  function renderStats() {
    els.statTotal.textContent = drawings.length;
    els.statChecked.textContent = drawings.filter((d) => d.status === "Checked").length;
    els.statPending.textContent = drawings.filter((d) => d.status === "Pending").length;
    els.statIssue.textContent = drawings.filter((d) => d.status === "Issue").length;
    els.statOffline.textContent = drawings.filter((d) => cachedPdfMap.has(d.id)).length;
  }

  function renderList(resetPage = true) {
    if (resetPage) visibleCount = PAGE_SIZE;

    const q = els.searchInput.value.trim().toLowerCase();
    const folder = els.folderFilter.value;
    const status = els.statusFilter.value;

    filteredDrawings = drawings.filter((d) => {
      if (folder && d.folder_label !== folder) return false;
      if (status === "__offline__" && !cachedPdfMap.has(d.id)) return false;
      if (status && status !== "__offline__" && d.status !== status) return false;
      if (q) {
        const hay = `${d.spool_name} ${d.folder_label} ${d.relative_path} ${d.remarks || ""}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });

    els.emptyState.classList.toggle("hidden", drawings.length > 0);
    els.drawingsList.innerHTML = "";

    const slice = filteredDrawings.slice(0, visibleCount);
    for (const item of slice) {
      const isCached = cachedPdfMap.has(item.id);
      const card = document.createElement("article");
      card.className = "drawing-card";
      card.innerHTML = `
        <div class="card-top">
          <h3 class="spool-title">${escapeHtml(item.spool_name)}</h3>
          <span class="badge badge-${escapeHtml(item.status || "Pending")}">${escapeHtml(item.status || "Pending")}</span>
        </div>
        <div class="card-meta">
          <div><strong>Folder:</strong> ${escapeHtml(item.folder_label)}</div>
          <div>${escapeHtml(item.relative_path)}</div>
        </div>
        <div class="card-footer">
          <span>${formatBytes(item.file_size)}</span>
          <span class="${isCached ? "offline-pill" : ""}">${isCached ? "Saved Offline" : "Cloud Only"}</span>
        </div>
      `;
      card.addEventListener("click", () => openViewer(item));
      els.drawingsList.appendChild(card);
    }

    if (filteredDrawings.length > visibleCount) {
      const moreBtn = document.createElement("button");
      moreBtn.className = "btn btn-primary full-width";
      moreBtn.style.gridColumn = "1 / -1";
      moreBtn.textContent = `Load More (${visibleCount} of ${filteredDrawings.length} shown)`;
      moreBtn.addEventListener("click", () => {
        visibleCount += PAGE_SIZE;
        renderList(false);
      });
      els.drawingsList.appendChild(moreBtn);
    }
  }

  function escapeHtml(str) {
    return String(str || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function blobToBase64(blob) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onloadend = () => {
        const res = String(reader.result || "");
        const idx = res.indexOf(",");
        resolve(idx >= 0 ? res.slice(idx + 1) : res);
      };
      reader.onerror = () => reject(reader.error);
      reader.readAsDataURL(blob);
    });
  }

  async function openViewer(item) {
    currentDrawing = item;
    currentPdfBase64 = null;
    if (currentBlobUrl) {
      URL.revokeObjectURL(currentBlobUrl);
      currentBlobUrl = null;
    }

    const cfg = getSettings();
    els.viewerTitle.textContent = item.spool_name;
    els.viewerMeta.textContent = `${item.folder_label} / ${item.relative_path} (${formatBytes(item.file_size)})`;
    els.checkStatusSelect.value = item.status || "Pending";
    els.inspectorInput.value = item.checked_by || cfg.inspectorName || "";
    els.remarksInput.value = item.remarks || "";
    els.checkSavedMsg.textContent = "";
    els.pdfFrame.src = "about:blank";
    els.pdfStatusMsg.classList.remove("hidden");
    els.pdfStatusMsg.textContent = "Loading PDF...";
    els.viewerModal.classList.remove("hidden");

    try {
      let cached = await window.SpoolDB.getPdfRecord(item.id);
      if (!cached || cached.file_hash !== item.file_hash) {
        if (!navigator.onLine) {
          throw new Error("PDF is not saved offline yet. Connect once and tap 'Save All Offline'.");
        }
        els.pdfStatusMsg.textContent = "Downloading PDF over network & saving offline...";
        const blob = await fetchPdfBlobFromCloud(cfg, item);
        cached = {
          id: item.id,
          file_hash: item.file_hash,
          blob,
          cached_at: new Date().toISOString()
        };
        await window.SpoolDB.savePdfRecord(cached);
        cachedPdfMap.set(item.id, cached);
        renderStats();
        renderList();
      }

      currentBlobUrl = URL.createObjectURL(cached.blob);
      els.pdfFrame.src = currentBlobUrl;
      els.downloadPdfLink.href = currentBlobUrl;
      els.downloadPdfLink.download = `${item.spool_name}.pdf`;
      els.pdfStatusMsg.classList.add("hidden");

      if (window.AndroidBridge && typeof window.AndroidBridge.openPdfBase64 === "function") {
        currentPdfBase64 = await blobToBase64(cached.blob);
      }
    } catch (err) {
      els.pdfStatusMsg.classList.remove("hidden");
      els.pdfStatusMsg.textContent = err.message;
    }
  }

  async function saveCheckResult() {
    if (!currentDrawing) return;
    const cfg = getSettings();
    const updated = {
      ...currentDrawing,
      status: els.checkStatusSelect.value,
      checked_by: els.inspectorInput.value.trim(),
      remarks: els.remarksInput.value.trim(),
      checked_at: new Date().toISOString()
    };

    await window.SpoolDB.saveDrawing(updated);
    await window.SpoolDB.queuePendingUpdate({
      id: updated.id,
      status: updated.status,
      remarks: updated.remarks,
      checked_by: updated.checked_by,
      checked_at: updated.checked_at
    });

    if (navigator.onLine && cfg.supabaseUrl && cfg.supabaseAnonKey) {
      try {
        await pushPendingUpdates(cfg);
        els.checkSavedMsg.textContent = "Saved & synced to cloud.";
      } catch (_) {
        els.checkSavedMsg.textContent = "Saved offline (will sync when online).";
      }
    } else {
      els.checkSavedMsg.textContent = "Saved offline (will sync when online).";
    }

    currentDrawing = updated;
    await loadLocalState();
  }

  function openSettingsModal() {
    const cfg = getSettings();
    els.cfgUrl.value = cfg.supabaseUrl;
    els.cfgKey.value = cfg.supabaseAnonKey;
    els.cfgBucket.value = cfg.bucketName;
    els.cfgTable.value = cfg.tableName;
    els.cfgInspector.value = cfg.inspectorName;
    els.settingsModal.classList.remove("hidden");
  }

  // Event listeners
  els.syncCloudBtn.addEventListener("click", syncFromCloud);
  els.downloadAllBtn.addEventListener("click", downloadAllOffline);
  els.settingsBtn.addEventListener("click", openSettingsModal);
  els.closeSettingsBtn.addEventListener("click", () => els.settingsModal.classList.add("hidden"));
  els.saveSettingsBtn.addEventListener("click", () => {
    saveSettings({
      supabaseUrl: els.cfgUrl.value.trim().replace(/\/+$/, ""),
      supabaseAnonKey: els.cfgKey.value.trim(),
      bucketName: els.cfgBucket.value.trim() || "spool-pdfs",
      tableName: els.cfgTable.value.trim() || "spool_drawings",
      inspectorName: els.cfgInspector.value.trim()
    });
    els.settingsModal.classList.add("hidden");
    updateConnectionBadge();
    syncFromCloud();
  });

  els.closeViewerBtn.addEventListener("click", () => {
    els.viewerModal.classList.add("hidden");
    els.pdfFrame.src = "about:blank";
  });

  els.openNativePdfBtn.addEventListener("click", async () => {
    if (!currentDrawing) return;
    if (window.AndroidBridge && typeof window.AndroidBridge.openPdfBase64 === "function") {
      if (!currentPdfBase64) {
        const cached = await window.SpoolDB.getPdfRecord(currentDrawing.id);
        if (cached) currentPdfBase64 = await blobToBase64(cached.blob);
      }
      if (currentPdfBase64) {
        window.AndroidBridge.openPdfBase64(`${currentDrawing.spool_name}.pdf`, currentPdfBase64);
        return;
      }
    }
    if (currentBlobUrl) {
      window.open(currentBlobUrl, "_blank");
    }
  });

  els.saveCheckBtn.addEventListener("click", saveCheckResult);
  els.searchInput.addEventListener("input", renderList);
  els.folderFilter.addEventListener("change", renderList);
  els.statusFilter.addEventListener("change", renderList);

  window.addEventListener("online", () => {
    updateConnectionBadge();
    const cfg = getSettings();
    if (cfg.supabaseUrl && cfg.supabaseAnonKey) {
      pushPendingUpdates(cfg).catch(() => {});
    }
  });
  window.addEventListener("offline", updateConnectionBadge);

  if ("serviceWorker" in navigator && window.location.protocol.startsWith("http")) {
    navigator.serviceWorker.register("./sw.js").catch(() => {});
  }

  updateConnectionBadge();
  loadLocalState();
})();
