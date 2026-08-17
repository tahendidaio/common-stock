const shellTarget = document.querySelector("#global-shell");

if (shellTarget) {
  const path = location.pathname;
  const section = path === "/" ? "overview" : path.startsWith("/pools") ? "pools" : path.startsWith("/factors") ? "factors" : path.startsWith("/strategies") ? "strategies" : path.startsWith("/market") ? "market" : "instruments";
  const nav = [
    ["overview", "/", "工作台"],
    ["instruments", "/instruments", "标的目录"],
    ["pools", "/pools", "股票池"],
    ["strategies", "/strategies", "策略"],
    ["factors", "/factors", "因子库"],
    ["market", "/market", "行情"],
  ];
  const inner = document.createElement("div"); inner.className = "global-shell__inner";
  const brand = document.createElement("a"); brand.className = "global-shell__brand"; brand.href = "/"; brand.textContent = "COMMON STOCK";
  const navigation = document.createElement("nav"); navigation.className = "global-shell__nav"; navigation.setAttribute("aria-label", "全局导航");
  nav.forEach(([key, href, label]) => { const link = document.createElement("a"); link.href = href; link.textContent = label; if (key === section) link.setAttribute("aria-current", "page"); navigation.append(link); });
  const context = document.createElement("div"); context.className = "global-shell__context"; context.innerHTML = "<strong>CN_A</strong> · 正在读取运行状态";
  inner.append(brand, navigation, context); shellTarget.append(inner);
  window.updateCommonStockShellContext = summary => {
    context.innerHTML = `<strong>${summary.market}</strong> · ${summary.instrument_count.toLocaleString("zh-CN")} 标的 · 数据至 ${summary.latest_trade_date || "暂无"}`;
  };
  if (path !== "/") {
    fetch("/api/workspace-summary", { headers: { Accept: "application/json" } })
      .then(response => response.ok ? response.json() : Promise.reject())
      .then(window.updateCommonStockShellContext)
      .catch(() => { context.innerHTML = "<strong>CN_A</strong> · 状态暂不可用"; });
  }
}
