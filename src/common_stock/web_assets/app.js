const form = document.querySelector("#filter-form");
const searchFilter = document.querySelector("#search-filter");
const resetButton = document.querySelector("#reset-button");
const retryButton = document.querySelector("#retry-button");
const loadingState = document.querySelector("#loading-state");
const errorState = document.querySelector("#error-state");
const errorMessage = document.querySelector("#error-message");
const emptyState = document.querySelector("#empty-state");
const tableWrap = document.querySelector("#table-wrap");
const rows = document.querySelector("#instrument-rows");
const resultSummary = document.querySelector("#result-summary");
const runtimeMarket = document.querySelector("#runtime-market");
const marketDescription = document.querySelector("#market-description");
const enrichmentStatus = document.querySelector("#enrichment-status");
const overviewView = document.querySelector("#overview-view");
const directoryView = document.querySelector("#directory-view");
const overviewRemoteSyncButton = document.querySelector("#overview-remote-sync-button");
const overviewLocalSyncButton = document.querySelector("#overview-local-sync-button");
const overviewProgressButton = document.querySelector("#overview-progress-button");
const overviewHistoryButton = document.querySelector("#overview-history-button");
const importHistoryDialog = document.querySelector("#import-history-dialog");
const importHistoryClose = document.querySelector("#import-history-close");
const dailySelectionStrategies = document.querySelector("#daily-selection-strategies");
const dailySelectionDates = document.querySelector("#daily-selection-dates");
const dailySelectionMeta = document.querySelector("#daily-selection-meta");
const dailySelectionTotal = document.querySelector("#daily-selection-total");
const dailySelectionList = document.querySelector("#daily-selection-list");
const dailySelectionFooter = document.querySelector("#daily-selection-footer");
const dailySelectionAll = document.querySelector("#daily-selection-all");
const dailySelectionDialog = document.querySelector("#daily-selection-dialog");
const dailySelectionDialogClose = document.querySelector("#daily-selection-dialog-close");
const dailySelectionDialogTitle = document.querySelector("#daily-selection-dialog-title");
const dailySelectionDialogMeta = document.querySelector("#daily-selection-dialog-meta");
const dailySelectionDialogCount = document.querySelector("#daily-selection-dialog-count");
const dailySelectionDialogList = document.querySelector("#daily-selection-dialog-list");
const syncProgressDialog = document.querySelector("#sync-progress-dialog");
const syncProgressClose = document.querySelector("#sync-progress-close");
const syncProgressPhase = document.querySelector("#sync-progress-phase");
const syncProgressOverall = document.querySelector("#sync-progress-overall");
const syncProgressFileCount = document.querySelector("#sync-progress-file-count");
const syncProgressFile = document.querySelector("#sync-progress-file");
const syncProgressDownload = document.querySelector("#sync-progress-download");
const syncProgressDownloadLabel = document.querySelector("#sync-progress-download-label");
const syncProgressImport = document.querySelector("#sync-progress-import");
const syncProgressImportLabel = document.querySelector("#sync-progress-import-label");
const syncProgressCsv = document.querySelector("#sync-progress-csv");
const syncProgressProcessedRows = document.querySelector("#sync-progress-processed-rows");
const syncProgressNewRows = document.querySelector("#sync-progress-new-rows");
const syncProgressRevisedRows = document.querySelector("#sync-progress-revised-rows");
const syncProgressUnchangedRows = document.querySelector("#sync-progress-unchanged-rows");
const syncProgressQfqRebuilt = document.querySelector("#sync-progress-qfq-rebuilt");
const syncProgressQfqAppended = document.querySelector("#sync-progress-qfq-appended");
const syncProgressMessage = document.querySelector("#sync-progress-message");
const syncProgressLogCount = document.querySelector("#sync-progress-log-count");
const syncProgressLogList = document.querySelector("#sync-progress-log-list");
const syncProgressLogLatest = document.querySelector("#sync-progress-log-latest");
let activeRequest;
let refreshTimer;
let syncTimer;
let syncStatusRequest;
let latestSyncGeneration = 0;
let latestSyncInstance = null;
let lastSyncStatus;
let dismissedProgressGeneration = null;
let overviewProgressStarted = false;
let syncLogAutoFollow = true;
let syncLogSignature = "";
let syncLogGeneration = null;
let syncLogRendering = false;
const dailySelectionState = {
  date: null,
  strategyId: null,
  payload: null,
  requestId: 0,
  dialogRequestId: 0,
};

function formatBytes(value) {
  const bytes = Number(value || 0);
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 ** 2) return `${(bytes / 1024).toFixed(1)} KB`;
  if (bytes < 1024 ** 3) return `${(bytes / 1024 ** 2).toFixed(1)} MB`;
  return `${(bytes / 1024 ** 3).toFixed(2)} GB`;
}

function formatLogTime(value) {
  const timestamp = new Date(value);
  if (Number.isNaN(timestamp.getTime())) return "--:--:--";
  return timestamp.toLocaleTimeString("zh-CN", {
    hour12: false,
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

function syncLogIsAtBottom() {
  return syncProgressLogList.scrollHeight
    - syncProgressLogList.scrollTop
    - syncProgressLogList.clientHeight < 24;
}

function followLatestSyncLog() {
  syncLogAutoFollow = true;
  syncProgressLogLatest.hidden = true;
  requestAnimationFrame(() => {
    syncLogRendering = true;
    syncProgressLogList.scrollTop = syncProgressLogList.scrollHeight;
    syncLogRendering = false;
  });
}

syncProgressLogList.addEventListener("scroll", () => {
  if (syncLogRendering) return;
  syncLogAutoFollow = syncLogIsAtBottom();
  syncProgressLogLatest.hidden = syncLogAutoFollow;
}, { passive: true });

syncProgressLogLatest.addEventListener("click", followLatestSyncLog);

function renderSyncLogs(logs, forceFollow = false) {
  const entries = Array.isArray(logs) ? logs : [];
  syncProgressLogCount.textContent = `${entries.length} 条`;
  const first = entries[0] || {};
  const last = entries[entries.length - 1] || {};
  const signature = [
    entries.length, first.sequence, first.at, first.message,
    last.sequence, last.at, last.message,
  ].join("|");
  if (signature === syncLogSignature) {
    if (forceFollow) followLatestSyncLog();
    return;
  }
  syncLogSignature = signature;
  const keepAtBottom = forceFollow || syncLogAutoFollow;
  const previousScrollTop = syncProgressLogList.scrollTop;
  const visibleEntry = Array.from(syncProgressLogList.children).find(
    item => item.offsetTop + item.offsetHeight >= previousScrollTop
  );
  const anchorSequence = visibleEntry?.dataset.sequence;
  const anchorOffset = visibleEntry
    ? visibleEntry.offsetTop - previousScrollTop : 0;
  syncLogRendering = true;
  syncProgressLogList.replaceChildren();
  if (!entries.length) {
    const empty = document.createElement("li");
    empty.className = "sync-progress-log-empty";
    empty.textContent = "任务启动后，这里会显示下载、解压、导入与 qfq 计算记录。";
    syncProgressLogList.append(empty);
    syncLogRendering = false;
    return;
  }
  for (const entry of entries) {
    const item = document.createElement("li");
    item.dataset.sequence = String(entry.sequence ?? "");
    item.dataset.level = ["success", "error"].includes(entry.level)
      ? entry.level : "info";
    const time = document.createElement("time");
    time.className = "sync-progress-log-time";
    time.dateTime = entry.at || "";
    time.textContent = formatLogTime(entry.at);
    const message = document.createElement("span");
    message.className = "sync-progress-log-message";
    message.textContent = entry.message || "状态已更新";
    item.append(time, message);
    syncProgressLogList.append(item);
  }
  requestAnimationFrame(() => {
    if (keepAtBottom) {
      syncProgressLogList.scrollTop = syncProgressLogList.scrollHeight;
      syncLogAutoFollow = true;
    } else {
      const anchor = anchorSequence
        ? syncProgressLogList.querySelector(`[data-sequence="${CSS.escape(anchorSequence)}"]`)
        : null;
      syncProgressLogList.scrollTop = anchor
        ? anchor.offsetTop - anchorOffset : previousScrollTop;
    }
    syncProgressLogLatest.hidden = syncLogAutoFollow;
    syncLogRendering = false;
  });
}

function renderSyncProgress(status, forceOpen = false) {
  const phaseLabels = {
    idle: "等待手动同步",
    starting: "正在准备同步任务",
    preparing: "正在校验远端文件链",
    downloading: "正在下载数据文件",
    extracting: "正在校验并解压数据文件",
    cached: "已命中本地缓存",
    importing: "正在导入行情并计算 qfq",
    completed: "数据同步完成",
    failed: "数据同步失败",
  };
  const phase = status.phase || (status.state === "running" ? "starting" : status.state);
  const generation = Number(status.generation || 0);
  const shouldOpen = forceOpen || (
    status.state === "running" && dismissedProgressGeneration !== generation
  );
  const openingDialog = shouldOpen && !syncProgressDialog.open;
  if (shouldOpen && !syncProgressDialog.open) syncProgressDialog.showModal();

  syncProgressPhase.textContent = phaseLabels[phase] || status.message || "正在处理";
  const totalFiles = Number(status.total || 0);
  const currentFile = Number(status.current || 0);
  syncProgressFileCount.textContent = `${currentFile} / ${totalFiles}`;
  syncProgressFile.textContent = status.current_file || "尚未开始处理文件";

  const downloadPercent = Math.max(0, Math.min(100, Number(status.download_percent || 0)));
  syncProgressDownload.value = downloadPercent;
  syncProgressDownload.textContent = `${downloadPercent}%`;
  syncProgressDownloadLabel.textContent = `${formatBytes(status.download_bytes)} / ${formatBytes(status.download_total_bytes)}`;

  const importedCsv = Number(status.package_current || (
    status.source_type === "local_snapshot" ? status.current : 0
  ) || 0);
  const totalCsv = Number(status.package_total || (
    status.source_type === "local_snapshot" ? status.total : 0
  ) || 0);
  const importPercent = totalCsv ? Math.min(100, importedCsv * 100 / totalCsv) : 0;
  syncProgressImport.value = importPercent;
  syncProgressImport.textContent = `${Math.round(importPercent)}%`;
  syncProgressImportLabel.textContent = `${importedCsv} / ${totalCsv}`;
  syncProgressCsv.textContent = status.current_csv || (
    status.source_type === "local_snapshot" ? status.current_file : null
  ) || (
    phase === "importing" ? "正在读取 CSV…" : "等待导入"
  );

  let currentFraction = 0;
  if (phase === "downloading") currentFraction = downloadPercent * 0.003;
  else if (["extracting", "cached"].includes(phase)) currentFraction = 0.35;
  else if (phase === "importing") currentFraction = 0.35 + importPercent * 0.0065;
  else if (phase === "completed") currentFraction = 1;
  const overall = totalFiles
    ? Math.min(100, ((Math.max(0, currentFile - 1) + currentFraction) / totalFiles) * 100)
    : phase === "completed" ? 100 : 0;
  syncProgressOverall.value = overall;
  syncProgressOverall.textContent = `${Math.round(overall)}%`;

  const newRows = Number(status.new_rows || 0);
  const revisedRows = Number(status.revised_rows || 0);
  const unchangedRows = Number(status.unchanged_rows || 0);
  syncProgressProcessedRows.textContent = `${(newRows + revisedRows + unchangedRows).toLocaleString("zh-CN")} 行`;
  syncProgressNewRows.textContent = `${newRows.toLocaleString("zh-CN")} 行`;
  syncProgressRevisedRows.textContent = `${revisedRows.toLocaleString("zh-CN")} 行`;
  syncProgressUnchangedRows.textContent = `${unchangedRows.toLocaleString("zh-CN")} 行`;
  syncProgressQfqRebuilt.textContent = `${Number(status.qfq_rebuilt || 0).toLocaleString("zh-CN")} 只`;
  syncProgressQfqAppended.textContent = `${Number(status.qfq_appended || 0).toLocaleString("zh-CN")} 只 / ${Number(status.qfq_appended_rows || 0).toLocaleString("zh-CN")} 行`;
  const newLogGeneration = syncLogGeneration !== generation;
  syncLogGeneration = generation;
  renderSyncLogs(status.logs, openingDialog || newLogGeneration);
  syncProgressMessage.textContent = status.state === "running"
    ? "同步在后台运行，关闭窗口不会中断任务。"
    : status.message || "同步状态已更新。";
}

function showStartingProgress(sourceType) {
  const startedAt = new Date().toISOString();
  renderSyncProgress({
    state: "running",
    phase: "starting",
    generation: Number(lastSyncStatus?.generation || 0) + 1,
    source_type: sourceType,
    current: 0,
    total: 0,
    message: "正在启动同步任务",
    logs: [{
      sequence: 1,
      at: startedAt,
      level: "info",
      message: sourceType === "google_drive"
        ? "正在向服务端创建 Google Drive 同步任务"
        : "正在向服务端创建本地文件同步任务",
    }],
  }, true);
}

syncProgressClose.addEventListener("click", () => {
  if (lastSyncStatus?.state === "running") {
    dismissedProgressGeneration = Number(lastSyncStatus.generation || 0);
  }
  syncProgressDialog.close();
});

function showState(name) {
  loadingState.hidden = name !== "loading";
  errorState.hidden = name !== "error";
  emptyState.hidden = name !== "empty";
  tableWrap.hidden = name !== "table";
}

function cell(label, value, className = "") {
  const item = document.createElement("td");
  item.dataset.label = label;
  item.textContent = value;
  if (className) item.className = className;
  return item;
}

function renderRows(items) {
  rows.replaceChildren();
  for (const item of items) {
    const row = document.createElement("tr");
    row.append(cell("市场", item.market));
    const codeCell = cell("代码", "", "data-code");
    const dailyLink = document.createElement("a");
    dailyLink.href = `/market?symbol=${encodeURIComponent(item.symbol)}`;
    dailyLink.textContent = item.symbol;
    dailyLink.title = "查看前复权日线行情";
    codeCell.append(dailyLink);
    row.append(codeCell);
    row.append(cell("名称", item.name));
    row.append(cell("币种", item.currency, "data-currency"));

    const sourceCell = cell("来源", "", "data-source");
    if (item.metadata_status === "pending") {
      const pending = document.createElement("span");
      pending.className = "metadata-badge";
      pending.textContent = "基础信息待补全";
      sourceCell.append(pending);
    } else {
      sourceCell.textContent = item.source;
    }
    row.append(sourceCell);
    row.append(cell("更新时间", new Date(item.updated_at).toLocaleString("zh-CN", { hour12: false }), "data-time"));
    rows.append(row);
  }
}

async function loadInstruments() {
  if (activeRequest) activeRequest.abort();
  activeRequest = new AbortController();
  showState("loading");
  resultSummary.textContent = "正在读取标的目录…";
  const parameters = new URLSearchParams({ q: searchFilter.value.trim() });
  try {
    const response = await fetch(`/api/instruments?${parameters}`, {
      signal: activeRequest.signal,
      headers: { Accept: "application/json" },
    });
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.error || "标的目录返回了未知错误");
    runtimeMarket.textContent = `${payload.market_label} · ${payload.runtime_market}`;
    marketDescription.textContent = `本实例只显示${payload.market_label}标的。${payload.adapter_status}。`;
    enrichmentStatus.textContent = payload.enrichment.last_error || payload.enrichment.message;
    enrichmentStatus.dataset.state = payload.enrichment.state;
    document.title = `${payload.market_label}标的目录 · common-stock`;
    const pending = payload.pending_count ? `，${payload.pending_count} 条待补全` : "";
    resultSummary.textContent = `显示 ${payload.count} 条，共 ${payload.total} 条目录记录${pending}`;
    if (payload.count === 0) {
      showState("empty");
      return;
    }
    renderRows(payload.items);
    showState("table");
    clearTimeout(refreshTimer);
    if (["scheduled", "running"].includes(payload.enrichment.state)) {
      refreshTimer = setTimeout(loadInstruments, 1500);
    }
  } catch (error) {
    if (error.name === "AbortError") return;
    errorMessage.textContent = "连接暂时中断，服务恢复后会自动重新读取。";
    resultSummary.textContent = "正在重新连接…";
    showState("error");
    clearTimeout(refreshTimer);
    refreshTimer = setTimeout(loadInstruments, 2000);
  }
}

function renderSyncStatus(status) {
  const generation = Number(status.generation || 0);
  const instance = status.instance_id || null;
  const serviceRestarted = latestSyncInstance !== null && instance !== latestSyncInstance;
  const interruptedRun = serviceRestarted && lastSyncStatus?.state === "running";
  if (serviceRestarted) {
    // The Web service restarted. Its in-memory run counter starts again from
    // zero, so accepting the new instance is more important than the old
    // generation ordering guard.
    latestSyncGeneration = 0;
  }
  latestSyncInstance = instance;
  if (generation < latestSyncGeneration) return false;
  latestSyncGeneration = generation;
  lastSyncStatus = status;
  renderSyncProgress(status);
  if (overviewProgressButton) {
    overviewProgressButton.hidden = generation < 1;
    overviewProgressButton.textContent = status.state === "running"
      ? "查看同步进度" : "查看上次同步";
  }
  return true;
}

async function loadSyncStatus() {
  clearTimeout(syncTimer);
  if (syncStatusRequest) syncStatusRequest.abort();
  syncStatusRequest = new AbortController();
  const request = syncStatusRequest;
  try {
    const response = await fetch("/api/data-sync", {
      signal: request.signal,
      headers: { Accept: "application/json" },
    });
    const status = await response.json();
    if (request !== syncStatusRequest) return;
    if (!response.ok) throw new Error(status.error || "无法读取同步状态");
    if (!renderSyncStatus(status)) return;
    if (status.state === "running" || status.remote_check_status === "checking") {
      syncTimer = setTimeout(loadSyncStatus, 1500);
    } else if (["unavailable", "missing_credentials"].includes(status.remote_check_status)) {
      syncTimer = setTimeout(loadSyncStatus, 60000);
    }
  } catch (error) {
    if (error.name === "AbortError" || request !== syncStatusRequest) return;
    syncTimer = setTimeout(loadSyncStatus, 3000);
  }
}

form.addEventListener("submit", (event) => {
  event.preventDefault();
  loadInstruments();
});
resetButton.addEventListener("click", () => {
  form.reset();
  loadInstruments();
});
retryButton.addEventListener("click", loadInstruments);

function importStatusLabel(status) {
  return ({
    running: "进行中",
    completed: "已完成",
    partial: "部分完成",
    failed: "失败",
  })[status] || status;
}

function importSourceLabel(item) {
  return item.source_type === "google_drive" ? "Google Drive" :
    item.source_type === "local_snapshot" ? "本地文件" : item.source_label;
}

function formatImportRange(item, emptyLabel = "范围待确认") {
  if (item.data_start_date && item.data_end_date) {
    return item.data_start_date === item.data_end_date
      ? item.data_end_date : `${item.data_start_date} → ${item.data_end_date}`;
  }
  return item.data_end_date || item.data_start_date || emptyLabel;
}

async function loadImportHistory() {
  const list = document.querySelector("#import-history-list");
  const count = document.querySelector("#import-history-count");
  if (!list || !count) return;
  try {
    const response = await fetch("/api/import-history?limit=12", {
      headers: { Accept: "application/json" },
    });
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.error || "无法读取导入记录");
    count.textContent = `最近 ${payload.count} 次`;
    list.replaceChildren();
    if (!payload.items.length) {
      const empty = document.createElement("p");
      empty.className = "import-history-empty";
      empty.textContent = "还没有导入记录。首次同步后会在这里保留来源、范围与结果。";
      list.append(empty);
      return;
    }
    for (const item of payload.items) {
      const record = document.createElement("details");
      record.className = "import-history-record";
      record.dataset.status = item.status;
      const summary = document.createElement("summary");
      const identity = document.createElement("span");
      identity.className = "import-history-identity";
      const badge = document.createElement("span");
      badge.className = "import-history-badge";
      badge.textContent = item.trigger_type === "automatic" ? "自动" : "手动";
      const source = document.createElement("strong");
      source.textContent = importSourceLabel(item);
      identity.append(badge, source);
      const range = document.createElement("span");
      range.className = "import-history-range";
      const addedRange = formatImportRange(item, "");
      range.textContent = addedRange ? `新增 ${addedRange}` :
        item.status === "completed" && Number(item.new_rows) === 0
          ? "无新增数据" : "新增范围待确认";
      const time = document.createElement("time");
      time.dateTime = item.started_at;
      time.textContent = new Date(item.started_at).toLocaleString("zh-CN", { hour12: false });
      const state = document.createElement("span");
      state.className = "import-history-state";
      state.textContent = importStatusLabel(item.status);
      summary.append(identity, range, time, state);

      const detail = document.createElement("div");
      detail.className = "import-history-detail";
      const metrics = document.createElement("dl");
      metrics.className = "import-history-metrics";
      for (const [label, value] of [
        ["导入文件", `${Number(item.imported_file_count).toLocaleString("zh-CN")} 个`],
        ["跳过文件", `${Number(item.skipped_file_count).toLocaleString("zh-CN")} 个`],
        ["新增数据", `${Number(item.new_rows).toLocaleString("zh-CN")} 行`],
        ["修订数据", `${Number(item.revised_rows).toLocaleString("zh-CN")} 行`],
        ["未变数据", `${Number(item.unchanged_rows).toLocaleString("zh-CN")} 行`],
        ["qfq 重算", `${Number(item.qfq_rebuilt).toLocaleString("zh-CN")} 只`],
      ]) {
        const metric = document.createElement("div");
        const term = document.createElement("dt");
        term.textContent = label;
        const description = document.createElement("dd");
        description.textContent = value;
        metric.append(term, description);
        metrics.append(metric);
      }
      const files = document.createElement("ul");
      files.className = "import-history-files";
      for (const file of item.files) {
        const row = document.createElement("li");
        const name = document.createElement("span");
        name.textContent = file.filename;
        const dates = document.createElement("small");
        const fileState = file.status === "skipped" ? " · 已跳过" :
          file.status === "failed" ? " · 失败" : "";
        dates.textContent = `${formatImportRange(file)}${fileState}`;
        row.append(name, dates);
        files.append(row);
      }
      detail.append(metrics, files);
      record.append(summary, detail);
      list.append(record);
    }
  } catch (error) {
    count.textContent = "暂不可用";
    list.innerHTML = '<p class="import-history-empty">导入记录暂时无法读取。</p>';
  }
}

overviewHistoryButton?.addEventListener("click", () => {
  if (!importHistoryDialog.open) importHistoryDialog.showModal();
  loadImportHistory();
});

importHistoryClose?.addEventListener("click", () => importHistoryDialog.close());

function dailyNumber(value, digits = 2) {
  const number = Number(value);
  return Number.isFinite(number)
    ? number.toLocaleString("zh-CN", { maximumFractionDigits: digits }) : "—";
}

function renderDailySelectionItem(item) {
  const record = document.createElement("details");
  record.className = "daily-selection-item";
  const summary = document.createElement("summary");
  const rank = document.createElement("span");
  rank.className = "daily-selection-rank";
  rank.textContent = item.final_rank == null ? "—" : `#${item.final_rank}`;
  const identity = document.createElement("span");
  identity.className = "daily-selection-identity";
  const symbol = document.createElement("a");
  symbol.href = `/market?symbol=${encodeURIComponent(item.symbol)}`;
  symbol.textContent = item.symbol;
  symbol.addEventListener("click", event => event.stopPropagation());
  const name = document.createElement("span");
  name.textContent = item.name || "名称未提供";
  identity.append(symbol, name);
  const close = document.createElement("span");
  close.className = "daily-selection-price";
  close.append(
    Object.assign(document.createElement("small"), { textContent: "收盘" }),
    Object.assign(document.createElement("strong"), {
      textContent: dailyNumber(item.close ?? item.decision_close, 3),
    }),
  );
  const change = document.createElement("span");
  const changeValue = Number(item.change_pct);
  change.className = "daily-selection-change";
  if (Number.isFinite(changeValue)) {
    change.dataset.sign = changeValue > 0 ? "positive" : changeValue < 0 ? "negative" : "flat";
    change.textContent = `${changeValue > 0 ? "+" : ""}${changeValue.toFixed(2)}%`;
  } else {
    change.textContent = "—";
  }
  const score = document.createElement("span");
  score.className = "daily-selection-score";
  score.append(
    Object.assign(document.createElement("small"), { textContent: "得分" }),
    Object.assign(document.createElement("strong"), {
      textContent: dailyNumber(item.score, 4),
    }),
  );
  summary.append(rank, identity, close, change, score);

  const factors = document.createElement("dl");
  factors.className = "daily-selection-factors";
  const entries = Object.entries(item.factor_values || {});
  if (!entries.length) {
    const empty = document.createElement("p");
    empty.textContent = "这条结果没有保存因子明细。";
    factors.append(empty);
  } else {
    for (const [key, value] of entries) {
      const field = document.createElement("div");
      const term = document.createElement("dt");
      term.textContent = key;
      const description = document.createElement("dd");
      description.textContent = dailyNumber(value, 6);
      field.append(term, description);
      factors.append(field);
    }
  }
  record.append(summary, factors);
  return record;
}

function renderDailySelectionControls(payload) {
  dailySelectionStrategies.replaceChildren();
  for (const strategy of payload.strategies || []) {
    const button = document.createElement("button");
    button.type = "button";
    button.dataset.strategyId = String(strategy.id);
    button.dataset.active = String(strategy.id) === String(payload.selected_strategy_id);
    button.dataset.enabled = String(Boolean(strategy.enabled));
    button.setAttribute("aria-pressed", button.dataset.active);
    button.append(
      Object.assign(document.createElement("strong"), { textContent: strategy.name }),
      Object.assign(document.createElement("span"), {
        textContent: strategy.latest_date
          ? `最新 ${strategy.latest_date} · ${strategy.selected_count || 0} 只${strategy.enabled ? "" : " · 未启用"}`
          : strategy.enabled ? "暂无正式结果" : "未启用 · 暂无正式结果",
      }),
    );
    dailySelectionStrategies.append(button);
  }
  dailySelectionDates.replaceChildren();
  for (const option of payload.date_options || []) {
    const button = document.createElement("button");
    button.type = "button";
    button.dataset.date = option.date;
    button.dataset.active = option.date === payload.date;
    button.setAttribute("aria-pressed", button.dataset.active);
    button.append(
      Object.assign(document.createElement("strong"), { textContent: option.date }),
      Object.assign(document.createElement("span"), {
        textContent: `${Number(option.selected_count).toLocaleString("zh-CN")} 只`,
      }),
    );
    dailySelectionDates.append(button);
  }
  if (!payload.date_options?.length) {
    const empty = document.createElement("p");
    empty.textContent = "当前策略还没有正式运行结果";
    dailySelectionDates.append(empty);
  }
}

async function loadDailySelections() {
  if (!dailySelectionList) return;
  const requestId = ++dailySelectionState.requestId;
  dailySelectionList.innerHTML = '<p class="daily-selection-empty">正在读取正式选股结果…</p>';
  const parameters = new URLSearchParams({
    limit: "10",
    offset: "0",
  });
  if (dailySelectionState.date) parameters.set("date", dailySelectionState.date);
  if (dailySelectionState.strategyId) parameters.set("strategy_id", dailySelectionState.strategyId);
  try {
    const response = await fetch(`/api/daily-selections?${parameters}`, {
      headers: { Accept: "application/json" },
    });
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.error || "无法读取每日选股结果");
    if (requestId !== dailySelectionState.requestId) return;
    dailySelectionState.date = payload.date;
    dailySelectionState.strategyId = payload.selected_strategy_id;
    dailySelectionState.payload = payload;
    renderDailySelectionControls(payload);
    dailySelectionList.replaceChildren();
    if (!payload.date) {
      dailySelectionMeta.textContent = "还没有正式每日选股记录。";
      dailySelectionTotal.textContent = "0 只";
      dailySelectionList.innerHTML = '<p class="daily-selection-empty">正式运行策略后，最新交易日的入选清单会出现在这里；测试选股和回跑结果不会混入。</p>';
    } else if (!payload.results.length && reset) {
      dailySelectionMeta.textContent = `${payload.date} · 当前策略没有入选股票`;
      dailySelectionTotal.textContent = "0 只";
      dailySelectionList.innerHTML = '<p class="daily-selection-empty">切换日期或策略查看其他正式选股结果。</p>';
    } else {
      const active = (payload.strategies || []).find(
        item => String(item.id) === String(payload.selected_strategy_id)
      );
      dailySelectionMeta.textContent = `${payload.date} · ${active?.name || "策略"} · 正式运行`;
      dailySelectionTotal.textContent = `${Number(payload.total).toLocaleString("zh-CN")} 只`;
      for (const item of payload.results) {
        dailySelectionList.append(renderDailySelectionItem(item));
      }
    }
    dailySelectionFooter.hidden = Number(payload.total) <= 10;
    dailySelectionAll.textContent = `查看全部 ${Number(payload.total).toLocaleString("zh-CN")} 只`;
  } catch (error) {
    if (requestId !== dailySelectionState.requestId) return;
    dailySelectionState.payload = null;
    dailySelectionMeta.textContent = "每日选股结果暂时无法读取";
    dailySelectionTotal.textContent = "—";
    dailySelectionList.innerHTML = '<p class="daily-selection-empty">服务恢复后刷新工作台重试。</p>';
    dailySelectionFooter.hidden = true;
  }
}

dailySelectionStrategies?.addEventListener("click", event => {
  const button = event.target.closest("button[data-strategy-id]");
  if (!button) return;
  dailySelectionState.strategyId = button.dataset.strategyId;
  dailySelectionState.date = null;
  loadDailySelections();
});

dailySelectionDates?.addEventListener("click", event => {
  const button = event.target.closest("button[data-date]");
  if (!button) return;
  dailySelectionState.date = button.dataset.date;
  loadDailySelections();
});

async function showAllDailySelections() {
  const source = dailySelectionState.payload;
  if (!source?.date || !source.selected_strategy_id || Number(source.total) <= 10) return;
  const requestId = ++dailySelectionState.dialogRequestId;
  const strategy = (source.strategies || []).find(
    item => String(item.id) === String(source.selected_strategy_id)
  );
  dailySelectionDialogTitle.textContent = strategy?.name || "全部选股结果";
  dailySelectionDialogMeta.textContent = `${source.date} · 正式运行`;
  dailySelectionDialogCount.textContent = `0 / ${Number(source.total).toLocaleString("zh-CN")} 只`;
  dailySelectionDialogList.innerHTML = '<p class="daily-selection-empty">正在读取全部结果…</p>';
  if (!dailySelectionDialog.open) dailySelectionDialog.showModal();
  let offset = 0;
  try {
    while (offset < Number(source.total)) {
      const parameters = new URLSearchParams({
        date: source.date,
        strategy_id: String(source.selected_strategy_id),
        limit: "200",
        offset: String(offset),
      });
      const response = await fetch(`/api/daily-selections?${parameters}`, {
        headers: { Accept: "application/json" },
      });
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.error || "无法读取全部选股结果");
      if (requestId !== dailySelectionState.dialogRequestId) return;
      if (offset === 0) dailySelectionDialogList.replaceChildren();
      const fragment = document.createDocumentFragment();
      for (const item of payload.results) fragment.append(renderDailySelectionItem(item));
      dailySelectionDialogList.append(fragment);
      offset += payload.results.length;
      dailySelectionDialogCount.textContent = `${offset.toLocaleString("zh-CN")} / ${Number(payload.total).toLocaleString("zh-CN")} 只`;
      if (!payload.has_more || !payload.results.length) break;
    }
  } catch (error) {
    if (requestId !== dailySelectionState.dialogRequestId) return;
    dailySelectionDialogList.innerHTML = '<p class="daily-selection-empty">全部结果读取失败，请关闭窗口后重试。</p>';
    dailySelectionDialogCount.textContent = "读取失败";
  }
}

dailySelectionAll?.addEventListener("click", showAllDailySelections);
dailySelectionDialogClose?.addEventListener("click", () => {
  dailySelectionDialog.close();
});
dailySelectionDialog?.addEventListener("close", () => {
  dailySelectionState.dialogRequestId += 1;
});

async function loadOverview() {
  try {
    const response = await fetch("/api/workspace-summary", { headers: { Accept: "application/json" } });
    const summary = await response.json();
    if (!response.ok) throw new Error(summary.error || "无法读取工作台摘要");
    window.updateCommonStockShellContext?.(summary);
    document.querySelector("#overview-market").textContent = `${summary.market_label} · ${summary.market}`;
    document.querySelector("#overview-instruments").textContent = `${summary.instrument_count.toLocaleString("zh-CN")} 条`;
    document.querySelector("#overview-pools").textContent = `${summary.pool_count.toLocaleString("zh-CN")} 个`;
    document.querySelector("#overview-remote-date").textContent = summary.remote_data_end_date || (
      summary.remote_check_status === "checking" ? "检查中" : "暂不可用"
    );
    document.querySelector("#overview-local-date").textContent = summary.local_data_end_date || "尚未同步";
    const syncCopy = document.querySelector("#overview-sync");
    if (summary.remote_check_status === "checking") {
      syncCopy.textContent = "正在只读检查 Drive 最新日期…";
    } else if (summary.remote_check_status !== "ready") {
      syncCopy.textContent = "Drive 暂不可用，远端同步已禁用；仍可从本地同步。";
    } else if (summary.sync_needed) {
      syncCopy.textContent = `远端已到 ${summary.remote_data_end_date}，本地为 ${summary.local_data_end_date || "空"}，需要同步。`;
    } else {
      syncCopy.textContent = `远端与本地均为 ${summary.local_data_end_date || summary.remote_data_end_date}，已是最新。`;
    }
    overviewRemoteSyncButton.disabled = summary.sync_state === "running"
      || summary.remote_check_status !== "ready" || !summary.sync_needed;
    overviewRemoteSyncButton.textContent = summary.sync_state === "running"
      ? "正在远端同步"
      : summary.remote_check_status === "checking"
        ? "正在检查远端版本"
        : summary.remote_check_status !== "ready"
          ? "远端暂不可用"
          : !summary.sync_needed ? "已是最新" : "从远端同步";
    overviewLocalSyncButton.disabled = summary.sync_state === "running";
    const availableGeneration = Number(
      summary.sync_generation || lastSyncStatus?.generation || 0
    );
    overviewProgressButton.hidden = availableGeneration < 1;
    overviewProgressButton.textContent = summary.sync_state === "running"
      ? "查看同步进度" : "查看上次同步";
    if (summary.sync_state === "running" && !overviewProgressStarted) {
      overviewProgressStarted = true;
      loadSyncStatus();
    } else if (summary.sync_state !== "running") {
      overviewProgressStarted = false;
    }
    document.title = `${summary.market_label}研究工作台 · common-stock`;
    if (summary.remote_check_status === "checking" || summary.sync_state === "running") {
      setTimeout(loadOverview, 1500);
    } else if (["unavailable", "missing_credentials"].includes(summary.remote_check_status)) {
      setTimeout(loadOverview, 60000);
    }
  } catch (error) {
    document.querySelector("#overview-sync").textContent = "服务恢复后重新打开工作台。";
  }
}

overviewRemoteSyncButton?.addEventListener("click", async () => {
  overviewRemoteSyncButton.disabled = true;
  overviewRemoteSyncButton.textContent = "正在启动…";
  showStartingProgress("google_drive");
  try {
    const response = await fetch("/api/data-sync", {
      method: "POST",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify({ source: "remote" }),
    });
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.error || "无法启动同步");
    renderSyncStatus(payload);
    renderSyncProgress(payload, true);
    syncTimer = setTimeout(loadSyncStatus, 500);
    setTimeout(loadOverview, 500);
  } catch (error) {
    document.querySelector("#overview-sync").textContent = "同步未能启动，请进入详细页查看状态。";
    overviewRemoteSyncButton.textContent = "重试远端同步";
    overviewRemoteSyncButton.disabled = false;
  }
});

overviewLocalSyncButton?.addEventListener("click", async () => {
  const syncCopy = document.querySelector("#overview-sync");
  overviewLocalSyncButton.disabled = true;
  overviewRemoteSyncButton.disabled = true;
  syncCopy.textContent = "正在打开本地文件夹选择器…";
  try {
    const selection = await fetch("/api/snapshot-directory/select", {
      method: "POST",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify({}),
    });
    const selected = await selection.json();
    if (!selection.ok) throw new Error(selected.error || "无法使用这个文件夹");
    syncCopy.textContent = "本地数据包已通过校验，正在启动同步…";
    showStartingProgress("local_snapshot");
    const response = await fetch("/api/data-sync", {
      method: "POST",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify({ source: "local" }),
    });
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.error || "无法启动本地同步");
    renderSyncStatus(payload);
    renderSyncProgress(payload, true);
    syncTimer = setTimeout(loadSyncStatus, 500);
    setTimeout(loadOverview, 500);
  } catch (error) {
    syncCopy.textContent = "本地同步未启动，可重试或在标的目录页手工输入路径。";
    overviewLocalSyncButton.disabled = false;
    setTimeout(loadOverview, 3000);
  }
});

overviewProgressButton?.addEventListener("click", () => {
  dismissedProgressGeneration = null;
  if (lastSyncStatus) renderSyncProgress(lastSyncStatus, true);
  else loadSyncStatus();
});

if (location.pathname === "/") {
  overviewView.hidden = false;
  directoryView.hidden = true;
  loadOverview();
  loadDailySelections();
  loadSyncStatus();
} else {
  overviewView.hidden = true;
  directoryView.hidden = false;
  loadInstruments();
}
