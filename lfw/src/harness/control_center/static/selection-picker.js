// The UPS selection modal is independent of the current Control Center view.
(() => {
  const root = document.createElement("div");
  root.className = "modal-backdrop hidden wi-selection-backdrop";
  root.innerHTML = `<section class="modal wi-selection-modal" role="dialog" aria-modal="true" aria-labelledby="wi-selection-title">
    <header class="modal-header"><div><p class="eyebrow">WORK ITEM SELECTION</p><h2 id="wi-selection-title">작업할 WI 선택</h2><p class="wi-selection-session hidden"></p></div><button class="icon-button" id="wi-selection-close" aria-label="선택 취소" type="button">×</button></header>
    <div class="wi-selection-controls"><div class="wi-selection-filters" role="group" aria-label="WI 상태 필터"></div><input class="wi-selection-search" type="search" placeholder="제목, 목표, ID 검색" aria-label="WI 검색" /></div>
    <div class="wi-selection-body"><div class="wi-selection-list" role="listbox" aria-label="선택 가능한 WI"></div><aside class="wi-selection-detail" aria-live="polite"></aside></div>
    <div class="wi-selection-error hidden" role="alert"></div>
    <footer class="wi-selection-footer"><span>↑↓ 이동 · Enter 선택 · Esc 취소</span><button class="secondary-button wi-selection-cancel" type="button">취소</button><button class="primary-button wi-selection-confirm" type="button">선택</button></footer>
  </section>`;
  document.body.append(root);
  const sessionLabel = root.querySelector(".wi-selection-session");
  const list = root.querySelector(".wi-selection-list");
  const detail = root.querySelector(".wi-selection-detail");
  const search = root.querySelector(".wi-selection-search");
  const filters = root.querySelector(".wi-selection-filters");
  const error = root.querySelector(".wi-selection-error");
  let active = null;
  let selectedId = null;
  let visible = [];
  const enabled = new Set(["ready"]);
  let sending = false;

  const statusOf = item => item.is_draft ? "draft" : item.status;
  function render() {
    if (!active) return;
    filters.replaceChildren();
    for (const [status, label] of [["ready", "Ready"], ["backlog", "Backlog"], ["draft", "Draft"]]) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = `wi-selection-filter wi-selection-${status}${enabled.has(status) ? " active" : ""}`;
      button.textContent = `${label} · ${active.work_items.filter(item => statusOf(item) === status).length}`;
      button.setAttribute("aria-pressed", String(enabled.has(status)));
      button.addEventListener("click", () => { enabled.has(status) ? enabled.delete(status) : enabled.add(status); render(); });
      filters.append(button);
    }
    const query = search.value.trim().toLocaleLowerCase();
    visible = active.work_items.filter(item => enabled.has(statusOf(item)) &&
      [item.id, item.title, item.goal, item.next_action].some(value => String(value || "").toLocaleLowerCase().includes(query)));
    if (!visible.some(item => item.id === selectedId)) selectedId = visible[0]?.id || null;
    list.replaceChildren();
    if (!visible.length) {
      const empty = document.createElement("p"); empty.className = "wi-selection-empty"; empty.textContent = "표시할 WI가 없습니다."; list.append(empty);
    }
    for (const item of visible) {
      const button = document.createElement("button");
      button.type = "button"; button.className = `wi-selection-row${item.id === selectedId ? " selected" : ""}`;
      button.setAttribute("role", "option"); button.setAttribute("aria-selected", String(item.id === selectedId));
      const status = document.createElement("span"); status.className = `wi-selection-status wi-selection-${statusOf(item)}`; status.textContent = statusOf(item).toUpperCase();
      const priority = document.createElement("span"); priority.className = "wi-selection-priority"; priority.textContent = item.priority.toUpperCase();
      const title = document.createElement("strong"); title.textContent = item.title;
      button.title = item.title;
      button.append(status, priority, title);
      button.addEventListener("click", () => { selectedId = item.id; render(); });
      button.addEventListener("dblclick", () => submit("selected"));
      list.append(button);
    }
    const item = visible.find(row => row.id === selectedId);
    detail.replaceChildren();
    if (item) {
      const make = (tag, className, value) => { const node = document.createElement(tag); node.className = className; node.textContent = value; return node; };
      const heading = make("div", "wi-selection-detail-heading", "");
      const identity = make("div", "wi-selection-identity", "");
      identity.append(make("span", `wi-selection-status wi-selection-${statusOf(item)}`, statusOf(item).toUpperCase()), make("span", "wi-selection-id", item.id));
      heading.append(make("span", "wi-selection-kicker", "선택한 작업"), make("h3", "", "상세 정보"), identity);
      const meta = make("div", "wi-selection-meta", "");
      for (const [label, value] of [["우선순위", item.priority], ["종류", item.kind]]) {
        const pair = make("span", "wi-selection-meta-pair", "");
        pair.append(make("small", "", label), make("b", "", value.toUpperCase()));
        meta.append(pair);
      }
      detail.append(heading, meta);
      for (const [label, value] of [["목표", item.goal], ["다음 행동", item.next_action || "없음"]]) {
        const section = make("section", "wi-selection-detail-section", "");
        section.append(make("span", "wi-selection-detail-label", label), make("p", "", value));
        detail.append(section);
      }
    }
    root.querySelector(".wi-selection-confirm").disabled = !selectedId || sending;
  }
  async function submit(status) {
    if (!active || sending || (status === "selected" && !selectedId)) return;
    const request = active;
    sending = true; error.classList.add("hidden");
    try {
      const response = await fetch("/api/selections/choice", {
        method: "POST", headers: {"Content-Type": "application/json"},
        body: JSON.stringify({request_id: request.request_id, status, work_item_id: status === "selected" ? selectedId : null}),
      });
      if (!response.ok) throw new Error(`선택 처리에 실패했습니다 (${response.status}). 다시 시도하세요.`);
      if (active === request) close();
    } catch (failure) { if (active === request) { error.textContent = failure.message; error.classList.remove("hidden"); } }
    finally { sending = false; render(); }
  }
  function close() { active = null; selectedId = null; root.classList.add("hidden"); }
  async function poll() {
    try {
      const response = await fetch("/api/selections", {cache: "no-store"});
      if (!response.ok) return;
      const {requests} = await response.json();
      if (active && !requests.some(request => request.request_id === active.request_id)) close();
      if (!active && requests.length) {
        active = requests[0]; enabled.clear(); enabled.add("ready"); search.value = "";
        sessionLabel.textContent = active.session_label ? `요청 세션 · ${active.session_label}` : "";
        sessionLabel.classList.toggle("hidden", !active.session_label);
        root.classList.remove("hidden"); render(); search.focus();
      }
    } catch (_) { /* The server may be restarting. */ }
  }
  search.addEventListener("input", render);
  root.querySelector("#wi-selection-close").addEventListener("click", () => submit("cancelled"));
  root.querySelector(".wi-selection-cancel").addEventListener("click", () => submit("cancelled"));
  root.querySelector(".wi-selection-confirm").addEventListener("click", () => submit("selected"));
  root.addEventListener("click", event => { if (event.target === root) submit("cancelled"); });
  document.addEventListener("keydown", event => {
    if (!active) return;
    if (event.key === "Escape") { event.preventDefault(); event.stopImmediatePropagation(); submit("cancelled"); }
    else if (event.key === "Enter") { event.preventDefault(); submit("selected"); }
    else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault(); const index = visible.findIndex(item => item.id === selectedId);
      selectedId = visible[Math.max(0, Math.min(visible.length - 1, index + (event.key === "ArrowDown" ? 1 : -1)))]?.id || null;
      render(); list.querySelector(".selected")?.scrollIntoView({block: "nearest"});
    }
  }, true);
  poll(); window.setInterval(poll, 500);
})();
