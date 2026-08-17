const form = document.querySelector("#market-form");
const symbolInput = document.querySelector("#symbol-input");
const symbolSuggestions = document.querySelector("#symbol-suggestions");
const rangeButtons = [...document.querySelectorAll("[data-range]")];
const canvas = document.querySelector("#market-canvas");
const stage = document.querySelector("#chart-stage");
const loading = document.querySelector("#chart-loading");
const empty = document.querySelector("#chart-empty");
const errorPanel = document.querySelector("#chart-error");
const errorMessage = document.querySelector("#chart-error-message");
const instrumentTitle = document.querySelector("#instrument-title");
const basisLabel = document.querySelector("#basis-label");
const quoteSymbol = document.querySelector("#quote-symbol");
const quoteDate = document.querySelector("#quote-date");
const quoteChange = document.querySelector("#quote-change");
const quoteChangeNote = document.querySelector("#quote-change-note");
const quoteClose = document.querySelector("#quote-close");
const quoteCloseSecondary = document.querySelector("#quote-close-secondary");
const quoteOpen = document.querySelector("#quote-open");
const quoteHigh = document.querySelector("#quote-high");
const quoteLow = document.querySelector("#quote-low");
const quoteMetrics = document.querySelector("#quote-metrics");
const chartCaption = document.querySelector("#chart-caption");
const resetViewButton = document.querySelector("#reset-view");
const historyStatus = document.querySelector("#history-status");

const HISTORY_PAGE_SIZE = 500;
const MAX_CACHED_BARS = 12000;
const MIN_VISIBLE_BARS = 12;
const MAX_VISIBLE_BARS = 12000;
const WHEEL_ZOOM_SENSITIVITY = .006;
const requestedFocusDate = new URLSearchParams(location.search).get("date");

let activeRange = "1y";
let bars = [];
let metadata;
let selectedIndex = -1;
let activeRequest;
let viewStart = 0;
let viewEnd = 0;
let dragState = null;
let wheelGesture = { mode: null, lastAt: 0, panRemainder: 0 };
let initialViewStart = 0;
let initialViewEnd = 0;
let historyRequest = null;
let historyExhausted = false;
let historyStatusTimer;
let selectedSymbol = null;
let suggestionItems = [];
let suggestionIndex = -1;
let suggestionRequest = null;
let suggestionTimer = null;

function classifyWheelGesture(deltaX, deltaY, shiftKey = false) {
  const horizontal = Math.abs(deltaX);
  const vertical = Math.abs(deltaY);
  if (Math.max(horizontal, vertical) < .75) return null;
  if (shiftKey) return "pan";
  if (horizontal > vertical * 1.15) return "pan";
  if (vertical > horizontal * 1.15) return "zoom";
  return horizontal >= vertical ? "pan" : "zoom";
}

function wheelZoomFactor(delta) {
  return Math.exp(Math.max(-100, Math.min(100, delta)) * WHEEL_ZOOM_SENSITIVITY);
}

function visibleBars() {
  return bars.slice(viewStart, viewEnd);
}

function resetView() {
  viewStart = initialViewStart;
  viewEnd = initialViewEnd;
  resetViewButton.disabled = true;
  if (selectedIndex < viewStart || selectedIndex >= viewEnd) selectedIndex = viewEnd - 1;
  updateReadout(selectedIndex);
  drawChart();
}

function setView(start, end) {
  const minimum = Math.min(MIN_VISIBLE_BARS, bars.length);
  const maximum = Math.min(MAX_VISIBLE_BARS, bars.length);
  const size = Math.max(minimum, Math.min(maximum, end - start));
  viewStart = Math.max(0, Math.min(bars.length - size, start));
  viewEnd = viewStart + size;
  resetViewButton.disabled = viewStart === initialViewStart && viewEnd === initialViewEnd;
  if (selectedIndex < viewStart || selectedIndex >= viewEnd) selectedIndex = viewEnd - 1;
  updateReadout(selectedIndex);
  drawChart();
}

function setHistoryStatus(message, persistent = false) {
  clearTimeout(historyStatusTimer);
  historyStatus.textContent = message;
  if (message && !persistent) {
    historyStatusTimer = setTimeout(() => { historyStatus.textContent = ""; }, 2400);
  }
}

function previousDate(value) {
  const date = new Date(`${value}T00:00:00Z`);
  date.setUTCDate(date.getUTCDate() - 1);
  return date.toISOString().slice(0, 10);
}

async function loadEarlierBars() {
  if (!bars.length || historyRequest || historyExhausted) return;
  if (bars.length >= MAX_CACHED_BARS) {
    historyExhausted = true;
    setHistoryStatus(`已达到页面缓存上限（${MAX_CACHED_BARS} 日）`, true);
    return;
  }
  const symbol = metadata.symbol;
  const earliest = bars[0].trade_date;
  const controller = new AbortController();
  historyRequest = controller;
  setHistoryStatus("正在加载更早行情…", true);
  try {
    const parameters = new URLSearchParams({
      symbol,
      end: previousDate(earliest),
      limit: String(Math.min(HISTORY_PAGE_SIZE, MAX_CACHED_BARS - bars.length)),
      offset: "0",
      order: "desc",
    });
    const response = await fetch(`/api/market-data/daily?${parameters}`, {
      signal: controller.signal,
      headers: { Accept: "application/json" },
    });
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.error || "更早行情接口返回未知错误");
    if (controller !== historyRequest || metadata.symbol !== symbol) return;
    const known = new Set(bars.map(bar => bar.trade_date));
    const earlier = payload.bars.filter(bar => !known.has(bar.trade_date)).reverse();
    if (!earlier.length) {
      historyExhausted = true;
      setHistoryStatus("已到达最早历史", true);
      return;
    }
    bars = [...earlier, ...bars];
    viewStart += earlier.length;
    viewEnd += earlier.length;
    initialViewStart += earlier.length;
    initialViewEnd += earlier.length;
    selectedIndex += earlier.length;
    historyExhausted = payload.count < Number(parameters.get("limit"));
    setHistoryStatus(
      historyExhausted ? `已加载 ${earlier.length} 日 · 已到最早历史` : `已加载更早 ${earlier.length} 个交易日`,
      historyExhausted,
    );
    updateReadout(selectedIndex);
    drawChart();
  } catch (error) {
    if (error.name !== "AbortError") setHistoryStatus("更早行情加载失败，可继续向左重试", true);
  } finally {
    if (historyRequest === controller) historyRequest = null;
  }
}

function requestEarlierNearBoundary(requestedStart) {
  if (requestedStart <= 2 && viewStart <= 2) void loadEarlierBars();
}

function setState(name, message = "") {
  loading.hidden = name !== "loading";
  empty.hidden = name !== "empty";
  errorPanel.hidden = name !== "error";
  canvas.hidden = name !== "ready";
  if (message) errorMessage.textContent = message;
}

function isoDate(value) {
  const year = value.getFullYear();
  const month = String(value.getMonth() + 1).padStart(2, "0");
  const day = String(value.getDate()).padStart(2, "0");
  return `${year}-${month}-${day}`;
}

function rangeStart(range) {
  if (range === "all") return "";
  const value = new Date();
  if (range === "3m") value.setMonth(value.getMonth() - 3);
  if (range === "1y") value.setFullYear(value.getFullYear() - 1);
  if (range === "3y") value.setFullYear(value.getFullYear() - 3);
  return isoDate(value);
}

function formatNumber(value, unit = "") {
  if (value === null || value === undefined || !Number.isFinite(Number(value))) return "—";
  const number = Number(value);
  if (unit === "CNY") {
    if (Math.abs(number) >= 1e8) return `${(number / 1e8).toFixed(2)} 亿`;
    if (Math.abs(number) >= 1e4) return `${(number / 1e4).toFixed(2)} 万`;
  }
  if (unit === "股" && Math.abs(number) >= 1e4) {
    return `${(number / 1e4).toFixed(2)} 万股`;
  }
  return `${new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 2 }).format(number)}${unit ? ` ${unit}` : ""}`;
}

function metricSpecs() {
  return metadata?.display_spec?.lower_metrics || [];
}

function defaultMetricSpec() {
  const metrics = metricSpecs();
  const key = metadata?.display_spec?.default_lower_metric_key;
  return metrics.find(metric => metric.key === key) || metrics[0] || null;
}

function metricValue(bar, spec) {
  if (!spec || bar[spec.field] === null || bar[spec.field] === undefined) return NaN;
  const scale = Number(spec.scale || 1);
  return Number(bar[spec.field]) / scale;
}

function updateReadout(index) {
  if (!bars.length || index < 0) {
    quoteDate.textContent = "暂无交易日";
    quoteChange.textContent = "—";
    quoteChange.dataset.tone = "flat";
    quoteClose.textContent = "—";
    quoteCloseSecondary.textContent = "—";
    quoteOpen.textContent = "—";
    quoteHigh.textContent = "—";
    quoteLow.textContent = "—";
    quoteMetrics.replaceChildren();
    return;
  }
  const bar = bars[index];
  const close = Number(bar.close);
  const previousClose = index > 0 ? Number(bars[index - 1].close) : NaN;
  const changePercent = Number.isFinite(previousClose) && previousClose !== 0
    ? (close - previousClose) / previousClose * 100
    : NaN;
  const tone = !Number.isFinite(changePercent) || changePercent === 0
    ? "flat" : changePercent > 0 ? "rise" : "fall";
  quoteDate.textContent = bar.trade_date;
  quoteChange.textContent = Number.isFinite(changePercent)
    ? `${changePercent > 0 ? "+" : ""}${changePercent.toFixed(2)}%`
    : "—";
  quoteChange.dataset.tone = tone;
  quoteChangeNote.textContent = Number.isFinite(previousClose)
    ? `较前收 ${previousClose.toFixed(2)}` : "较前一交易日";
  quoteClose.textContent = close.toFixed(2);
  quoteCloseSecondary.textContent = close.toFixed(2);
  quoteOpen.textContent = Number(bar.open).toFixed(2);
  quoteHigh.textContent = Number(bar.high).toFixed(2);
  quoteLow.textContent = Number(bar.low).toFixed(2);
  const primary = defaultMetricSpec();
  const auxiliary = metricSpecs().filter(metric => metric.key !== primary?.key);
  quoteMetrics.replaceChildren();
  [primary, ...auxiliary].filter(Boolean).forEach(metric => {
    if (bar[metric.field] === null || bar[metric.field] === undefined) return;
    const row = document.createElement("div");
    const label = document.createElement("span");
    const value = document.createElement("strong");
    label.textContent = metric.label;
    value.textContent = formatNumber(metricValue(bar, metric), metric.unit);
    row.append(label, value);
    quoteMetrics.append(row);
  });
}

function colors() {
  const style = getComputedStyle(document.documentElement);
  return {
    ink: style.getPropertyValue("--ink").trim(),
    muted: style.getPropertyValue("--muted").trim(),
    line: style.getPropertyValue("--line").trim(),
    grid: style.getPropertyValue("--chart-grid").trim(),
    rise: style.getPropertyValue("--rise").trim(),
    fall: style.getPropertyValue("--fall").trim(),
    surface: style.getPropertyValue("--surface").trim(),
  };
}

function drawChart() {
  if (!bars.length || canvas.hidden) return;
  const shownBars = visibleBars();
  if (!shownBars.length) return;
  const rect = canvas.getBoundingClientRect();
  const dpr = window.devicePixelRatio || 1;
  canvas.width = Math.max(1, Math.round(rect.width * dpr));
  canvas.height = Math.max(1, Math.round(rect.height * dpr));
  const ctx = canvas.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  const width = rect.width;
  const height = rect.height;
  const palette = colors();
  ctx.clearRect(0, 0, width, height);
  ctx.fillStyle = palette.surface;
  ctx.fillRect(0, 0, width, height);

  const plot = { left: 16, right: width - 76, top: 20 };
  const bottom = height - 34;
  const metricHeight = Math.max(82, height * .18);
  const gap = 34;
  const priceBottom = bottom - metricHeight - gap;
  const plotWidth = Math.max(10, plot.right - plot.left);
  const priceHeight = Math.max(80, priceBottom - plot.top);
  const lows = shownBars.map(bar => Number(bar.low));
  const highs = shownBars.map(bar => Number(bar.high));
  let priceMin = Math.min(...lows);
  let priceMax = Math.max(...highs);
  const padding = Math.max((priceMax - priceMin) * .06, priceMax * .002, .01);
  priceMin -= padding;
  priceMax += padding;
  const priceY = value => plot.top + (priceMax - value) / (priceMax - priceMin) * priceHeight;

  ctx.font = "11px ui-monospace, SFMono-Regular, Menlo, monospace";
  ctx.lineWidth = 1;
  for (let tick = 0; tick <= 5; tick += 1) {
    const y = plot.top + priceHeight * tick / 5;
    const value = priceMax - (priceMax - priceMin) * tick / 5;
    ctx.strokeStyle = palette.grid;
    ctx.beginPath(); ctx.moveTo(plot.left, y + .5); ctx.lineTo(plot.right, y + .5); ctx.stroke();
    ctx.fillStyle = palette.muted;
    ctx.textAlign = "left";
    ctx.fillText(value.toFixed(2), plot.right + 9, y + 4);
  }

  const step = plotWidth / shownBars.length;
  const bodyWidth = Math.max(.7, Math.min(8, step * .66));
  shownBars.forEach((bar, index) => {
    const x = plot.left + step * (index + .5);
    const open = priceY(Number(bar.open));
    const close = priceY(Number(bar.close));
    const high = priceY(Number(bar.high));
    const low = priceY(Number(bar.low));
    const color = Number(bar.close) >= Number(bar.open) ? palette.rise : palette.fall;
    ctx.strokeStyle = color;
    ctx.fillStyle = color;
    ctx.beginPath(); ctx.moveTo(x, high); ctx.lineTo(x, low); ctx.stroke();
    const top = Math.min(open, close);
    const bodyHeight = Math.max(1, Math.abs(close - open));
    ctx.fillRect(x - bodyWidth / 2, top, bodyWidth, bodyHeight);
  });

  const primary = defaultMetricSpec();
  const metricTop = priceBottom + gap;
  const metricValues = shownBars.map(bar => {
    const value = metricValue(bar, primary);
    return Number.isFinite(value) && value >= 0 ? value : 0;
  });
  const metricMax = Math.max(...metricValues, 1);
  ctx.strokeStyle = palette.grid;
  ctx.beginPath(); ctx.moveTo(plot.left, metricTop - 8); ctx.lineTo(plot.right, metricTop - 8); ctx.stroke();
  shownBars.forEach((bar, index) => {
    const x = plot.left + step * (index + .5);
    const value = metricValues[index];
    const barHeight = value / metricMax * metricHeight;
    ctx.fillStyle = Number(bar.close) >= Number(bar.open) ? palette.rise : palette.fall;
    ctx.globalAlpha = .72;
    ctx.fillRect(x - bodyWidth / 2, bottom - barHeight, bodyWidth, barHeight);
  });
  ctx.globalAlpha = 1;
  ctx.fillStyle = palette.muted;
  ctx.textAlign = "left";
  ctx.fillText(primary ? `${primary.label} · ${primary.unit}` : "底部指标", plot.left, metricTop + 7);
  ctx.textAlign = "left";
  ctx.fillText(formatNumber(metricMax, primary?.unit || ""), plot.right + 9, metricTop + 4);

  const tickCount = Math.min(5, shownBars.length);
  for (let tick = 0; tick < tickCount; tick += 1) {
    const index = tickCount === 1 ? 0 : Math.round((shownBars.length - 1) * tick / (tickCount - 1));
    const x = plot.left + step * (index + .5);
    ctx.fillStyle = palette.muted;
    ctx.textAlign = tick === 0 ? "left" : tick === tickCount - 1 ? "right" : "center";
    ctx.fillText(shownBars[index].trade_date, x, height - 12);
  }

  if (selectedIndex >= viewStart && selectedIndex < viewEnd) {
    const x = plot.left + step * (selectedIndex - viewStart + .5);
    const closeY = priceY(Number(bars[selectedIndex].close));
    ctx.strokeStyle = palette.muted;
    ctx.setLineDash([3, 4]);
    ctx.beginPath(); ctx.moveTo(x, plot.top); ctx.lineTo(x, bottom); ctx.stroke();
    ctx.beginPath(); ctx.moveTo(plot.left, closeY); ctx.lineTo(plot.right, closeY); ctx.stroke();
    ctx.setLineDash([]);
  }
}

function selectFromPointer(event) {
  if (!bars.length || dragState) return;
  const rect = canvas.getBoundingClientRect();
  const left = 16;
  const right = rect.width - 76;
  const x = Math.max(left, Math.min(right, event.clientX - rect.left));
  selectedIndex = viewStart + Math.max(0, Math.min(viewEnd - viewStart - 1, Math.floor((x - left) / (right - left) * (viewEnd - viewStart))));
  updateReadout(selectedIndex);
  drawChart();
}

async function fetchBars(symbol, range) {
  if (activeRequest) activeRequest.abort();
  if (historyRequest) historyRequest.abort();
  historyRequest = null;
  historyExhausted = false;
  setHistoryStatus("");
  activeRequest = new AbortController();
  const request = activeRequest;
  setState("loading");
  bars = [];
  viewStart = 0;
  viewEnd = 0;
  selectedIndex = -1;
  initialViewStart = 0;
  initialViewEnd = 0;
  let offset = 0;
  let firstPayload;
  while (true) {
    const parameters = new URLSearchParams({ symbol, limit: "2000", offset: String(offset) });
    const start = rangeStart(range);
    if (start) parameters.set("start", start);
    const response = await fetch(`/api/market-data/daily?${parameters}`, {
      signal: request.signal,
      headers: { Accept: "application/json" },
    });
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.error || "行情接口返回未知错误");
    if (!firstPayload) firstPayload = payload;
    bars.push(...payload.bars);
    if (!payload.has_more) break;
    offset += payload.count;
    if (offset >= 40000 || payload.count === 0) throw new Error("所选区间数据量超过页面读取上限");
  }
  if (request !== activeRequest) return;
  metadata = firstPayload;
  const primary = defaultMetricSpec();
  const auxiliary = metricSpecs().filter(metric => metric.key !== primary?.key);
  basisLabel.textContent = `${metadata.display_spec.price_label}（${metadata.display_spec.price_unit}） + 默认 ${primary.label}（${primary.unit}）${auxiliary.length ? `；辅助 ${auxiliary.map(metric => `${metric.label}（${metric.unit}）`).join(" / ")}` : ""}`;
  chartCaption.textContent = `${metadata.display_spec.price_label}；底部显示 ${primary.label}（${primary.unit}）`;
  instrumentTitle.textContent = `${metadata.name} · ${metadata.symbol}`;
  document.title = `${metadata.name} ${metadata.symbol} · 日线行情`;
  quoteSymbol.textContent = `${metadata.name} / ${metadata.symbol}`;
  selectedSymbol = metadata.symbol;
  symbolInput.value = `${metadata.name} · ${metadata.symbol}`;
  history.replaceState(null, "", `/market?symbol=${encodeURIComponent(symbol)}&range=${range}${requestedFocusDate?`&date=${encodeURIComponent(requestedFocusDate)}`:""}`);
  if (!bars.length) {
    setState("empty");
    updateReadout(-1);
    return;
  }
  const focusIndex=requestedFocusDate?bars.findIndex(bar=>bar.trade_date===requestedFocusDate):-1;
  selectedIndex = focusIndex>=0?focusIndex:bars.length - 1;
  if(focusIndex>=0&&bars.length>180){initialViewStart=Math.max(0,focusIndex-120);initialViewEnd=Math.min(bars.length,initialViewStart+180);initialViewStart=Math.max(0,initialViewEnd-180)}else{initialViewStart=0;initialViewEnd=bars.length}
  historyExhausted = range === "all";
  if (historyExhausted) setHistoryStatus("已到达最早历史", true);
  resetView();
  updateReadout(selectedIndex);
  setState("ready");
  drawChart();
}

function closeSymbolSuggestions() {
  suggestionItems = [];
  suggestionIndex = -1;
  symbolSuggestions.replaceChildren();
  symbolSuggestions.hidden = true;
  symbolInput.setAttribute("aria-expanded", "false");
  symbolInput.removeAttribute("aria-activedescendant");
}

function highlightSymbolSuggestion(index) {
  if (!suggestionItems.length) return;
  suggestionIndex = (index + suggestionItems.length) % suggestionItems.length;
  [...symbolSuggestions.children].forEach((item, itemIndex) => {
    const active = itemIndex === suggestionIndex;
    item.dataset.active = String(active);
    item.setAttribute("aria-selected", String(active));
    if (active) {
      symbolInput.setAttribute("aria-activedescendant", item.id);
      item.scrollIntoView({ block: "nearest" });
    }
  });
}

function renderSymbolSuggestions(items) {
  suggestionItems = items;
  suggestionIndex = -1;
  symbolSuggestions.replaceChildren();
  for (const [index, item] of items.entries()) {
    const option = document.createElement("li");
    option.id = `symbol-suggestion-${index}`;
    option.dataset.index = String(index);
    option.setAttribute("role", "option");
    option.setAttribute("aria-selected", "false");
    option.append(
      Object.assign(document.createElement("strong"), { textContent: item.name }),
      Object.assign(document.createElement("span"), { textContent: item.symbol }),
    );
    symbolSuggestions.append(option);
  }
  symbolSuggestions.hidden = !items.length;
  symbolInput.setAttribute("aria-expanded", String(Boolean(items.length)));
}

async function searchSymbols(query) {
  if (suggestionRequest) suggestionRequest.abort();
  if (!query.trim()) {
    closeSymbolSuggestions();
    return [];
  }
  const controller = new AbortController();
  suggestionRequest = controller;
  try {
    const parameters = new URLSearchParams({ q: query.trim(), limit: "12" });
    const response = await fetch(`/api/instrument-suggestions?${parameters}`, {
      signal: controller.signal,
      headers: { Accept: "application/json" },
    });
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.error || "无法搜索标的");
    if (controller !== suggestionRequest) return [];
    renderSymbolSuggestions(payload.items || []);
    return payload.items || [];
  } catch (error) {
    if (error.name !== "AbortError") closeSymbolSuggestions();
    return [];
  } finally {
    if (suggestionRequest === controller) suggestionRequest = null;
  }
}

function selectSymbolSuggestion(item) {
  if (suggestionRequest) suggestionRequest.abort();
  suggestionRequest = null;
  selectedSymbol = item.symbol;
  symbolInput.value = `${item.name} · ${item.symbol}`;
  closeSymbolSuggestions();
}

async function load(symbolOverride = null) {
  const typed = symbolInput.value.trim();
  const direct = typed.toUpperCase().match(/(?:^|\s|·)([0-9]{6}\.(?:SH|SZ|BJ))(?:$|\s)/)?.[1];
  let symbol = symbolOverride || selectedSymbol || direct;
  if (!symbol) {
    const candidates = suggestionItems.length
      ? suggestionItems : await searchSymbols(typed);
    if (candidates.length) {
      selectSymbolSuggestion(candidates[Math.max(0, suggestionIndex)]);
      symbol = selectedSymbol;
    }
  }
  if (!symbol) {
    closeSymbolSuggestions();
    setState("error", "没有匹配的 A 股标的，请输入代码或名称并从下拉候选中选择。");
    return;
  }
  try {
    await fetchBars(symbol, activeRange);
  } catch (error) {
    if (error.name === "AbortError") return;
    setState("error", error.message || "无法读取行情，请稍后重试。");
  }
}

form.addEventListener("submit", event => { event.preventDefault(); load(); });
symbolInput.addEventListener("input", () => {
  selectedSymbol = null;
  closeSymbolSuggestions();
  clearTimeout(suggestionTimer);
  suggestionTimer = setTimeout(() => { void searchSymbols(symbolInput.value); }, 160);
});
symbolInput.addEventListener("focus", () => {
  if (!selectedSymbol && symbolInput.value.trim()) void searchSymbols(symbolInput.value);
});
symbolInput.addEventListener("keydown", event => {
  if (event.key === "ArrowDown" && suggestionItems.length) {
    event.preventDefault();
    highlightSymbolSuggestion(suggestionIndex + 1);
  } else if (event.key === "ArrowUp" && suggestionItems.length) {
    event.preventDefault();
    highlightSymbolSuggestion(suggestionIndex - 1);
  } else if (event.key === "Escape") {
    closeSymbolSuggestions();
  } else if (event.key === "Enter" && suggestionItems.length) {
    event.preventDefault();
    selectSymbolSuggestion(suggestionItems[Math.max(0, suggestionIndex)]);
    void load();
  }
});
symbolSuggestions.addEventListener("pointerdown", event => event.preventDefault());
symbolSuggestions.addEventListener("click", event => {
  const option = event.target.closest("[data-index]");
  if (!option) return;
  selectSymbolSuggestion(suggestionItems[Number(option.dataset.index)]);
  void load();
});
document.addEventListener("pointerdown", event => {
  if (!form.contains(event.target)) closeSymbolSuggestions();
});
rangeButtons.forEach(button => button.addEventListener("click", () => {
  activeRange = button.dataset.range;
  rangeButtons.forEach(item => item.classList.toggle("is-active", item === button));
  load();
}));
canvas.addEventListener("pointermove", selectFromPointer);
canvas.addEventListener("wheel", event => {
  if (!bars.length) return;
  event.preventDefault();
  const rect = canvas.getBoundingClientRect();
  const now = performance.now();
  if (now - wheelGesture.lastAt > 180) {
    wheelGesture = { mode: null, lastAt: now, panRemainder: 0 };
  }
  const requestedMode = classifyWheelGesture(event.deltaX, event.deltaY, event.shiftKey);
  if (!requestedMode) return;
  if (!wheelGesture.mode) wheelGesture.mode = requestedMode;
  wheelGesture.lastAt = now;
  const unit = event.deltaMode === WheelEvent.DOM_DELTA_LINE ? 16 : event.deltaMode === WheelEvent.DOM_DELTA_PAGE ? rect.width : 1;
  if (wheelGesture.mode === "pan") {
    const rawDelta = event.shiftKey && Math.abs(event.deltaX) < Math.abs(event.deltaY) ? event.deltaY : event.deltaX;
    const currentSize = viewEnd - viewStart;
    wheelGesture.panRemainder += rawDelta * unit / Math.max(1, rect.width - 92) * currentSize;
    const shift = Math.trunc(wheelGesture.panRemainder);
    if (shift) {
      wheelGesture.panRemainder -= shift;
      const requestedStart = viewStart + shift;
      setView(requestedStart, viewEnd + shift);
      if (shift < 0) requestEarlierNearBoundary(requestedStart);
    }
    return;
  }
  const ratio = Math.max(0, Math.min(1, (event.clientX - rect.left - 16) / Math.max(1, rect.width - 92)));
  const currentSize = viewEnd - viewStart;
  const scaledDelta = Math.max(-100, Math.min(100, event.deltaY * unit));
  const factor = wheelZoomFactor(scaledDelta);
  const nextSize = Math.max(
    Math.min(MIN_VISIBLE_BARS, bars.length),
    Math.min(MAX_VISIBLE_BARS, bars.length, Math.round(currentSize * factor)),
  );
  if (nextSize === currentSize) return;
  const anchor = viewStart + ratio * currentSize;
  setView(Math.round(anchor - ratio * nextSize), Math.round(anchor - ratio * nextSize) + nextSize);
}, { passive: false });
canvas.addEventListener("pointerdown", event => {
  if (!bars.length) return;
  dragState = { pointerId: event.pointerId, x: event.clientX, start: viewStart, size: viewEnd - viewStart };
  canvas.setPointerCapture(event.pointerId);
  canvas.classList.add("is-dragging");
});
canvas.addEventListener("pointermove", event => {
  if (!dragState || event.pointerId !== dragState.pointerId) return;
  const plotWidth = Math.max(1, canvas.getBoundingClientRect().width - 92);
  const shift = Math.round((dragState.x - event.clientX) / plotWidth * dragState.size);
  const requestedStart = dragState.start + shift;
  setView(requestedStart, requestedStart + dragState.size);
  if (shift < 0) requestEarlierNearBoundary(requestedStart);
});
function endDrag(event) {
  if (!dragState || event.pointerId !== dragState.pointerId) return;
  dragState = null;
  canvas.classList.remove("is-dragging");
}
canvas.addEventListener("pointerup", endDrag);
canvas.addEventListener("pointercancel", endDrag);
canvas.addEventListener("dblclick", resetView);
canvas.addEventListener("pointerleave", () => { selectedIndex = viewEnd - 1; updateReadout(selectedIndex); drawChart(); });
canvas.addEventListener("keydown", event => {
  if (!bars.length || !["ArrowLeft", "ArrowRight", "+", "=", "-", "0"].includes(event.key)) return;
  event.preventDefault();
  if (event.key === "0") { resetView(); return; }
  if (["+", "=", "-"].includes(event.key)) {
    const size = viewEnd - viewStart;
    const next = Math.round(size * (event.key === "-" ? 1.22 : .82));
    const center = (viewStart + viewEnd) / 2;
    setView(Math.round(center - next / 2), Math.round(center + next / 2));
    return;
  }
  const direction = event.key === "ArrowLeft" ? -1 : 1;
  selectedIndex = Math.max(viewStart, Math.min(viewEnd - 1, selectedIndex + direction));
  updateReadout(selectedIndex);
  drawChart();
});
resetViewButton.addEventListener("click", resetView);
new ResizeObserver(drawChart).observe(stage);

const initial = new URLSearchParams(location.search);
selectedSymbol = (initial.get("symbol") || "000001.SZ").toUpperCase();
symbolInput.value = selectedSymbol;
if (["3m", "1y", "3y", "all"].includes(initial.get("range"))) activeRange = initial.get("range");
rangeButtons.forEach(button => button.classList.toggle("is-active", button.dataset.range === activeRange));
load(selectedSymbol);
