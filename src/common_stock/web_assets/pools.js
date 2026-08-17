const poolList = document.querySelector("#pool-list");
const poolEmpty = document.querySelector("#pool-empty");
const poolCount = document.querySelector("#pool-count");
const createForm = document.querySelector("#create-pool-form");
const poolName = document.querySelector("#pool-name");
const poolDescription = document.querySelector("#pool-description");
const pageStatus = document.querySelector("#page-status");
const selectEmpty = document.querySelector("#select-empty");
const poolContent = document.querySelector("#pool-content");
const activePoolName = document.querySelector("#active-pool-name");
const activePoolDescription = document.querySelector("#active-pool-description");
const deletePoolButton = document.querySelector("#delete-pool");
const memberCount = document.querySelector("#member-count");
const memberList = document.querySelector("#member-list");
const memberEmpty = document.querySelector("#member-empty");
const memberPagination = document.querySelector("#member-pagination");
const memberPrevious = document.querySelector("#member-previous");
const memberPage = document.querySelector("#member-page");
const memberNext = document.querySelector("#member-next");
const candidateForm = document.querySelector("#candidate-form");
const candidateSearch = document.querySelector("#candidate-search");
const candidateList = document.querySelector("#candidate-list");
const candidateEmpty = document.querySelector("#candidate-empty");

let pools = [];
let activePoolId = null;
let currentQuery = "";
const MEMBER_PAGE_SIZE = 100;
let memberOffset = 0;

function status(message, error = false) {
  pageStatus.textContent = message;
  pageStatus.dataset.error = String(error);
}

async function request(path, options = {}) {
  const response = await fetch(path, { headers: { Accept: "application/json", ...(options.body ? { "Content-Type": "application/json" } : {}) }, ...options });
  const payload = await response.json();
  if (!response.ok) throw new Error(payload.error || "请求失败");
  return payload;
}

function row(item, action, label, disabled = false) {
  const element = document.createElement("div"); element.className = "instrument-row";
  const code = document.createElement("code"); code.textContent = item.symbol;
  const name = document.createElement("span"); name.textContent = item.name;
  const button = document.createElement("button"); button.type = "button"; button.textContent = label; button.disabled = disabled;
  if (!disabled) button.addEventListener("click", action);
  element.append(code, name, button); return element;
}

function renderPools() {
  poolList.replaceChildren(); poolCount.textContent = `${pools.length} 个`; poolEmpty.hidden = pools.length > 0;
  pools.forEach(pool => {
    const button = document.createElement("button"); button.type = "button"; button.className = `pool-card${pool.id === activePoolId ? " is-active" : ""}`;
    const name = document.createElement("strong"); name.textContent = pool.name;
    const count = document.createElement("span"); count.textContent = `${pool.member_count} 只`;
    const description = document.createElement("span"); description.textContent = pool.description || "无说明";
    button.append(name, count, description); button.addEventListener("click", () => selectPool(pool.id)); poolList.append(button);
  });
}

async function loadPools(selectId = activePoolId) {
  const payload = await request("/api/manual-pools"); pools = payload.pools;
  activePoolId = pools.some(pool => pool.id === selectId) ? selectId : (pools[0]?.id ?? null);
  memberOffset = 0;
  renderPools();
  if (activePoolId) await loadPool(); else { selectEmpty.hidden = false; poolContent.hidden = true; }
}

async function selectPool(id) { activePoolId = id; currentQuery = ""; memberOffset = 0; candidateSearch.value = ""; renderPools(); await loadPool(); }

async function loadPool() {
  const parameters = new URLSearchParams({ limit: String(MEMBER_PAGE_SIZE), offset: String(memberOffset) });
  if (currentQuery) parameters.set("q", currentQuery);
  const payload = await request(`/api/manual-pools/${activePoolId}/members?${parameters}`);
  selectEmpty.hidden = true; poolContent.hidden = false;
  activePoolName.textContent = payload.pool.name; activePoolDescription.textContent = payload.pool.description || "无说明";
  memberList.replaceChildren(); memberCount.textContent = `${payload.member_total.toLocaleString("zh-CN")} 只`; memberEmpty.hidden = payload.member_total > 0;
  payload.members.forEach(item => memberList.append(row(item, async () => { await request(`/api/manual-pools/${activePoolId}/members/${encodeURIComponent(item.symbol)}`, { method: "DELETE" }); status(`已移除 ${item.symbol}`); await loadPools(activePoolId); }, "移除")));
  const pageTotal = Math.max(1, Math.ceil(payload.member_total / MEMBER_PAGE_SIZE));
  const pageCurrent = Math.floor(payload.member_offset / MEMBER_PAGE_SIZE) + 1;
  memberPagination.hidden = payload.member_total <= MEMBER_PAGE_SIZE;
  memberPage.textContent = `第 ${pageCurrent} / ${pageTotal} 页`;
  memberPrevious.disabled = payload.member_offset === 0;
  memberNext.disabled = !payload.member_has_more;
  candidateList.replaceChildren(); candidateEmpty.hidden = payload.candidates.length > 0;
  if (!currentQuery) candidateEmpty.textContent = "输入代码或名称，从当前市场目录查找标的。";
  else if (!payload.candidates.length) candidateEmpty.textContent = "当前市场目录没有匹配标的。";
  payload.candidates.forEach(item => candidateList.append(row(item, async () => { await request(`/api/manual-pools/${activePoolId}/members`, { method: "POST", body: JSON.stringify({ symbol: item.symbol }) }); status(`已添加 ${item.symbol}`); await loadPools(activePoolId); }, item.in_pool ? "已在池中" : "添加", Boolean(item.in_pool))));
}

createForm.addEventListener("submit", async event => { event.preventDefault(); try { const pool = await request("/api/manual-pools", { method: "POST", body: JSON.stringify({ name: poolName.value, description: poolDescription.value || null }) }); createForm.reset(); status("股票池已创建"); await loadPools(pool.id); } catch (error) { status(error.message, true); } });
candidateForm.addEventListener("submit", async event => { event.preventDefault(); currentQuery = candidateSearch.value.trim(); try { await loadPool(); } catch (error) { status(error.message, true); } });
memberPrevious.addEventListener("click", async () => { memberOffset = Math.max(0, memberOffset - MEMBER_PAGE_SIZE); try { await loadPool(); memberList.scrollTop = 0; } catch (error) { status(error.message, true); } });
memberNext.addEventListener("click", async () => { memberOffset += MEMBER_PAGE_SIZE; try { await loadPool(); memberList.scrollTop = 0; } catch (error) { memberOffset -= MEMBER_PAGE_SIZE; status(error.message, true); } });
deletePoolButton.addEventListener("click", async () => { const pool = pools.find(item => item.id === activePoolId); if (!pool || !confirm(`删除“${pool.name}”及其成员关系？标的和行情不会删除。`)) return; try { await request(`/api/manual-pools/${activePoolId}`, { method: "DELETE" }); status("股票池已删除"); activePoolId = null; await loadPools(); } catch (error) { status(error.message, true); } });

loadPools().catch(error => status(error.message, true));
