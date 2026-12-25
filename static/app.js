const state = {
  drives: [],
  selectedDrives: new Set(),
  mode: "quick",
  scanId: null,
  scanStatus: null,
  pollTimer: null,
  activeTab: "cache",
  offset: 0,
  limit: 60,
  totalItemsOrGroups: 0,
  currentVisiblePaths: [],
  selectedItems: new Map(), // path -> size_bytes
};

const el = (id) => document.getElementById(id);

function formatBytes(bytes) {
  if (!bytes || bytes <= 0) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  const idx = Math.min(units.length - 1, Math.floor(Math.log(bytes) / Math.log(1024)));
  const val = bytes / Math.pow(1024, idx);
  return `${val >= 100 || idx === 0 ? val.toFixed(0) : val.toFixed(2)} ${units[idx]}`;
}

function formatDate(ts) {
  if (!ts) return "-";
  return new Date(ts * 1000).toLocaleDateString(undefined, {
    year: "numeric",
    month: "short",
    day: "numeric",
  });
}

function escapeHtml(str) {
  return String(str)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function showToast(msg) {
  const toast = el("toastBanner");
  toast.textContent = msg;
  toast.classList.remove("hidden");
  clearTimeout(toast._timer);
  toast._timer = setTimeout(() => toast.classList.add("hidden"), 5000);
}

async function fetchJson(url, opts = {}) {
  const res = await fetch(url, {
    headers: { "Content-Type": "application/json" },
    ...opts,
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(err.detail || "Request failed");
  }
  return res.json();
}

async function loadDrives() {
  try {
    const data = await fetchJson("/api/drives");
    state.drives = data.drives || [];
    if (state.selectedDrives.size === 0) {
      state.drives.forEach((d) => state.selectedDrives.add(d.path));
    }
    renderDrives();
  } catch (err) {
    el("drivesGrid").innerHTML = `<div class="muted">Failed to load drives: ${escapeHtml(err.message)}</div>`;
  }
}

function renderDrives() {
  const grid = el("drivesGrid");
  if (!state.drives.length) {
    grid.innerHTML = `<div class="muted">No drives detected.</div>`;
    return;
  }
  grid.innerHTML = state.drives
    .map((d) => {
      const checked = state.selectedDrives.has(d.path);
      const fillClass = d.used_percent >= 85 ? "bar-fill high" : "bar-fill";
      return `
        <label class="drive-card ${checked ? "checked" : ""}">
          <div class="drive-top">
            <span class="drive-title">
              <input type="checkbox" class="drive-cb" data-drive="${escapeHtml(d.path)}" ${checked ? "checked" : ""} />
              <span>${escapeHtml(d.label)}</span>
            </span>
            <span class="drive-type">${escapeHtml(d.drive_type)}</span>
          </div>
          <div class="bar-track"><div class="${fillClass}" style="width:${d.used_percent}%"></div></div>
          <div class="drive-meta">
            <span>${formatBytes(d.used_bytes)} used</span>
            <span>${formatBytes(d.free_bytes)} free / ${formatBytes(d.total_bytes)}</span>
          </div>
        </label>
      `;
    })
    .join("");

  grid.querySelectorAll(".drive-cb").forEach((cb) => {
    cb.addEventListener("change", (e) => {
      const p = e.target.dataset.drive;
      if (e.target.checked) state.selectedDrives.add(p);
      else state.selectedDrives.delete(p);
      e.target.closest(".drive-card").classList.toggle("checked", e.target.checked);
    });
  });
}

async function startScan() {
  const custom = el("customRootInput").value.trim();
  let roots = null;
  if (custom) {
    roots = custom.split(";").map((s) => s.trim()).filter(Boolean);
  } else if (state.mode === "full" || state.selectedDrives.size < state.drives.length) {
    roots = Array.from(state.selectedDrives);
  }

  state.selectedItems.clear();
  updateDock();

  el("startScanBtn").disabled = true;
  el("cancelScanBtn").classList.remove("hidden");
  el("progressPanel").classList.remove("hidden");
  el("progressBar").classList.add("indeterminate");

  try {
    const summary = await fetchJson("/api/scan/start", {
      method: "POST",
      body: JSON.stringify({
        roots,
        mode: state.mode,
        include_similar_photos: el("similarPhotosToggle").checked,
      }),
    });
    state.scanId = summary.scan_id;
    updateSummary(summary);
    pollStatus();
  } catch (err) {
    showToast(`Could not start scan: ${err.message}`);
    el("startScanBtn").disabled = false;
    el("cancelScanBtn").classList.add("hidden");
  }
}

async function cancelScan() {
  if (!state.scanId) return;
  await fetchJson(`/api/scan/${state.scanId}/cancel`, { method: "POST" }).catch(() => {});
}

function phaseLabel(phase) {
  return {
    walking: "Scanning folders & classifying files...",
    hashing_photos: "Comparing photos for exact duplicates...",
    similar_photos: "Checking visually similar photos...",
    hashing_docs: "Checking documents for duplicates...",
    done: "Scan complete",
  }[phase] || "Scanning...";
}

async function pollStatus() {
  clearTimeout(state.pollTimer);
  if (!state.scanId) return;
  try {
    const summary = await fetchJson(`/api/scan/${state.scanId}/status`);
    updateSummary(summary);
    if (summary.status === "running") {
      state.pollTimer = setTimeout(pollStatus, 450);
    } else {
      el("startScanBtn").disabled = false;
      el("cancelScanBtn").classList.add("hidden");
      el("progressBar").classList.remove("indeterminate");
      if (summary.status === "error") {
        showToast(`Scan error: ${summary.error}`);
      } else {
        setTimeout(() => el("progressPanel").classList.add("hidden"), 1200);
      }
      state.offset = 0;
      await loadItems();
    }
  } catch (err) {
    el("startScanBtn").disabled = false;
    el("cancelScanBtn").classList.add("hidden");
  }
}

function updateSummary(s) {
  state.scanStatus = s;
  el("progressPhase").textContent = phaseLabel(s.phase);
  el("progressStats").textContent = ` • ${s.scanned_files.toLocaleString()} files (${formatBytes(s.bytes_scanned)})`;
  el("progressElapsed").textContent = `${s.elapsed_seconds}s`;
  el("progressPath").textContent = s.current_path || "";

  el("resultsArea").classList.remove("hidden");
  el("sumReclaimable").textContent = formatBytes(s.sizes.total_reclaimable);
  el("sumScanMeta").textContent = `${s.scanned_files.toLocaleString()} files scanned in ${s.elapsed_seconds}s (${s.status})`;

  el("sumCacheSize").textContent = formatBytes(s.sizes.cache);
  el("sumCacheCount").textContent = `${s.counts.cache.toLocaleString()} files`;
  el("badgeCache").textContent = s.counts.cache.toLocaleString();

  el("sumTempSize").textContent = formatBytes(s.sizes.temp);
  el("sumTempCount").textContent = `${s.counts.temp.toLocaleString()} files`;
  el("badgeTemp").textContent = s.counts.temp.toLocaleString();

  el("sumDupPhotosSize").textContent = formatBytes(s.sizes.duplicate_photos_reclaimable);
  el("sumDupPhotosCount").textContent = `${s.counts.duplicate_photos_groups.toLocaleString()} groups (${s.counts.duplicate_photos_redundant.toLocaleString()} redundant)`;
  el("badgeDupPhotos").textContent = s.counts.duplicate_photos_groups.toLocaleString();

  el("sumDocsSize").textContent = formatBytes(s.sizes.documents);
  el("sumDocsCount").textContent = `${s.counts.documents.toLocaleString()} files (${s.counts.duplicate_documents_redundant.toLocaleString()} dup copies)`;
  el("badgeDocs").textContent = s.counts.documents.toLocaleString();
}

async function loadItems() {
  if (!state.scanId) return;
  const search = encodeURIComponent(el("searchInput").value.trim());
  const sort = el("sortSelect").value;
  const onlyDups = el("dupDocsOnlyToggle").checked;
  const limit = state.activeTab === "duplicate_photos" ? 20 : state.limit;

  const url = `/api/scan/${state.scanId}/items?category=${state.activeTab}&search=${search}&sort=${sort}&only_duplicates=${onlyDups}&offset=${state.offset}&limit=${limit}`;
  const data = await fetchJson(url);

  if (state.activeTab === "duplicate_photos") {
    renderDuplicatePhotos(data);
  } else {
    renderFileTable(data);
  }
}

function renderFileTable(data) {
  const container = el("itemsContainer");
  const items = data.items || [];
  state.totalItemsOrGroups = data.total_count || 0;
  state.currentVisiblePaths = items.map((i) => ({ path: i.path, size: i.size }));

  if (!items.length) {
    container.innerHTML = `<div class="empty-state">No files found in this category matching your filter.</div>`;
    el("paginationBar").classList.add("hidden");
    return;
  }

  const rows = items
    .map((item) => {
      const checked = state.selectedItems.has(item.path);
      const dupBadge = item.duplicate_group_id
        ? item.is_keeper
          ? `<span class="pill pill-keep">Keep</span>`
          : `<span class="pill pill-dup">Duplicate</span>`
        : "";
      return `
        <tr>
          <td><input type="checkbox" class="item-cb" data-path="${escapeHtml(item.path)}" data-size="${item.size}" ${checked ? "checked" : ""} /></td>
          <td>
            <strong>${escapeHtml(item.name)}</strong> ${dupBadge}
          </td>
          <td class="mono">${formatBytes(item.size)}</td>
          <td>${formatDate(item.mtime)}</td>
          <td class="path-cell mono" title="${escapeHtml(item.path)}">${escapeHtml(item.path)}</td>
          <td>
            <button type="button" class="btn btn-ghost btn-sm reveal-btn" data-path="${escapeHtml(item.path)}">Open</button>
          </td>
        </tr>
      `;
    })
    .join("");

  container.innerHTML = `
    <table class="file-table">
      <thead>
        <tr>
          <th style="width:36px"><input type="checkbox" id="tableAllCb" /></th>
          <th>File</th>
          <th style="width:110px">Size</th>
          <th style="width:120px">Modified</th>
          <th>Location</th>
          <th style="width:80px">Action</th>
        </tr>
      </thead>
      <tbody>${rows}</tbody>
    </table>
  `;

  bindItemCheckboxes(container);
  const tableAllCb = el("tableAllCb");
  if (tableAllCb) {
    tableAllCb.checked = items.length > 0 && items.every((i) => state.selectedItems.has(i.path));
    tableAllCb.addEventListener("change", (e) => {
      items.forEach((i) => {
        if (e.target.checked) state.selectedItems.set(i.path, i.size);
        else state.selectedItems.delete(i.path);
      });
      container.querySelectorAll(".item-cb").forEach((cb) => {
        cb.checked = e.target.checked;
      });
      updateDock();
    });
  }

  renderPagination(data.total_count, data.offset, data.limit, "files");
}

function renderDuplicatePhotos(data) {
  const container = el("itemsContainer");
  const groups = data.groups || [];
  state.totalItemsOrGroups = data.total_groups || 0;
  state.currentVisiblePaths = groups.flatMap((g) => g.items.map((i) => ({ path: i.path, size: i.size })));

  if (!groups.length) {
    container.innerHTML = `<div class="empty-state">No duplicate photos found. Try "Full System Scan" or enable "Similar Photos" for resized copies.</div>`;
    el("paginationBar").classList.add("hidden");
    return;
  }

  container.innerHTML = groups
    .map((grp, idx) => {
      const matchPill = grp.match_type === "similar"
        ? `<span class="pill pill-similar">Visually Similar</span>`
        : `<span class="pill pill-exact">Exact Match</span>`;
      const cards = grp.items
        .map((item) => {
          const checked = state.selectedItems.has(item.path);
          const dims = item.width && item.height ? `${item.width}x${item.height}` : "";
          const badge = item.is_keeper
            ? `<span class="pill pill-keep photo-badge">Keep Original</span>`
            : `<span class="pill pill-dup photo-badge">Duplicate</span>`;
          const thumbUrl = `/api/thumbnail?path=${encodeURIComponent(item.path)}`;
          return `
            <div class="photo-card ${checked ? "selected" : ""}">
              <div class="photo-thumb-wrap">
                <img src="${thumbUrl}" loading="lazy" alt="${escapeHtml(item.name)}" />
                <input type="checkbox" class="photo-check item-cb" data-path="${escapeHtml(item.path)}" data-size="${item.size}" ${checked ? "checked" : ""} />
                ${badge}
              </div>
              <div class="photo-body">
                <div class="photo-name" title="${escapeHtml(item.name)}">${escapeHtml(item.name)}</div>
                <div class="photo-path mono" title="${escapeHtml(item.path)}">${escapeHtml(item.path)}</div>
                <div class="photo-foot">
                  <span class="muted">${formatBytes(item.size)}${dims ? ` • ${dims}` : ""}</span>
                  <button type="button" class="btn btn-ghost btn-sm reveal-btn" data-path="${escapeHtml(item.path)}">Open</button>
                </div>
              </div>
            </div>
          `;
        })
        .join("");

      return `
        <div class="dup-group">
          <div class="dup-group-head">
            <div>
              <strong>Group #${data.offset + idx + 1}</strong> ${matchPill}
              <span class="muted"> • ${grp.items.length} copies • Reclaimable: ${formatBytes(grp.reclaimable_bytes)}</span>
            </div>
          </div>
          <div class="photo-grid">${cards}</div>
        </div>
      `;
    })
    .join("");

  bindItemCheckboxes(container);
  renderPagination(data.total_groups, data.offset, data.limit, "groups");
}

function bindItemCheckboxes(container) {
  container.querySelectorAll(".item-cb").forEach((cb) => {
    cb.addEventListener("change", (e) => {
      const p = e.target.dataset.path;
      const sz = Number(e.target.dataset.size || 0);
      if (e.target.checked) state.selectedItems.set(p, sz);
      else state.selectedItems.delete(p);
      const card = e.target.closest(".photo-card");
      if (card) card.classList.toggle("selected", e.target.checked);
      updateDock();
    });
  });

  container.querySelectorAll(".reveal-btn").forEach((btn) => {
    btn.addEventListener("click", async (e) => {
      const p = e.target.dataset.path;
      await fetchJson("/api/reveal", { method: "POST", body: JSON.stringify({ path: p }) }).catch((err) => {
        showToast(err.message);
      });
    });
  });
}

function renderPagination(total, offset, limit, label) {
  const bar = el("paginationBar");
  if (total <= limit) {
    bar.classList.add("hidden");
    return;
  }
  bar.classList.remove("hidden");
  const start = offset + 1;
  const end = Math.min(total, offset + limit);
  el("pageInfo").textContent = `Showing ${start}-${end} of ${total.toLocaleString()} ${label}`;
  el("prevPageBtn").disabled = offset <= 0;
  el("nextPageBtn").disabled = offset + limit >= total;
}

function updateDock() {
  const dock = el("actionDock");
  const count = state.selectedItems.size;
  if (count === 0) {
    dock.classList.add("hidden");
    return;
  }
  let totalBytes = 0;
  state.selectedItems.forEach((sz) => { totalBytes += sz; });
  el("dockCount").textContent = `${count.toLocaleString()} file${count === 1 ? "" : "s"} selected`;
  el("dockSize").textContent = `${formatBytes(totalBytes)} will be freed`;
  dock.classList.remove("hidden");
}

async function applySmartSelect(preset, targetTab = null) {
  if (!state.scanId) return;
  try {
    const res = await fetchJson(`/api/scan/${state.scanId}/smart-select`, {
      method: "POST",
      body: JSON.stringify({ preset }),
    });
    if (!res.items.length) {
      showToast("No matching files found for that preset.");
      return;
    }
    res.items.forEach((entry) => {
      state.selectedItems.set(entry.path, entry.size);
    });
    updateDock();
    if (targetTab && state.activeTab !== targetTab) {
      await switchTab(targetTab);
    } else {
      await loadItems();
    }
    showToast(`Selected ${res.count.toLocaleString()} files (${formatBytes(res.total_bytes)}).`);
  } catch (err) {
    showToast(err.message);
  }
}

async function switchTab(tab) {
  state.activeTab = tab;
  state.offset = 0;
  document.querySelectorAll(".tab-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.tab === tab);
  });
  el("dupDocsFilterWrap").classList.toggle("hidden", tab !== "documents");
  await loadItems();
}

function openConfirmModal() {
  const count = state.selectedItems.size;
  if (!count) return;
  let totalBytes = 0;
  state.selectedItems.forEach((sz) => { totalBytes += sz; });
  el("modalSummary").textContent = `You are about to clean ${count.toLocaleString()} selected files (~${formatBytes(totalBytes)}).`;
  const previewPaths = Array.from(state.selectedItems.keys()).slice(0, 40);
  el("modalPreviewList").innerHTML = previewPaths
    .map((p) => `<div class="mono">${escapeHtml(p)}</div>`)
    .join("") + (count > 40 ? `<div class="muted">...and ${(count - 40).toLocaleString()} more</div>` : "");
  el("permanentDeleteToggle").checked = false;
  el("modalConfirmBtn").textContent = "Move to Recycle Bin";
  el("confirmModal").classList.remove("hidden");
}

async function executeCleanup() {
  const paths = Array.from(state.selectedItems.keys());
  const permanent = el("permanentDeleteToggle").checked;
  el("modalConfirmBtn").disabled = true;
  el("modalConfirmBtn").textContent = "Cleaning...";

  try {
    const report = await fetchJson("/api/delete", {
      method: "POST",
      body: JSON.stringify({ paths, permanent }),
    });
    report.deleted_paths.forEach((p) => state.selectedItems.delete(p));
    el("confirmModal").classList.add("hidden");
    updateDock();

    if (state.scanId) {
      const summary = await fetchJson(`/api/scan/${state.scanId}/status`);
      updateSummary(summary);
      await loadItems();
    }
    await loadDrives();

    const failNote = report.failed.length ? ` (${report.failed.length} skipped/in use)` : "";
    const verb = permanent ? "permanently deleted" : "moved to Recycle Bin";
    showToast(`Cleaned ${report.deleted_count.toLocaleString()} files (${formatBytes(report.freed_bytes)} ${verb})${failNote}.`);
  } catch (err) {
    showToast(`Cleanup failed: ${err.message}`);
  } finally {
    el("modalConfirmBtn").disabled = false;
    el("modalConfirmBtn").textContent = el("permanentDeleteToggle").checked ? "Delete Permanently" : "Move to Recycle Bin";
  }
}

// Event bindings
document.querySelectorAll(".seg-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".seg-btn").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    state.mode = btn.dataset.mode;
  });
});

document.querySelectorAll(".tab-btn, .cat-card").forEach((btn) => {
  btn.addEventListener("click", () => switchTab(btn.dataset.tab));
});

el("startScanBtn").addEventListener("click", startScan);
el("cancelScanBtn").addEventListener("click", cancelScan);
el("refreshDrivesBtn").addEventListener("click", loadDrives);

el("qaSafeJunkBtn").addEventListener("click", () => applySmartSelect("safe_junk"));
el("qaDupPhotosBtn").addEventListener("click", () => applySmartSelect("duplicate_photos_redundant", "duplicate_photos"));
el("qaDupDocsBtn").addEventListener("click", () => applySmartSelect("duplicate_documents_redundant", "documents"));

el("selectPageBtn").addEventListener("click", () => {
  state.currentVisiblePaths.forEach((item) => state.selectedItems.set(item.path, item.size));
  updateDock();
  loadItems();
});

const clearSel = () => {
  state.selectedItems.clear();
  updateDock();
  loadItems();
};
el("clearSelectionBtn").addEventListener("click", clearSel);
el("dockClearBtn").addEventListener("click", clearSel);
el("dockDeleteBtn").addEventListener("click", openConfirmModal);

el("searchInput").addEventListener("input", () => {
  clearTimeout(el("searchInput")._deb);
  el("searchInput")._deb = setTimeout(() => {
    state.offset = 0;
    loadItems();
  }, 220);
});
el("sortSelect").addEventListener("change", () => {
  state.offset = 0;
  loadItems();
});
el("dupDocsOnlyToggle").addEventListener("change", () => {
  state.offset = 0;
  loadItems();
});

el("prevPageBtn").addEventListener("click", () => {
  const step = state.activeTab === "duplicate_photos" ? 20 : state.limit;
  state.offset = Math.max(0, state.offset - step);
  loadItems();
});
el("nextPageBtn").addEventListener("click", () => {
  const step = state.activeTab === "duplicate_photos" ? 20 : state.limit;
  state.offset += step;
  loadItems();
});

el("permanentDeleteToggle").addEventListener("change", (e) => {
  el("modalConfirmBtn").textContent = e.target.checked ? "Delete Permanently" : "Move to Recycle Bin";
});
el("modalCancelBtn").addEventListener("click", () => el("confirmModal").classList.add("hidden"));
el("modalConfirmBtn").addEventListener("click", executeCleanup);

loadDrives();
