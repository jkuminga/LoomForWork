(() => {
  const form = document.querySelector("#auto-run-form");
  const sessionName = document.querySelector("#auto-run-name");
  const options = document.querySelector("#auto-run-options");
  const order = document.querySelector("#auto-run-order");
  const list = document.querySelector("#auto-run-sessions");
  const detail = document.querySelector("#auto-run-detail");
  const overviewPage = document.querySelector("#auto-run-overview");
  const createPage = document.querySelector("#auto-run-create");
  const detailPage = document.querySelector("#auto-run-session-page");
  const createLink = document.querySelector("#open-auto-run-create");
  const filters = [...document.querySelectorAll("[data-auto-run-filter]")];
  const overviewError = document.querySelector("#auto-run-overview-error");
  const detailError = document.querySelector("#auto-run-detail-error");
  const start = document.querySelector("#auto-run-start");
  const errorMessage = document.querySelector("#auto-run-error");
  const selected = [];
  let sessionId = null;
  let page = "overview";
  let sessionFilter = "all";
  let sessions = [];
  let renderedSessions = null;
  let renderedDetail = null;
  let inspectedWI = null;
  let inspectorTab = "정보";
  let latestDetail = null;
  const selectedTurns = new Map();
  let activityFetch = 0;
  const activityLoads = new WeakSet();
  const turnActivity = new Map();
  let poll = null;
  let active = false;
  let submitting = false;
  let refreshing = false;
  let controlling = false;
  let controlError = "";
  const labels = { queued: "시작 대기", pending: "대기", running: "실행 중", pause_requested: "중지 요청됨", cancelled: "종료", paused: "일시정지", completed: "완료", succeeded: "성공", interrupted: "중단", failed: "실패" };

  function node(tag, text, parent) {
    const element = document.createElement(tag);
    if (text) element.textContent = text;
    parent.append(element);
    return element;
  }

  const defaultModel = document.querySelector("#auto-run-default-model");
  const defaultEffort = document.querySelector("#auto-run-default-effort");
  const search = document.querySelector("#auto-run-search");
  const modelError = document.querySelector("#auto-run-model-error");
  const reloadModels = document.querySelector("#auto-run-reload-models");
  let models = [];
  let modelLoading = false;
  let selectionData = null;
  let selectionSnapshot = null;
  let draggedId = null;
  const collapsed = new Set();

  function available(item) {
    return !item.assigned_session_id && (item.status === "ready" || item.is_draft);
  }

  function modelPickerContent(parent, label, model) {
    const provider = model?.provider || (/^(?:gpt-|o[1-9](?:-|$)|codex(?:-|$))/i.test(model?.id || "") ? "openai" : "");
    if (provider === "openai") {
      const logo = node("img", "", parent);
      logo.className = "auto-run-provider-logo";
      logo.src = "/static/openai-blossom.svg";
      logo.alt = "OpenAI";
    }
    node("span", label, parent).className = "auto-run-model-caption";
  }

  function fillModelSelect(control, value, inherit = false) {
    control.replaceChildren();
    control.className = "auto-run-model-control";
    control.value = value || "";
    const selectedModel = modelInfo(control.value);
    const inheritedModel = inherit ? modelInfo(defaultModel.value) : null;
    const label = selectedModel?.display_name || (value ? `${value} (사용 불가)`
      : inheritedModel?.display_name || (modelLoading ? "모델 조회 중" : "모델 선택"));
    const trigger = node("button", "", control);
    trigger.type = "button";
    trigger.className = "auto-run-model-trigger";
    trigger.disabled = modelLoading || !models.length;
    trigger.setAttribute("aria-label", `${control.dataset.label || "기본 모델"}: ${label}`);
    trigger.setAttribute("aria-haspopup", "listbox");
    trigger.setAttribute("aria-expanded", "false");
    modelPickerContent(trigger, label, selectedModel || inheritedModel);

    const menu = node("div", "", control);
    menu.className = "auto-run-model-options";
    menu.setAttribute("popover", "auto");
    trigger.popoverTargetElement = menu;
    menu.setAttribute("role", "listbox");
    menu.setAttribute("aria-label", control.dataset.label || "기본 모델");
    const choices = inherit ? [{id: "", display_name: inheritedModel ? `${inheritedModel.display_name} (기본)` : "기본 모델"}, ...models] : models;
    const options = choices.map(model => {
      const option = node("button", "", menu);
      option.type = "button";
      option.tabIndex = -1;
      option.setAttribute("role", "option");
      option.setAttribute("aria-selected", String(model.id === control.value));
      modelPickerContent(option, model.display_name, model.id ? model : inheritedModel);
      option.addEventListener("click", () => {
        menu.hidePopover();
        fillModelSelect(control, model.id, inherit);
        control.dispatchEvent(new Event("change"));
        control.querySelector("button")?.focus();
      });
      return option;
    });
    function positionMenu() {
      const rect = trigger.getBoundingClientRect();
      const workspace = control.closest(".auto-run-create-body")?.getBoundingClientRect();
      const header = document.querySelector(".top-bar")?.getBoundingClientRect();
      const footer = document.querySelector(".auto-run-create-actions")?.getBoundingClientRect();
      const visibleTop = Math.max(0, workspace?.top ?? 0, header?.bottom ?? 0);
      const visibleBottom = Math.min(window.innerHeight, workspace?.bottom ?? window.innerHeight, footer?.top ?? window.innerHeight);
      if (rect.bottom <= visibleTop || rect.top >= visibleBottom) {
        menu.hidePopover();
        return false;
      }
      const below = window.innerHeight - rect.bottom - 8;
      const above = rect.top - 8;
      const openUp = below < 200 && above > below;
      menu.style.width = `${Math.min(Math.max(rect.width, 192), window.innerWidth - 16)}px`;
      menu.style.left = `${Math.max(8, Math.min(rect.left, window.innerWidth - parseFloat(menu.style.width) - 8))}px`;
      menu.style.maxHeight = `${Math.min(304, openUp ? above : below)}px`;
      menu.style.top = openUp ? "auto" : `${rect.bottom + 4}px`;
      menu.style.bottom = openUp ? `${window.innerHeight - rect.top + 4}px` : "auto";
      return true;
    }
    menu.addEventListener("model-picker-reposition", positionMenu);

    function openMenu(last = false) {
      if (!positionMenu()) return;
      menu.showPopover();
      (options.find(option => option.getAttribute("aria-selected") === "true") || options.at(last ? -1 : 0))?.focus();
    }
    menu.addEventListener("toggle", event => trigger.setAttribute("aria-expanded", String(event.newState === "open")));
    trigger.addEventListener("click", event => {
      event.preventDefault();
      if (menu.matches(":popover-open")) menu.hidePopover();
      else openMenu();
    });
    trigger.addEventListener("keydown", event => {
      if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
      event.preventDefault();
      openMenu(event.key === "ArrowUp");
    });
    menu.addEventListener("keydown", event => {
      const index = options.indexOf(document.activeElement);
      if (event.key === "Escape" || event.key === "Tab") {
        if (event.key === "Escape") event.preventDefault();
        menu.hidePopover();
        trigger.focus();
        return;
      }
      if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) return;
      event.preventDefault();
      const next = event.key === "Home" ? 0 : event.key === "End" ? options.length - 1
        : (index + (event.key === "ArrowDown" ? 1 : options.length - 1)) % options.length;
      options[next]?.focus();
    });
  }

  let modelPickerFrame = 0;
  function repositionOpenModelPicker(event) {
    if (event.target.closest?.(".auto-run-model-options") || modelPickerFrame) return;
    const menu = document.querySelector(".auto-run-model-options:popover-open");
    if (!menu) return;
    modelPickerFrame = requestAnimationFrame(() => {
      modelPickerFrame = 0;
      if (menu.matches(":popover-open")) menu.dispatchEvent(new Event("model-picker-reposition"));
    });
  }
  window.addEventListener("scroll", repositionOpenModelPicker, {capture: true, passive: true});
  window.addEventListener("resize", repositionOpenModelPicker);

  function modelInfo(id) {
    return models.find(model => model.id === id);
  }

  function effortLabel(value) {
    return value === "xhigh" ? "XHigh" : value.charAt(0).toUpperCase() + value.slice(1);
  }

  function fillEffortSelect(select, modelId, value, inherit = false) {
    const info = modelInfo(modelId);
    const choices = info?.reasoning_efforts || [];
    const inherited = choices.includes(defaultEffort.value) ? defaultEffort.value : info?.default_reasoning_effort;
    select.replaceChildren();
    select.add(new Option(inherit ? `기본${inherited ? ` (${effortLabel(inherited)})` : ""}` : "모델 기본값", ""));
    for (const effort of choices) select.add(new Option(effortLabel(effort), effort));
    select.value = choices.includes(value) ? value : "";
    select.disabled = modelLoading || !choices.length;
  }

  function resolvedEffort(entry) {
    const info = modelInfo(entry.model || defaultModel.value);
    const choices = info?.reasoning_efforts || [];
    return [entry.reasoning_effort, defaultEffort.value, info?.default_reasoning_effort].find(value => choices.includes(value)) || null;
  }

  function updateStart() {
    const ids = new Set(models.map(model => model.id));
    start.disabled = submitting || modelLoading || !selected.length || !ids.has(defaultModel.value)
      || selected.some(entry => entry.model && !ids.has(entry.model));
  }

  async function loadModels() {
    if (modelLoading) return;
    modelLoading = true;
    reloadModels.disabled = true;
    modelError.textContent = "";
    const previous = defaultModel.value;
    const previousEffort = defaultEffort.value;
    fillModelSelect(defaultModel, previous);
    renderOrder();
    try {
      const data = await api("/api/auto-run/models");
      models = data.models;
      fillModelSelect(defaultModel, previous && models.some(model => model.id === previous) ? previous : data.default_model || models[0]?.id);
      fillEffortSelect(defaultEffort, defaultModel.value, previousEffort || data.default_reasoning_effort || modelInfo(defaultModel.value)?.default_reasoning_effort);
      if (!models.length) modelError.textContent = "선택 가능한 Codex 모델이 없습니다.";
    } catch (error) {
      models = [];
      fillModelSelect(defaultModel, "");
      modelError.textContent = error.message;
    } finally {
      modelLoading = false;
      reloadModels.disabled = false;
      fillModelSelect(defaultModel, defaultModel.value);
      fillEffortSelect(defaultEffort, defaultModel.value, defaultEffort.value);
      renderOrder();
    }
  }

  function badgeFor(item, parent) {
    const badge = node("span", item.is_draft ? "Draft" : "Ready", parent);
    badge.className = `auto-run-picker-badge ${item.is_draft ? "is-draft" : "is-ready"}`;
  }

  function setSelected(items, checked) {
    for (const item of items) {
      const index = selected.findIndex(entry => entry.work_item_id === item.id);
      if (checked && index === -1 && available(item)) selected.push({work_item_id: item.id, title: item.title, goal: item.goal, is_draft: item.is_draft, model: "", reasoning_effort: ""});
      if (!checked && index !== -1) selected.splice(index, 1);
    }
    renderSelection(selectionData, true);
    renderOrder();
  }

  function moveItem(from, to) {
    if (from < 0 || to < 0 || from === to || to >= selected.length) return;
    selected.splice(to, 0, selected.splice(from, 1)[0]);
    renderOrder();
  }

  function renderOrder() {
    order.replaceChildren();
    if (!selected.length) node("li", "왼쪽에서 Feature 또는 WI를 선택해 작업 큐를 구성하세요.", order).className = "auto-run-queue-empty";
    selected.forEach((entry, index) => {
      const row = node("li", "", order);
      row.className = "auto-run-queue-row";
      row.dataset.wiId = entry.work_item_id;
      const handle = node("button", "⠿", row);
      handle.type = "button";
      handle.className = "auto-run-drag-handle";
      handle.draggable = true;
      handle.setAttribute("aria-label", `${entry.title} 순서 변경 (위/아래 방향키)`);
      handle.addEventListener("keydown", event => {
        if (!["ArrowUp", "ArrowDown"].includes(event.key)) return;
        event.preventDefault();
        const to = index + (event.key === "ArrowUp" ? -1 : 1);
        moveItem(index, to);
        order.querySelectorAll(".auto-run-drag-handle")[Math.max(0, Math.min(to, selected.length - 1))]?.focus();
      });
      handle.addEventListener("dragstart", event => {
        draggedId = entry.work_item_id;
        event.dataTransfer.effectAllowed = "move";
        event.dataTransfer.setData("text/plain", draggedId);
        row.classList.add("is-dragging");
      });
      handle.addEventListener("dragend", () => {
        draggedId = null;
        order.querySelectorAll(".is-dragging,.is-drop-target").forEach(element => element.classList.remove("is-dragging","is-drop-target"));
      });
      row.addEventListener("dragover", event => {
        if (!draggedId) return;
        event.preventDefault();
        event.dataTransfer.dropEffect = "move";
        row.classList.add("is-drop-target");
      });
      row.addEventListener("dragleave", event => { if (!row.contains(event.relatedTarget)) row.classList.remove("is-drop-target"); });
      row.addEventListener("drop", event => {
        event.preventDefault();
        if (draggedId) moveItem(selected.findIndex(item => item.work_item_id === draggedId), index);
        draggedId = null;
      });
      node("span", String(index + 1), row).className = "auto-run-queue-number";
      const content = node("div", "", row);
      content.className = "auto-run-queue-copy";
      const heading = node("div", "", content);
      node("strong", entry.title, heading).title = entry.title;
      badgeFor(entry, heading);
      node("p", entry.goal, content).title = entry.goal;
      const controls = node("div", "", row);
      controls.className = "auto-run-queue-model-settings";
      const model = node("div", "", controls);
      model.dataset.label = `${entry.title} 모델`;
      fillModelSelect(model, entry.model, true);
      const effort = node("select", "", controls);
      effort.className = "auto-run-effort-select";
      effort.setAttribute("aria-label", `${entry.title} 추론 수준`);
      fillEffortSelect(effort, entry.model || defaultModel.value, entry.reasoning_effort, true);
      entry.reasoning_effort = effort.value;
      model.addEventListener("change", () => {
        entry.model = model.value;
        fillEffortSelect(effort, entry.model || defaultModel.value, entry.reasoning_effort, true);
        entry.reasoning_effort = effort.value;
        updateStart();
      });
      effort.addEventListener("change", () => { entry.reasoning_effort = effort.value; });

      const remove = node("button", "×", row);
      remove.type = "button";
      remove.className = "auto-run-queue-remove";
      remove.setAttribute("aria-label", `${entry.title} 제거`);
      remove.addEventListener("click", () => setSelected([{id: entry.work_item_id}], false));
    });
    const draftCount = selected.filter(item => item.is_draft).length;
    document.querySelector("#auto-run-queue-count").textContent = selected.length;
    document.querySelector("#auto-run-queue-summary").textContent = `총 ${selected.length}개 WI · Ready ${selected.length - draftCount} · Draft ${draftCount}`;
    updateStart();
  }

  function renderSelection(data, force = false) {
    if (!data) return;
    selectionData = data;
    const snapshot = JSON.stringify([data.features, data.work_items]);
    if (!force && snapshot === selectionSnapshot) return;
    selectionSnapshot = snapshot;
    const allowed = new Map(data.work_items.filter(available).map(item => [item.id, item]));
    let changed = false;
    for (let i = selected.length - 1; i >= 0; i--) {
      if (!allowed.has(selected[i].work_item_id)) { selected.splice(i, 1); changed = true; }
      else {
        const item = allowed.get(selected[i].work_item_id);
        if (selected[i].title !== item.title || selected[i].goal !== item.goal || selected[i].is_draft !== item.is_draft) {
          Object.assign(selected[i], {title: item.title, goal: item.goal, is_draft: item.is_draft});
          changed = true;
        }
      }
    }
    options.replaceChildren();
    const query = search.value.trim().toLowerCase();
    const groups = new Map(data.features.map(feature => [feature.id, {title: feature.title, items: []}]));
    groups.set(null, {title: "미분류 WI", items: []});
    for (const item of data.work_items) (groups.get(item.feature_id) || groups.get(null)).items.push(item);
    const checkedIds = new Set(selected.map(entry => entry.work_item_id));
    for (const [id, group] of groups) {
      const matching = group.items.filter(item => !query || group.title.toLowerCase().includes(query) || `${item.title} ${item.id} ${item.goal}`.toLowerCase().includes(query));
      if (!matching.length) continue;
      const section = node("section", "", options);
      section.className = "auto-run-feature-group";
      const header = node("div", "", section);
      header.className = "auto-run-feature-choice";
      const toggle = node("button", "", header);
      toggle.type = "button";
      toggle.setAttribute("aria-label", `${group.title} 펼치기/접기`);
      toggle.setAttribute("aria-expanded", String(!collapsed.has(id) || Boolean(query)));
      toggle.addEventListener("click", () => { if (collapsed.has(id)) collapsed.delete(id); else collapsed.add(id); renderSelection(data, true); });
      const label = node("label", "", header);
      const checkbox = node("input", "", label);
      checkbox.type = "checkbox";
      const eligible = group.items.filter(available);
      const count = eligible.filter(item => checkedIds.has(item.id)).length;
      checkbox.checked = eligible.length > 0 && count === eligible.length;
      checkbox.indeterminate = count > 0 && count < eligible.length;
      checkbox.disabled = !eligible.length;
      checkbox.addEventListener("change", () => setSelected(eligible, checkbox.checked));
      node("strong", group.title, label);
      node("span", `${count}/${eligible.length}`, header).className = "auto-run-feature-count";
      if (collapsed.has(id) && !query) continue;
      for (const item of matching) {
        const choice = node("label", "", section);
        choice.className = "auto-run-wi-choice";
        const input = node("input", "", choice);
        input.type = "checkbox";
        input.checked = checkedIds.has(item.id);
        input.disabled = !available(item);
        node("span", item.title, choice).title = item.title;
        if (item.assigned_session_id) {
          choice.classList.add("is-disabled");
          node("small", "다른 세션에 배정됨", choice);
        } else badgeFor(item, choice);
        input.addEventListener("change", () => setSelected([item], input.checked));
      }
    }
    if (!options.children.length) node("p", "표시할 작업 항목이 없습니다.", options).className = "auto-run-queue-empty";
    if (changed) renderOrder();
  }

  defaultModel.addEventListener("change", () => {
    fillEffortSelect(defaultEffort, defaultModel.value, defaultEffort.value || modelInfo(defaultModel.value)?.default_reasoning_effort);
    renderOrder();
  });
  defaultEffort.addEventListener("change", renderOrder);
  reloadModels.addEventListener("click", loadModels);
  search.addEventListener("input", () => renderSelection(selectionData, true));
  document.querySelector("#auto-run-cancel").addEventListener("click", () => {
    selected.length = 0;
    sessionName.value = "";
    search.value = "";
    errorMessage.textContent = "";
    renderSelection(selectionData, true);
    renderOrder();
  });

  function formatCreated(value) {
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return "–";
    const pad = value => String(value).padStart(2, "0");
    return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
  }

  function formatElapsed(session) {
    const startTime = Date.parse(session.created_at);
    const endTime = session.elapsed_until ? Date.parse(session.elapsed_until) : Date.now();
    if (!Number.isFinite(startTime) || !Number.isFinite(endTime)) return "–";
    const minutes = Math.max(0, Math.floor((endTime - startTime) / 60000));
    return `${String(Math.floor(minutes / 60)).padStart(2, "0")}:${String(minutes % 60).padStart(2, "0")}`;
  }

  function footerIcon(parent, kind) {
    const ns = "http://www.w3.org/2000/svg";
    const icon = document.createElementNS(ns, "svg");
    icon.setAttribute("viewBox", "0 0 24 24");
    icon.setAttribute("aria-hidden", "true");
    icon.setAttribute("class", "auto-run-footer-icon");
    const path = document.createElementNS(ns, "path");
    path.setAttribute("d", kind === "calendar"
      ? "M5 5h14a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2ZM7 3v4M17 3v4M3 10h18"
      : "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18ZM12 7v5l3 2");
    icon.append(path);
    parent.append(icon);
  }

  function metadataChip(text, parent, isModel = false) {
    const chip = node("span", text, parent);
    chip.className = `auto-run-chip${isModel ? " is-model" : ""}`;
    chip.title = text;
  }

  function statusBlock(parent, text, reason, variant = "") {
    const block = node("div", "", parent);
    block.className = `auto-run-status-block${variant ? ` is-${variant}` : ""}`;
    const heading = node("strong", text, block);
    if (reason) {
      const info = node("p", reason, block);
      info.title = reason;
    }
    return heading;
  }

  function isPauseError(reason) {
    if (!reason || /^(Stopped after current Run|Draft refinement paused:|Pre-Run recovery paused:|No progress in two consecutive Runs)/i.test(reason)) return false;
    return /exit\s*=\s*-?\d+|\b(?:error|failed|failure|exception|traceback|cannot|did not|interrupted)\b|실패|오류|예외/i.test(reason);
  }

  function renderTimeline(session, center) {
    const current = session.timeline_items[0];
    if (!current) {
      statusBlock(center, session.status === "paused" ? "일시정지" : "다음 작업 실행 대기", session.pause_reason, isPauseError(session.pause_reason) ? "error" : "");
      return;
    }
    const timeline = node("ol", "", center);
    timeline.className = "auto-run-timeline";
    const row = node("li", "", timeline);
    row.className = "auto-run-timeline-entry is-current";
    const marker = node("span", "", row);
    marker.className = "auto-run-timeline-node";
    marker.setAttribute("aria-hidden", "true");
    if (current.status === "running" && ["running", "pause_requested"].includes(session.status)) marker.classList.add("is-active");

    const wiCard = node("div", "", row);
    wiCard.className = "auto-run-current-wi";
    const heading = node("div", "", wiCard);
    heading.className = "auto-run-wi-heading";
    const title = node("strong", current.title, heading);
    const badge = node("span", labels[session.status] || session.status, heading);
    badge.className = "auto-run-state-pill";
    title.title = current.title;
    const goal = node("p", current.goal, wiCard);
    goal.title = current.goal;
    const chips = node("div", "", wiCard);
    chips.className = "auto-run-chip-row";
    const phase = current.is_draft ? "Draft 구체화" : current.request_kind === "final_check" ? "최종 검토" : "일반 작업";
    metadataChip(phase, chips);
    metadataChip(current.model, chips, true);
    if (current.reasoning_effort) metadataChip(effortLabel(current.reasoning_effort), chips);
    const statusMessages = {
      running: ["◉", "오토런 세션 실행 중"],
      queued: ["⌛", "작업 실행 대기 중"],
      paused: ["Ⅱ", "작업이 일시정지되었습니다"],
      pause_requested: ["△", "현재 Run 종료 대기 중"],
      completed: ["✓", "정상 완료"],
      cancelled: ["⊘", "세션이 종료되었습니다"],
    };
    let [symbol, message] = statusMessages[session.status] || ["•", labels[session.status] || session.status];
    let issue = false;
    if (session.status === "paused" && session.pause_reason) {
      message = session.pause_reason;
      issue = isPauseError(message);
      if (issue) symbol = "⚠";
    }
    if (session.status === "completed") {
      const publicationLabels = {pending: "PR 게시 대기", publishing: "PR 게시 중", published: "PR 게시 완료", failed: "PR 게시 실패", skipped: "변경 없음 · PR 생략"};
      const number = session.pr_url?.match(/\/pull\/(\d+)\/?$/)?.[1];
      message += ` · ${publicationLabels[session.publish_status] || "PR 게시 대기"}${session.publish_status === "published" && number ? ` #${number}` : ""}`;
      if (session.publish_error) { message += ` · ${session.publish_error}`; issue = true; symbol = "⚠"; }
    }
    const status = node("div", "", wiCard);
    status.className = `auto-run-wi-status${issue ? " is-error" : ""}`;
    const icon = node("span", symbol, status);
    icon.className = "auto-run-warning-icon";
    icon.setAttribute("aria-hidden", "true");
    const info = node("p", message, status);
    info.title = message;
    for (const item of session.timeline_items.slice(1, 3)) {
      const future = node("li", "", timeline);
      future.className = "auto-run-timeline-entry is-upcoming";
      const futureMarker = node("span", "", future);
      futureMarker.className = "auto-run-timeline-node";
      futureMarker.setAttribute("aria-hidden", "true");
      const upcomingTitle = node("span", item.title, future);
      upcomingTitle.className = "auto-run-upcoming-title";
      upcomingTitle.title = item.title;
    }
  }

  function renderSessionCard(session) {
    const card = node("a", "", list);
    card.className = `auto-run-session-card is-${session.status}`;
    card.href = `#auto-run/${encodeURIComponent(session.id)}`;
    card.dataset.sessionId = session.id;
    const header = node("div", "", card);
    header.className = "auto-run-card-header";
    const title = node("h2", session.name || "세션 ", header);
    if (!session.name) node("span", session.id.slice(0, 8), title).className = "auto-run-session-hash";
    title.title = session.name || session.id;
    const badge = node("span", labels[session.status] || session.status, header);
    badge.className = "auto-run-state-pill";
    const chevron = node("span", "›", header);
    chevron.className = "auto-run-card-chevron";
    chevron.setAttribute("aria-hidden", "true");
    const progress = node("div", "", card);
    progress.className = "auto-run-progress";
    const progressText = node("div", "", progress);
    progressText.className = "auto-run-progress-label";
    node("span", "진행률", progressText);
    node("strong", `${session.completed_wi_count}/${session.total_wi_count} WI 완료`, progressText);
    const bar = node("progress", "", progress);
    bar.max = Math.max(1, session.total_wi_count);
    bar.value = session.completed_wi_count;
    bar.setAttribute("aria-label", "WI 완료 진행률");
    const center = node("div", "", card);
    center.className = "auto-run-card-center";
    renderTimeline(session, center);
    const footer = node("div", "", card);
    footer.className = "auto-run-card-footer";
    const createdGroup = node("span", "", footer);
    createdGroup.className = "auto-run-footer-field";
    footerIcon(createdGroup, "calendar");
    const created = node("time", formatCreated(session.created_at), createdGroup);
    created.dateTime = session.created_at;
    created.title = session.created_at;
    const elapsedGroup = node("span", "", footer);
    elapsedGroup.className = "auto-run-footer-field";
    elapsedGroup.title = "경과 시간 (시:분)";
    footerIcon(elapsedGroup, "clock");
    const elapsed = node("span", formatElapsed(session), elapsedGroup);
    elapsed.className = "auto-run-elapsed";
  }

  function renderCards() {
    const snapshot = JSON.stringify([sessionFilter, sessions]);
    if (snapshot !== renderedSessions) {
      const focusedId = list.contains(document.activeElement) ? document.activeElement.dataset.sessionId : null;
      list.replaceChildren();
      const visible = sessions.filter(session => sessionFilter === "all" || session.status === sessionFilter
        || (sessionFilter === "running" && session.status === "pause_requested"));
      const priority = {running: 0, pause_requested: 0, paused: 1, queued: 2, completed: 3, cancelled: 4};
      visible.sort((a, b) => (priority[a.status] ?? 5) - (priority[b.status] ?? 5));
      for (const session of visible) renderSessionCard(session);
      document.querySelector("#dock-summary").textContent = `오토런 세션 ${sessions.length}개 · 화면 ${visible.length}개`;
      if (!visible.length) node("p", sessions.length ? "해당 상태의 세션이 없습니다." : "저장된 세션이 없습니다.", list).className = "auto-run-empty";
      renderedSessions = snapshot;
      if (focusedId) [...list.querySelectorAll(".auto-run-session-card")].find(card => card.dataset.sessionId === focusedId)?.focus({preventScroll: true});
    }
    const byId = new Map(sessions.map(session => [session.id, session]));
    for (const card of list.querySelectorAll(".auto-run-session-card")) {
      card.querySelector(".auto-run-elapsed").textContent = formatElapsed(byId.get(card.dataset.sessionId));
    }
  }

  function renderDetail(session) {
    latestDetail = session;
    const {activity = [], ...sessionData} = session || {};
    const snapshot = JSON.stringify([sessionData, controlError, inspectedWI, inspectorTab]);
    if (snapshot === renderedDetail) {
      const events = detail.querySelector(".auto-run-live-events");
      if (events) loadSelectedActivity(session.id, events.dataset.wiId, events);
      const clock = detail.querySelector(".auto-run-detail-clock");
      if (clock) clock.textContent = detailElapsed(session);
      return;
    }
    renderedDetail = snapshot;
    const previousError = detail.querySelector(".auto-run-error-details");
    const errorWasOpen = previousError?.open && previousError.dataset.reason === session?.pause_reason;
    detail.replaceChildren();
    if (!session) return;
    document.querySelector("#dock-summary").textContent = `오토런 · ${labels[session.status] || session.status}`;
    const header = node("div", "", detail);
    header.className = "auto-run-detail-header";
    node("h2", session.name || `세션 ${session.id.slice(0, 8)}`, header);
    node("span", labels[session.status] || session.status, header).className = "auto-run-state-pill";
    const metrics = node("div", "", detail);
    metrics.className = "auto-run-detail-metrics";
    const completed = session.items.filter(item => item.status === "completed").length;
    for (const [name, value] of [["완료", `${completed} / ${session.items.length}`], ["소요 시간", detailElapsed(session)], ["에이전트", "Codex"]]) {
      const metric = node("div", "", metrics);
      node("small", name, metric);
      const output = node("strong", value, metric);
      if (name === "소요 시간") output.className = "auto-run-detail-clock";
    }
    const progress = node("progress", "", detail);
    progress.className = "auto-run-detail-progress";
    progress.max = Math.max(session.items.length, 1);
    progress.value = completed;
    progress.setAttribute("aria-label", "완료한 작업 항목");
    const controls = node("div", "", detail);
    controls.className = "auto-run-detail-actions";
    const action = (name, path, disabled = false) => {
      const button = node("button", name, controls);
      button.type = "button";
      button.className = "secondary-button";
      button.disabled = controlling || disabled;
      button.addEventListener("click", () => controlSession(session.id, path));
    };
    if (session.status === "running") action("중지", "stop");
    if (session.status === "pause_requested") node("p", "현재 Run이 끝나면 일시정지됩니다.", controls);
    if (session.status === "paused") {
      if (session.resume_kind === "final_check") action("최종 검토 재개", `resume-final-check/${encodeURIComponent(session.resume_final_run_id)}`, Boolean(session.process_problem));
      if (session.resume_kind === "work") action("재개", "resume", Boolean(session.process_problem));
      action("세션 종료", "end", Boolean(session.process_problem));
      if (session.process_problem) node("p", session.process_problem, controls);
    }
    if (session.status === "completed") {
      const publicationLabels = {pending: "게시 대기", publishing: "게시 중", published: "게시 완료", failed: "게시 실패", skipped: "변경 없음 · PR 생략"};
      node("p", publicationLabels[session.publish_status] || session.publish_status, controls);
      if (session.pr_url) {
        const link = node("a", "PR 열기", controls);
        link.href = session.pr_url;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
      }
      if (session.publish_error) node("p", session.publish_error, controls).setAttribute("role", "alert");
      if (["failed", "pending", "publishing"].includes(session.publish_status)) action("PR 게시 재시도", "publish");
    }
    if (controlError) node("p", controlError, controls).setAttribute("role", "alert");
    if (session.pause_reason) {
      node("p", session.pause_message || session.pause_reason, detail);
      if (session.pause_message && session.pause_message !== session.pause_reason) {
        const diagnostics = node("details", "", detail);
        diagnostics.className = "auto-run-error-details";
        diagnostics.dataset.reason = session.pause_reason;
        diagnostics.open = Boolean(errorWasOpen);
        node("summary", "상세 오류", diagnostics);
        node("p", session.pause_reason, diagnostics);
      }
    }
    const current = session.status === "cancelled" ? null : session.items.find(item => item.work_item_id === session.current_work_item_id);
    const selectedItem = session.items.find(item => item.work_item_id === inspectedWI) || current || session.items.at(-1);
    const timelineHeader = node("div", "", detail);
    timelineHeader.className = "auto-run-detail-heading";
    node("h3", "실행 타임라인", timelineHeader);
    if (current) {
      const jump = node("button", "현재 작업으로", timelineHeader);
      jump.type = "button";
      jump.className = "secondary-button";
      jump.addEventListener("click", () => choose(current.work_item_id));
    }

    function choose(id) {
      inspectedWI = id;
      inspectorTab = "정보";
      renderDetail(latestDetail);
      [...detail.querySelectorAll(".auto-run-timeline-card")].find(button => button.dataset.wiId === id)?.focus();
    }

    const rows = node("ol", "", detail);
    rows.className = "auto-run-detail-timeline";
    for (const item of session.items) {
      const isCurrent = item === current;
      const status = session.status === "cancelled" && item.status !== "completed" ? "cancelled"
        : isCurrent && session.status === "paused" ? "paused" : item.status;
      const row = node("li", "", rows);
      const button = node("button", "", row);
      button.type = "button";
      button.className = `auto-run-timeline-card is-${status}`;
      button.dataset.wiId = item.work_item_id;
      button.setAttribute("aria-pressed", String(item === selectedItem));
      if (isCurrent) button.setAttribute("aria-current", "step");
      node("small", String(item.sort_order).padStart(2, "0"), button);
      node("strong", item.title, button);
      node("span", labels[status] || status, button);
      button.addEventListener("click", () => choose(item.work_item_id));
    }

    const inspector = node("section", "", detail);
    inspector.className = "auto-run-inspector auto-run-unified";
    const heading = node("header", "", inspector);
    heading.className = "auto-run-inspector-header";
    node("h3", "작업 실행 기록", heading);
    if (!selectedItem) { node("p", "표시할 작업이 없습니다.", inspector); return; }
    const title = node("div", "", heading);
    title.className = "auto-run-inspector-title";
    node("strong", selectedItem.title, title);
    node("code", selectedItem.work_item_id, title).className = "auto-run-inspector-id";
    const overview = node("div", "", heading);
    overview.className = "auto-run-wi-overview";
    const stateLabel = selectedItem === current && session.status === "paused" ? "일시정지"
      : session.status === "cancelled" && selectedItem.status !== "completed" ? "종료"
        : labels[selectedItem.status] || selectedItem.status;
    node("span", stateLabel, overview).className = "auto-run-state-pill";
    node("span", selectedItem.model, overview).className = "auto-run-inspector-model";
    node("p", selectedItem.goal, heading).className = "auto-run-wi-goal";
    const tabs = node("div", "", inspector);
    tabs.className = "auto-run-inspector-tabs";
    for (const tab of ["실행 기록", "Run 이력", "완료 조건"]) {
      const button = node("button", tab, tabs);
      button.type = "button";
      button.setAttribute("aria-pressed", String(inspectorTab === tab || inspectorTab === "정보" && tab === "실행 기록"));
      button.addEventListener("click", () => {
        inspectorTab = tab;
        renderDetail(latestDetail);
        detail.querySelector('.auto-run-inspector-tabs [aria-pressed="true"]')?.focus();
      });
    }
    const content = node("div", "", inspector);
    content.className = "auto-run-inspector-content";
    if (inspectorTab === "정보" || inspectorTab === "실행 기록") {
      const workspace = node("div", "", content);
      workspace.className = "auto-run-turn-workspace";
      const navigation = node("nav", "", workspace);
      navigation.className = "auto-run-turn-list";
      navigation.setAttribute("aria-label", "턴 선택");
      const main = node("div", "", workspace);
      main.className = "auto-run-turn-main";
      node("div", "", main).className = "auto-run-turn-heading";
      const events = node("ol", "", main);
      events.className = "auto-run-live-events auto-run-messages";
      events.dataset.wiId = selectedItem.work_item_id;
      loadSelectedActivity(session.id, selectedItem.work_item_id, events);
    } else if (inspectorTab === "Run 이력") {
      const history = node("ol", "", content);
      history.className = "auto-run-history";
      const runLabels = {running: "실행 중", succeeded: "성공", failed: "실패", interrupted: "중단", cancelled: "취소"};
      const runs = [...(selectedItem.runs || [])].sort((a, b) => new Date(b.started_at) - new Date(a.started_at));
      for (const run of runs) {
        const entry = node("li", "", history);
        entry.className = "auto-run-history-entry";
        entry.dataset.status = run.status;
        const card = node("article", "", entry);
        card.className = "auto-run-history-card";
        const header = node("div", "", card);
        header.className = "auto-run-history-header";
        node("strong", run.id, header).className = "auto-run-history-id";
        const status = node("span", runLabels[run.status] || labels[run.status] || run.status, header);
        status.className = "auto-run-history-pill auto-run-history-status";
        node("span", run.kind === "final_check" ? "최종 검토" : "일반 작업", header).className = "auto-run-history-pill";
        const open = node("button", "", header);
        open.type = "button";
        open.className = "auto-run-history-open";
        const icon = document.createElementNS("http://www.w3.org/2000/svg", "svg");
        icon.setAttribute("viewBox", "0 0 24 24");
        icon.setAttribute("fill", "none");
        icon.setAttribute("stroke", "currentColor");
        icon.setAttribute("stroke-width", "2");
        icon.setAttribute("stroke-linecap", "round");
        icon.setAttribute("stroke-linejoin", "round");
        icon.setAttribute("aria-hidden", "true");
        icon.setAttribute("focusable", "false");
        const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
        path.setAttribute("d", "M14 3h7v7 M21 3 10 14 M10 3H6a3 3 0 0 0-3 3v12a3 3 0 0 0 3 3h12a3 3 0 0 0 3-3v-4");
        icon.append(path);
        open.append(icon);
        open.setAttribute("aria-label", `${run.id} 상세 보기`);
        open.title = "Run 상세 보기";
        open.addEventListener("click", () => switchView("runs", selectedItem.work_item_id, run.id));
        const time = node("time", formatCreated(run.started_at), header);
        if (run.started_at) time.dateTime = run.started_at;
        if (run.summary) node("p", run.summary, card).className = "auto-run-history-summary";
      }
      if (!history.children.length) node("p", "기록된 Run이 없습니다.", content);
    } else {
      const criteria = node("ul", "", content);
      criteria.className = "auto-run-criteria";
      const criterionLabels = {pending: "대기", passed: "충족", failed: "미충족", waived: "면제"};
      for (const [index, criterion] of (selectedItem.criteria || []).entries()) {
        const card = node("li", "", criteria);
        card.className = "auto-run-criterion-card";
        const header = node("div", "", card);
        header.className = "auto-run-criterion-header";
        node("strong", `AC #${index + 1}`, header);
        const status = node("span", criterionLabels[criterion.status] || criterion.status, header);
        status.className = "auto-run-criterion-status";
        status.dataset.status = criterion.status;
        node("p", criterion.description, card).className = "auto-run-criterion-description";
      }
      if (!criteria.children.length) node("p", "등록된 완료 조건이 없습니다.", content);
    }
  }

  function detailElapsed(session) {
    return formatElapsed({...session, elapsed_until: ["queued", "running", "pause_requested"].includes(session.status) ? null : session.updated_at});
  }

  async function loadSelectedActivity(id, wi, list) {
    if (activityLoads.has(list)) return;
    activityLoads.add(list);
    const version = ++activityFetch;
    const key = `${id}/${wi}`;
    const requested = selectedTurns.get(key);
    const cacheKey = `${key}/${requested || "latest"}`;
    const cached = turnActivity.get(cacheKey);
    const params = new URLSearchParams();
    if (requested) params.set("request_id", requested);
    params.set("cursor", String(cached?.cursor || 0));
    if (cached?.requestId) params.set("cursor_request_id", cached.requestId);
    try {
      const result = await api(`/api/auto-run/sessions/${encodeURIComponent(id)}/activity/${encodeURIComponent(wi)}?${params}`);
      if (!list.isConnected || version !== activityFetch || requested !== selectedTurns.get(key)) return;
      if (cached && cached.requestId !== result.selected_request_id && !result.reset) {
        turnActivity.delete(cacheKey);
        return;
      }
      const merged = result.reset || !cached ? new Map() : cached.items;
      for (const event of result.activity) merged.set(event.raw?.id || JSON.stringify(event), event);
      const usage = result.usage || (result.reset ? null : cached?.usage);
      turnActivity.set(cacheKey, {requestId: result.selected_request_id, cursor: result.cursor, items: merged, usage});
      result.activity = [...merged.values()];
      result.usage = usage;
      const selectedTurn = result.turns.find(turn => turn.id === result.selected_request_id);
      if (selectedTurn && ["closed", "cancelled"].includes(selectedTurn.request_status)) {
        for (const event of result.activity) if (event.status === "running") event.status = "interrupted";
      }
      const workspace = list.closest(".auto-run-turn-workspace");
      const navigation = workspace.querySelector(".auto-run-turn-list");
      const heading = workspace.querySelector(".auto-run-turn-heading");
      const signature = JSON.stringify([result.turns, result.selected_request_id, requested]);
      if (navigation.dataset.snapshot !== signature) {
        navigation.dataset.snapshot = signature;
        navigation.replaceChildren();
        heading.replaceChildren();
        const statusNames = {pending: "대기", claimed: "진행 중", closed: "완료", cancelled: "중단", running: "진행 중", succeeded: "성공", failed: "실패", interrupted: "중단"};
        const selectTurn = value => {
          if (value) selectedTurns.set(key, value);
          else selectedTurns.delete(key);
          list.replaceChildren();
          list.dataset.snapshot = "";
          loadSelectedActivity(id, wi, list);
        };
        node("strong", "턴 목록", navigation);
        const dropdown = node("select", "", navigation);
        dropdown.className = "auto-run-turn-dropdown";
        dropdown.setAttribute("aria-label", "턴 선택");
        result.turns.forEach((turn, index) => {
          const phase = turn.kind === "final_check" ? "최종 검토" : "일반 작업";
          const state = statusNames[turn.run_status || turn.request_status] || turn.request_status;
          const label = `턴 ${index + 1} · ${phase} · ${state}`;
          dropdown.add(new Option(label, turn.id, false, turn.id === result.selected_request_id));
          const button = node("button", "", navigation);
          button.type = "button";
          button.className = "auto-run-turn-choice";
          button.setAttribute("aria-pressed", String(turn.id === result.selected_request_id));
          node("strong", `턴 ${index + 1} · ${phase}`, button);
          node("span", state, button);
          node("time", formatCreated(turn.created_at), button);
          button.addEventListener("click", () => selectTurn(turn.id));
          if (turn.id === result.selected_request_id) {
            node("strong", label, heading);
            if (turn.run_id) node("code", turn.run_id, heading);
          }
        });
        dropdown.addEventListener("change", () => selectTurn(dropdown.value));
        if (requested) {
          const live = node("button", "현재 실행으로", heading);
          live.type = "button";
          live.className = "secondary-button";
          live.addEventListener("click", () => selectTurn(null));
        }
      }
      renderActivity(list, result.activity);
      const main = list.parentElement;
      main.querySelector(".auto-run-turn-notice")?.remove();
      const turn = result.turns.find(turn => turn.id === result.selected_request_id);
      if (turn && ["closed", "cancelled"].includes(turn.request_status)) {
        const notice = node("div", "", main);
        notice.className = "auto-run-turn-notice";
        notice.setAttribute("role", "status");
        const state = {succeeded: "성공", failed: "실패", interrupted: "중단", cancelled: "취소"};
        node("strong", `턴 종료 · ${state[turn.run_status] || (turn.request_status === "cancelled" ? "중단" : "완료")}`, notice);
        if (result.usage) {
          const format = value => Number.isInteger(value) ? value.toLocaleString("ko-KR") : "미제공";
          node("p", `대화 누적 사용량 · 입력 ${format(result.usage.input_tokens)} · 캐시 입력 ${format(result.usage.cached_input_tokens)} · 출력 ${format(result.usage.output_tokens)} 토큰`, notice);
          notice.title = "현재 턴 종료 시점의 Codex 대화 누적 사용량이며, 이전 턴 사용량을 포함합니다. 캐시 입력은 입력 토큰에 포함됩니다.";
        } else node("p", "토큰 사용량이 제공되지 않았습니다.", notice);
      }
    } catch (error) {
      if (list.isConnected && version === activityFetch) {
        list.replaceChildren();
        node("li", error.message, list);
        list.dataset.snapshot = "";
      }
    } finally {
      activityLoads.delete(list);
      if (list.isConnected && requested !== selectedTurns.get(key)) loadSelectedActivity(id, wi, list);
    }
  }

  const harnessToolMessages = {
    "get_project_status": "프로젝트 작업 현황 조회",
    "list_features": "Feature 목록 조회",
    "search_work_items": "작업 항목 검색",
    "get_work_context": "WI의 목표와 작업 맥락 확인",
    "start_work": "Run 시작",
    "get_postflight_status": "WI의 완료 조건과 마감 상태 확인",
    "finish_work": "Run 결과 기록 및 실행 마감",
    "create_feature": "Feature 등록",
    "update_feature": "Feature 수정",
    "create_work_item": "작업 항목 등록",
    "create_ready_work_item": "실행 준비된 작업 항목 등록",
    "create_draft_work_item": "Draft 작업 항목 등록",
    "refine_draft_work_item": "Draft의 완료 조건과 다음 작업 구체화",
    "revise_work_item": "WI 작업 내용 수정",
    "manage_criterion": "완료 조건 관리",
    "change_work_item_state": "WI 상태 변경",
    "create_work_item_memo": "WI 메모 기록",
    "pause_auto_run_before_work": "작업 시작 전 확인이 필요한 사유 기록",
    "close_work_item": "WI 완료 가능 여부 확인 및 종료",
    "list_run_tool_events": "이번 Run의 도구 사용 기록 조회",
    "save_review_plan": "작업 결과와 검증 근거의 등록 계획 저장",
    "get_review_plan": "저장된 결과 등록 계획 확인",
    "apply_review_plan_event": "계획에 따른 작업 결과와 검증 근거 반영",
    "finalize_review_plan": "결과 등록 계획의 반영 완료 여부 확인",
    "get_run_review_status": "도구 사용 기록의 검토 상태 확인",
    "delete_review_plan": "검토가 끝난 결과 등록 계획 파일 정리",
    "resolve_artifact": "작업 결과 기록 등록·갱신",
    "verify_criterion": "완료 조건의 검증 결과 기록",
    "list_runs_with_unreviewed_tool_events": "과거 Run의 미검토 도구 기록 확인",
    "get_run_review_context": "과거 Run의 작업 결과와 검증 근거 조회",
    "recover_review_plan": "과거 Run의 결과 등록 계획 복구",
    "apply_unplanned_review_recovery": "과거 Run의 미검토 기록에 복구 결정 반영",
    "recover_abandoned_work": "중단된 Run 정리 및 WI 복구",
    "create_memory_candidate": "재사용할 정보의 장기 기억 후보 기록",
    "list_memory_candidates": "장기 기억 후보 조회",
    "inspect_memory_candidate": "장기 기억 후보 내용 검토",
    "finalize_memory_candidate": "장기 기억 후보의 처리 결과 반영"
};

  function mcpActivityMessage(event) {
    const server = event.raw?.server;
    const description = ["harness-state", "harness-memory"].includes(server) ? harnessToolMessages[event.tool] : null;
    if (!description) return null;
    const suffix = {running: "중입니다", completed: "호출을 완료했습니다", succeeded: "호출을 완료했습니다", failed: "에 실패했습니다", interrupted: "중 중단됐습니다", unknown: "결과를 확인하지 못했습니다"};
    return `${description} ${suffix[event.status] || "결과를 확인하고 있습니다"}`;
  }

  function renderActivity(list, activity) {
    if (!list) return;
    const snapshot = JSON.stringify(activity);
    if (list.dataset.snapshot === snapshot) return;
    list.dataset.snapshot = snapshot;
    list.replaceChildren();
    const activityLabels = {bash: "명령 실행", file_edit: "파일 변경", mcp: "MCP 도구 호출", lifecycle: "실행 상태 갱신", other: "도구 실행"};
    const statusLabels = {running: "진행 중", completed: "완료", succeeded: "성공", failed: "실패", warning: "경고", interrupted: "중단", unknown: "결과 미확인"};
    for (const event of activity) {
      const row = node("li", "", list);
      row.className = `is-${event.status} type-${event.type || "tool"}`;
      const card = node("article", "", row);
      card.className = "auto-run-message-card";
      const header = node("div", "", card);
      header.className = "auto-run-message-header";
      node("strong", event.type === "agent_message" ? "에이전트" : event.type === "error" ? (event.status === "warning" ? "경고" : "오류") : mcpActivityMessage(event) || event.tool || activityLabels[event.label] || event.label, header);
      node("small", event.type === "error" && event.status === "failed" ? "오류" : statusLabels[event.status] || event.status, header);
      if (event.text || event.command) node("p", event.text || event.command, card).className = "auto-run-message-text";
      if (event.raw && event.status !== "running") {
        const logs = node("details", "", card);
        node("summary", "원본 로그", logs);
        node("pre", JSON.stringify(event.raw, null, 2), logs);
      }
    }
    if (!activity.length) node("li", "아직 표시할 실행 활동이 없습니다.", list);
  }

  async function controlSession(id, path) {
    if (controlling) return;
    controlling = true;
    controlError = "";
    renderedDetail = null;
    detail.querySelectorAll("button").forEach(button => { button.disabled = true; });
    try {
      const session = await api(`/api/auto-run/sessions/${encodeURIComponent(id)}/${path}`, {method: "POST"});
      if (sessionId === id) renderDetail(session);
    } catch (error) {
      if (sessionId === id) controlError = error.message;
    } finally {
      controlling = false;
      renderedDetail = null;
      refresh();
    }
  }

  async function refresh() {
    if (!active || refreshing || submitting || controlling) return;
    refreshing = true;
    const requestedPage = page;
    const requestedId = sessionId;
    try {
      const data = await api(requestedPage === "detail" ? `/api/auto-run/sessions/${encodeURIComponent(requestedId)}` : "/api/auto-run");
      if (active && !controlling && requestedPage === page && requestedId === sessionId) {
        if (page === "overview") {
          overviewError.textContent = "";
          sessions = data.sessions;
          renderCards();
        } else if (page === "create") {
          renderSelection(data);
        } else {
          detailError.textContent = "";
          renderDetail(data);
        }
      }
    } catch (error) {
      if (active && requestedPage === page && requestedId === sessionId) {
        const target = page === "overview" ? overviewError : page === "create" ? errorMessage : detailError;
        target.textContent = error.message;
      }
    } finally {
      refreshing = false;
      if (active && (requestedPage !== page || requestedId !== sessionId)) refresh();
    }
  }

  for (const filter of filters) {
    filter.addEventListener("click", () => {
      sessionFilter = filter.dataset.autoRunFilter;
      for (const button of filters) button.setAttribute("aria-pressed", String(button === filter));
      renderCards();
    });
  }

  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (start.disabled) return;
    submitting = true;
    start.disabled = true;
    errorMessage.textContent = "";
    try {
      const items = selected.map(entry => ({work_item_id: entry.work_item_id, model: entry.model || defaultModel.value, reasoning_effort: resolvedEffort(entry)}));
      const session = await api("/api/auto-run/sessions", {method: "POST", body: JSON.stringify({items, name: sessionName.value.trim() || null})});
      selected.length = 0;
      sessionName.value = "";
      renderDetail(session);
      location.hash = `auto-run/${session.id}`;
    } catch (error) {
      errorMessage.textContent = error.message;
    } finally {
      submitting = false;
      renderOrder();
      refresh();
    }
  });

  window.autoRunPage = {
    load() {
      const segment = location.hash.split("/")[1] || null;
      const nextPage = segment === "new" ? "create" : segment ? "detail" : "overview";
      const nextId = nextPage === "detail" ? segment : null;
      const enteringCreate = nextPage === "create" && (!active || page !== "create");
      if (sessionId !== nextId) { detail.replaceChildren(); controlError = ""; renderedDetail = null; inspectedWI = null; inspectorTab = "정보"; }
      sessionId = nextId;
      page = nextPage;
      overviewPage.classList.toggle("hidden", page !== "overview");
      createPage.classList.toggle("hidden", page !== "create");
      detailPage.classList.toggle("hidden", page !== "detail");
      createLink.classList.toggle("hidden", page !== "overview");
      document.querySelector("#page-title").textContent = page === "create" ? "오토런 세션 생성" : page === "detail" ? "오토런 세션 상세" : "오토런";
      active = true;
      if (enteringCreate) { selectionSnapshot = null; loadModels(); renderOrder(); }
      if (page === "create") document.querySelector("#dock-summary").textContent = "오토런 세션 생성";
      if (page === "overview") renderedSessions = null;
      clearInterval(poll);
      poll = setInterval(refresh, 1500);
      refresh();
    },
    leave() {
      active = false;
      createLink.classList.add("hidden");
      clearInterval(poll);
    },
  };
})();
