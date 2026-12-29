(() => {
  const gallery = document.querySelector("#feature-gallery");
  const panel = document.querySelector("#feature-detail");
  const scrim = document.querySelector("#feature-scrim");
  const modal = document.querySelector("#feature-create-modal");
  const form = document.querySelector("#feature-create-form");
  const statusInputs = [...document.querySelectorAll(".feature-status-filters input[type=checkbox]")];
  const allStatusesButton = document.querySelector("#feature-status-all");
  const state = { features: [], selectedId: null, detailVersion: 0 };
  const labels = { planned: "Planned", active: "Active", paused: "Paused", completed: "Completed", cancelled: "Cancelled", backlog: "Backlog", ready: "Ready", in_progress: "In Progress", blocked: "Blocked", done: "Done" };
  const featureStatuses = ["planned", "active", "paused", "completed", "cancelled"];
  const order = ["done", "in_progress", "ready", "backlog", "blocked"];
  const escape = (value) => String(value ?? "").replace(/[&<>"']/g, (char) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[char]);

  async function request(path, options = {}) {
    const response = await fetch(path, { ...options, headers: { "Content-Type": "application/json" } });
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.error?.message || "Feature를 불러오지 못했습니다.");
    return payload;
  }

  function counts(feature) {
    const progress = feature.progress || {};
    const total = Number(progress.total_work_items || 0);
    const cancelled = Number(progress.cancelled_count || 0);
    return { progress, total, eligible: total - cancelled, done: Number(progress.done_count || 0), cancelled };
  }

  function bar(feature) {
    const { progress, eligible } = counts(feature);
    if (!eligible) return '<div class="feature-progress-bar is-empty" aria-label="진행률 계산 전"></div>';
    return `<div class="feature-progress-bar" role="img" aria-label="완료 ${Number(progress.done_count || 0)} / ${eligible}">` +
      order.map((key) => {
        const amount = Number(progress[`${key}_count`] || 0);
        return amount ? `<span class="feature-segment is-${key}" style="width:${amount / eligible * 100}%" title="${labels[key]} ${amount}개"></span>` : "";
      }).join("") + "</div>";
  }

  function render() {
    const query = document.querySelector("#feature-search").value.trim().toLowerCase();
    const selectedStatuses = new Set(statusInputs.filter((input) => input.checked).map((input) => input.value));
    allStatusesButton.setAttribute("aria-pressed", String(statusInputs.every((input) => input.checked)));
    const visible = state.features.filter((feature) =>
      selectedStatuses.has(feature.status) && (!query || `${feature.title} ${feature.id}`.toLowerCase().includes(query))
    );
    document.querySelector("#feature-visible-count").textContent = `${visible.length}개 표시`;
    document.querySelector("#visible-count").textContent = `${state.features.length} features`;
    document.querySelector("#dock-summary").textContent = `Feature ${state.features.length}개, 표시 ${visible.length}개`;
    gallery.innerHTML = visible.length ? visible.map((feature) => {
      const { done, eligible, total } = counts(feature);
      const percent = eligible ? `${Math.round(done / eligible * 100)}%` : "진행률 계산 전";
      return `<button class="feature-card" type="button" data-feature-id="${escape(feature.id)}" aria-label="${escape(feature.title)} 상세 보기">
        <span class="feature-card-top"><span><strong>${escape(feature.title)}</strong><small>${escape(feature.id)}</small></span></span>
        <span class="feature-card-summary"><span>${eligible ? `<b>${done} / ${eligible}</b> WI 완료` : total ? "진행 대상 WI 없음" : "WI 없음"}</span><span>${percent}</span></span>
        ${bar(feature)}
        <span class="feature-card-bottom"><span class="feature-state is-${escape(feature.status)}">${labels[feature.status] || escape(feature.status)}</span><span>${escape(feature.priority)} priority</span></span>
      </button>`;
    }).join("") : `<div class="feature-gallery-empty">${selectedStatuses.size ? "표시할 Feature가 없습니다." : "선택된 상태가 없습니다."}</div>`;
  }

  async function load() {
    gallery.innerHTML = '<div class="feature-gallery-empty">Feature를 불러오는 중입니다.</div>';
    try {
      const payload = await request("/api/features");
      state.features = payload.features;
      render();
    } catch (error) {
      gallery.innerHTML = `<div class="feature-gallery-empty" role="alert">${escape(error.message)}</div>`;
    }
  }

  function closeDetail() {
    state.detailVersion += 1;
    state.selectedId = null;
    panel.classList.remove("is-open");
    panel.setAttribute("aria-hidden", "true");
    panel.inert = true;
    scrim.classList.add("hidden");
  }

  async function openDetail(id, focusSelector = ".feature-detail-close") {
    const version = ++state.detailVersion;
    state.selectedId = id;
    scrim.classList.remove("hidden");
    panel.classList.add("is-open");
    panel.setAttribute("aria-hidden", "false");
    panel.inert = false;
    panel.innerHTML = '<div class="feature-detail-loading">상세 정보를 불러오는 중입니다.</div>';
    try {
      const { feature, work_items: items } = await request(`/api/features/${encodeURIComponent(id)}`);
      if (version !== state.detailVersion) return;
      const { progress, eligible, done, total, cancelled } = counts(feature);
      const metric = eligible ? `${Math.round(done / eligible * 100)}%` : "—";
      const breakdown = eligible ? `<div class="feature-breakdown">${order.filter((key) => Number(progress[`${key}_count`] || 0) > 0).map((key) => `<span><i class="is-${key}"></i>${labels[key]} <b>${Number(progress[`${key}_count`])}</b></span>`).join("")}${cancelled ? `<span>Cancelled <b>${cancelled}</b> (계산 제외)</span>` : ""}</div>` : `<p class="feature-progress-hint">${total ? "모든 WI가 취소되어 진행률 계산 대상이 없습니다." : "WI를 연결하면 진행률이 표시됩니다."} Feature 상태는 별도로 관리됩니다.</p>`;
      const addWorkItemButton = feature.status === "cancelled"
        ? `<button class="secondary-button feature-add-work-item" type="button" disabled title="취소된 Feature에는 새 Work Item을 연결할 수 없습니다.">Draft WI 추가 불가</button>`
        : `<button class="secondary-button feature-add-work-item" type="button" data-feature-add-work-item data-feature-id="${escape(feature.id)}" data-feature-title="${escape(feature.title)}" aria-label="${escape(feature.title)}에 Draft WI 추가">＋ Draft WI 추가</button>`;
      const visibleItems = items.filter((item) => item.status !== "cancelled");
      const cancelledItems = items.filter((item) => item.status === "cancelled");
      const workItems = visibleItems.map((item) => {
        const label = item.is_draft ? "Draft" : labels[item.status] || item.status;
        return `<button class="feature-wi-row" type="button" data-feature-work-item="${escape(item.id)}" aria-label="${escape(item.title)} WorkItem 상세 보기"><span><strong>${escape(item.title)}</strong><small>${escape(item.id)}</small></span><span class="feature-wi-status is-${escape(item.status)}">${escape(label)}</span></button>`;
      }).join("") + cancelledItems.map((item) => `<button class="feature-wi-row is-cancelled" type="button" data-cancelled-work-item data-feature-work-item="${escape(item.id)}" aria-label="${escape(item.title)} WorkItem 상세 보기" hidden><span><strong>${escape(item.title)}</strong><small>${escape(item.id)}</small></span><span class="feature-wi-status">${labels.cancelled}</span></button>`).join("");
      const emptyWorkItems = items.length
        ? '<div class="feature-no-wi"><strong>표시할 WI가 없습니다</strong><p>취소된 WI는 기본 목록에서 숨겨져 있습니다.</p></div>'
        : '<div class="feature-no-wi"><strong>아직 연결된 WI가 없습니다</strong><p>작업 항목을 연결하면 이곳에 목록과 진행 상황이 표시됩니다.</p></div>';
      const cancelledToggle = cancelledItems.length
        ? `<label class="feature-cancelled-toggle"><span>취소된 WI도 보기 <small>${cancelledItems.length}</small></span><input type="checkbox" data-show-cancelled-work-items aria-label="취소된 WI도 보기" /><span class="feature-cancelled-switch" aria-hidden="true"></span></label>`
        : "";
      panel.innerHTML = `<div class="feature-detail-head"><div class="feature-detail-top"><span>${escape(feature.id)}</span><button class="feature-detail-close" type="button" aria-label="Feature 상세 닫기">×</button></div><h2>${escape(feature.title)}</h2><p>${escape(feature.goal)}</p></div>
        <div class="feature-detail-body"><section class="feature-info-card"><h3>Feature 정보</h3><dl class="feature-properties"><dt>상태</dt><dd><select class="feature-status-select" aria-label="Feature 상태 변경" data-feature-id="${escape(feature.id)}" data-current-status="${escape(feature.status)}">${featureStatuses.map((status) => `<option value="${status}"${status === feature.status ? " selected" : ""}>${labels[status]}</option>`).join("")}</select></dd><dt>우선순위</dt><dd>${escape(feature.priority)}</dd></dl><p class="feature-status-error hidden" role="alert"></p></section>
        <section class="feature-work-items-section"><h3>Work Items <small>${visibleItems.length}</small></h3><div class="feature-metric"><strong>${metric}</strong><span>${eligible ? `${done} / ${eligible} WI 완료` : "진행률 계산 전"}</span></div>${bar(feature)}${breakdown}<div class="feature-list-header"><h4>연결된 목록</h4>${cancelledToggle}</div>${visibleItems.length ? workItems : emptyWorkItems}${addWorkItemButton}</section></div>`;
      const focusTarget = panel.querySelector(focusSelector);
      (focusTarget?.disabled ? panel.querySelector(".feature-detail-close") : focusTarget)?.focus();
    } catch (error) {
      if (version === state.detailVersion) panel.innerHTML = `<div class="feature-detail-loading" role="alert">${escape(error.message)}<button class="feature-detail-close" type="button" aria-label="닫기">×</button></div>`;
    }
  }

  /** Refresh a Feature card and its open detail panel after a linked Draft is created. */
  async function refreshDetail(id, focusSelector = ".feature-add-work-item") {
    await load();
    if (state.selectedId === id && panel.classList.contains("is-open")) {
      await openDetail(id, focusSelector);
    }
  }

  function closeCreate() {
    modal.classList.add("hidden");
    document.body.style.overflow = "";
    document.querySelector("#open-draft-modal").focus();
  }

  function openCreate() {
    form.reset();
    document.querySelector("#feature-create-error").classList.add("hidden");
    modal.classList.remove("hidden");
    document.body.style.overflow = "hidden";
    form.elements.namedItem("title").focus();
  }

  gallery.addEventListener("click", (event) => {
    const card = event.target.closest("[data-feature-id]");
    if (card) openDetail(card.dataset.featureId);
  });
  panel.addEventListener("click", (event) => {
    if (event.target.closest(".feature-detail-close")) return closeDetail();
    const addWorkItemButton = event.target.closest("[data-feature-add-work-item]");
    if (addWorkItemButton) {
      document.dispatchEvent(new CustomEvent("feature:create-draft", {
        detail: { featureId: addWorkItemButton.dataset.featureId, featureTitle: addWorkItemButton.dataset.featureTitle },
      }));
      return;
    }
    const row = event.target.closest("[data-feature-work-item]");
    if (!row) return;
    const workItemId = row.dataset.featureWorkItem;
    closeDetail();
    document.dispatchEvent(new CustomEvent("feature:open-work-item", { detail: { workItemId } }));
  });
  panel.addEventListener("change", async (event) => {
    const cancelledToggle = event.target.closest("[data-show-cancelled-work-items]");
    if (cancelledToggle) {
      panel.querySelectorAll("[data-cancelled-work-item]").forEach((row) => { row.hidden = !cancelledToggle.checked; });
      const empty = panel.querySelector(".feature-no-wi");
      if (empty) empty.hidden = cancelledToggle.checked;
      return;
    }
    const select = event.target.closest(".feature-status-select");
    if (!select) return;
    const previous = select.dataset.currentStatus;
    if (select.value === previous) return;
    const id = select.dataset.featureId;
    const version = state.detailVersion;
    const errorNode = panel.querySelector(".feature-status-error");
    errorNode.classList.add("hidden");
    select.disabled = true;
    try {
      const { feature } = await request(`/api/features/${encodeURIComponent(id)}/status`, {
        method: "PATCH", body: JSON.stringify({ status: select.value }),
      });
      state.features = state.features.map((item) => item.id === id ? feature : item);
      render();
      if (version === state.detailVersion) {
        select.value = feature.status;
        select.dataset.currentStatus = feature.status;
      }
    } catch (error) {
      if (version === state.detailVersion) {
        select.value = previous;
        errorNode.textContent = error.message;
        errorNode.classList.remove("hidden");
      }
    } finally {
      select.disabled = false;
    }
  });
  scrim.addEventListener("click", closeDetail);
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    if (!modal.classList.contains("hidden")) closeCreate();
    else if (panel.classList.contains("is-open")) closeDetail();
  });
  document.querySelector("#feature-search").addEventListener("input", render);
  document.querySelector(".feature-status-filters").addEventListener("change", render);
  allStatusesButton.addEventListener("click", () => {
    const selectAll = !statusInputs.every((input) => input.checked);
    statusInputs.forEach((input) => { input.checked = selectAll; });
    render();
  });
  document.querySelector("#refresh-features").addEventListener("click", load);
  document.querySelector("#close-feature-create").addEventListener("click", closeCreate);
  document.querySelector("#cancel-feature-create").addEventListener("click", closeCreate);
  modal.addEventListener("click", (event) => { if (event.target === modal) closeCreate(); });
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const errorNode = document.querySelector("#feature-create-error");
    const title = form.elements.namedItem("title").value.trim();
    const goal = form.elements.namedItem("goal").value.trim();
    if (!title || !goal) { errorNode.textContent = "Title과 Goal을 입력해 주세요."; errorNode.classList.remove("hidden"); return; }
    const submit = form.querySelector('button[type="submit"]');
    submit.disabled = true;
    try {
      const { feature } = await request("/api/features", { method: "POST", body: JSON.stringify({ title, goal, priority: form.elements.namedItem("priority").value }) });
      closeCreate();
      await load();
      await openDetail(feature.id);
    } catch (error) {
      errorNode.textContent = error.message;
      errorNode.classList.remove("hidden");
    } finally { submit.disabled = false; }
  });

  window.featuresPage = { load, closeDetail, openCreate, refreshDetail };
})();
