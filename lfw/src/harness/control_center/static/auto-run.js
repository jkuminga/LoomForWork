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
  const activityViewStates = new Map();
  let poll = null;
  let active = false;
  let submitting = false;
  let refreshing = false;
  let controlling = false;
  let controlError = "";
  const labels = { queued: "시작 대기", pending: "대기", running: "실행 중", pause_requested: "중지 요청됨", cancelled: "종료", paused: "일시정지", completed: "완료", succeeded: "성공", interrupted: "중단", failed: "실패" };

  // Only an observed transition opens a popup; historical completions stay quiet.
  const completionStatuses = new Map();
  const completionQueue = [];
  const completionNotified = new Set();
  let completionSession = null;
  let completionSnapshot = null;
  let completionBusy = false;
  let completionError = "";
  let completionFocus = null;
  const completionDialog = document.createElement("dialog");
  completionDialog.className = "auto-run-completion";
  completionDialog.id = "auto-run-completion-dialog";
  completionDialog.setAttribute("aria-labelledby", "auto-run-completion-title");
  document.body.append(completionDialog);
  completionDialog.addEventListener("close", () => {
    completionSession = null;
    completionSnapshot = null;
    completionError = "";
    if (completionFocus?.isConnected) completionFocus.focus({preventScroll: true});
    showNextCompletion();
    showNextInterruption();
  });

  const interruptionQueue = [];
  let interruptionSessionId = null;
  let interruptionOpening = false;
  let interruptionGeneration = 0;
  let interruptionFocus = null;
  const interruptionDialog = document.createElement("dialog");
  interruptionDialog.id = "auto-run-interruption-dialog";
  interruptionDialog.className = "auto-run-completion auto-run-interruption";
  interruptionDialog.setAttribute("aria-labelledby", "auto-run-interruption-title");
  document.body.append(interruptionDialog);
  interruptionDialog.addEventListener("close", () => {
    interruptionSessionId = null;
    if (interruptionFocus?.isConnected) interruptionFocus.focus({preventScroll: true});
    showNextCompletion();
    showNextInterruption();
  });

  async function showInterruption(id) {
    if (interruptionOpening || interruptionDialog.open || completionDialog.open) return;
    interruptionOpening = true;
    const generation = ++interruptionGeneration;
    try {
      const session = await api(`/api/auto-run/sessions/${encodeURIComponent(id)}`);
      if (!active || generation !== interruptionGeneration || !["paused", "cancelled"].includes(session.status)) return;
      interruptionSessionId = id;
      interruptionFocus = document.activeElement;
      interruptionDialog.replaceChildren();
      const header = node("header", "", interruptionDialog);
      node("h2", session.status === "paused" ? "오토런이 일시정지되었습니다" : "오토런 세션이 종료되었습니다", header).id = "auto-run-interruption-title";
      node("strong", session.name || `세션 ${id.slice(0, 8)}`, header);
      const body = node("div", "", interruptionDialog);
      body.className = "auto-run-completion-body";
      node("p", session.status === "cancelled" ? "사용자 요청으로 오토런 세션을 종료했습니다."
        : session.pause_message || session.pause_reason || "오토런 세션이 일시정지되었습니다.", body);
      if (session.pause_message && session.pause_reason && session.pause_message !== session.pause_reason) {
        const raw = node("details", "", body);
        node("summary", "상세 오류", raw);
        node("p", session.pause_reason, raw);
      }
      if (session.status === "paused") {
        node("h3", "자동으로 다시 시도하기", body);
        node("p", session.manual_conversation
          ? "같은 Codex 대화에서 이전 오류와 현재 상태를 확인하고 해결을 시도할 수 있습니다. 일시적인 오류라면 재개만으로 진행될 수 있습니다."
          : "저장된 Codex 대화가 없으므로 새 실행에서 현재 상태를 확인합니다. 일시적인 오류라면 재개만으로 진행될 수 있습니다.", body);
      } else node("p", "종료한 오토런은 재개할 수 없습니다. 아래 명령은 Codex 대화 확인·수정용입니다.", body);
      node("h3", "직접 확인하고 수정하기", body);
      node("p", "같은 문제가 반복되거나 직접 확인하고 싶다면 터미널에서 아래 명령을 실행하세요. 직접 확인은 필수가 아닙니다.", body);
      const manual = session.manual_conversation;
      if (manual) {
        node("p", `WI: ${manual.work_item_id} · Codex 대화: ${manual.thread_id}`, body);
        const command = node("pre", "", body);
        command.className = "auto-run-resume-command";
        node("code", manual.command, command);
        const copy = node("button", "명령어 복사", body);
        copy.type = "button"; copy.className = "secondary-button";
        const feedback = node("p", "", body); feedback.setAttribute("role", "status");
        copy.addEventListener("click", async () => {
          try { await navigator.clipboard.writeText(manual.command); feedback.textContent = "명령어를 복사했습니다."; }
          catch { feedback.textContent = "자동 복사가 불가능합니다. 위 명령어를 직접 선택해 복사하세요."; }
        });
        node("p", "같은 작업 폴더·브랜치에서 수정하고 커밋·브랜치 전환·병합은 하지 마세요. 오토런이 WI 시작 당시의 커밋을 기준으로 완료 커밋을 만들기 때문에 수동 커밋은 자동 완료를 막을 수 있습니다. 수동 대화는 오토런 실행 기록에 포함되지 않습니다.", body);
      } else node("p", "이 WI에 저장된 Codex 대화 ID가 없어 재개 명령을 제공할 수 없습니다. 실행 오류를 확인하세요.", body);
      if (session.status === "paused") node("p", "수동 작업을 했다면 해당 Codex를 종료한 뒤 오토런을 재개하세요. 수동 Codex 종료 여부는 자동 감지하지 않습니다.", body);
      const footer = node("footer", "", interruptionDialog);
      const close = node("button", "닫기", footer); close.type = "button"; close.className = "secondary-button";
      close.addEventListener("click", () => interruptionDialog.close());
      if (session.status === "paused" && session.resume_kind) {
        const resume = node("button", session.resume_kind === "final_check" ? "최종 검토 재개" : "오토런 재개", footer);
        resume.type = "button"; resume.className = "primary-button"; resume.disabled = Boolean(session.process_problem);
        resume.addEventListener("click", () => controlSession(id, session.resume_kind === "final_check"
          ? `resume-final-check/${encodeURIComponent(session.resume_final_run_id)}` : "resume"));
      }
      if (session.process_problem) node("p", session.process_problem, body);
      interruptionDialog.showModal();
    } catch (error) { detailError.textContent = error.message; }
    finally { interruptionOpening = false; }
  }

  function showNextInterruption() {
    if (!active || completionDialog.open || interruptionDialog.open || interruptionOpening || !interruptionQueue.length) return;
    showInterruption(interruptionQueue.shift());
  }

  function observeCompletions(values) {
    for (const value of values) {
      const previous = completionStatuses.get(value.id);
      completionStatuses.set(value.id, value.status);
      if (completionSession?.id === value.id) {
        completionSession = {...completionSession, ...value};
        renderCompletion();
      }
      if (previous && previous !== value.status && ["paused", "cancelled"].includes(value.status)) interruptionQueue.push(value.id);
      if (interruptionSessionId === value.id && !["paused", "cancelled"].includes(value.status)) interruptionDialog.close();
      if (previous && previous !== "completed" && value.status === "completed" && !completionNotified.has(value.id)) {
        completionNotified.add(value.id);
        completionQueue.push(value);
      }
    }
    showNextCompletion();
    showNextInterruption();
  }

  function showNextCompletion() {
    if (!active || completionDialog.open || interruptionDialog.open || interruptionOpening || !completionQueue.length) return;
    completionSession = completionQueue.shift();
    completionFocus = document.activeElement;
    renderCompletion();
    completionDialog.showModal();
  }

  function renderCompletion() {
    const session = completionSession;
    if (!session) return;
    const snapshot = JSON.stringify([session, completionBusy, completionError]);
    if (snapshot === completionSnapshot) return;
    completionSnapshot = snapshot;
    const focusKey = completionDialog.contains(document.activeElement) ? document.activeElement.dataset.action : null;
    completionDialog.replaceChildren();
    const header = node("header", "", completionDialog);
    node("span", "✓", header).className = "auto-run-completion-check";
    const close = node("button", "×", header);
    close.className = "auto-run-completion-close";
    close.type = "button";
    close.dataset.action = "close";
    close.setAttribute("aria-label", "완료 알림 닫기");
    close.addEventListener("click", () => completionDialog.close());
    node("h2", "오토런이 완료되었습니다", header).id = "auto-run-completion-title";
    node("p", "선택한 모든 WI의 작업이 완료되었습니다.", header);
    node("strong", session.name || `세션 ${session.id.slice(0, 8)}`, header).className = "auto-run-completion-name";
    const body = node("div", "", completionDialog);
    body.className = "auto-run-completion-body";
    const metrics = node("div", "", body);
    metrics.className = "auto-run-completion-metrics";
    const count = session.completed_wi_count ?? session.items?.filter(item => item.status === "completed").length ?? 0;
    const total = session.total_wi_count ?? session.items?.length ?? count;
    for (const [label, value] of [["완료한 WI", `${count} / ${total}개 완료`], ["소요 시간", detailElapsed(session)]]) {
      const metric = node("div", "", metrics);
      node("small", label, metric);
      node("strong", value, metric);
    }
    const state = ["published", "failed", "skipped"].includes(session.publish_status) ? session.publish_status : "publishing";
    const panel = node("section", "", body);
    panel.className = `auto-run-completion-publication is-${state}`;
    panel.setAttribute("aria-live", "polite");
    const titles = {published: "PR 게시 완료", publishing: "PR 게시 중", failed: "PR 게시 실패", skipped: "변경 없음 · PR 생략"};
    const publicationBadge = node("strong", titles[state], panel);
    publicationBadge.className = "auto-run-completion-badge";
    pill(publicationBadge, "status", state);
    const messages = {
      published: "작업 결과를 게시하고 PR을 생성했습니다.",
      publishing: "작업 결과를 원격 저장소에 게시하고 PR을 생성하고 있습니다.",
      failed: "작업은 완료됐지만 PR 게시에 실패했습니다.",
      skipped: "게시할 변경사항이 없어 PR을 생성하지 않았습니다.",
    };
    node("h3", messages[state], panel);
    if (state === "failed") {
      node("p", session.publish_error || "게시 상태를 확인한 뒤 다시 시도해 주세요.", panel);
      node("p", "완료된 WI와 작업 커밋은 보존되어 있습니다.", panel);
    } else if (state === "publishing") node("p", "게시 결과가 준비되면 이 창에서 확인할 수 있습니다.", panel);
    if (completionError) node("p", completionError, panel).setAttribute("role", "alert");
    const footer = node("footer", "", completionDialog);
    function button(text, key, handler, primary = false) {
      const element = node("button", text, footer);
      element.type = "button";
      element.dataset.action = key;
      element.className = primary ? "primary-button" : "secondary-button";
      element.addEventListener("click", handler);
      return element;
    }
    button("닫기", "dismiss", () => completionDialog.close());
    const openDetails = () => {
      location.hash = `auto-run/${session.id}`;
      completionDialog.close();
    };
    button("세션 상세 보기", "details", openDetails);
    if (state === "published" && /^https?:\/\//i.test(session.pr_url || "")) {
      const link = node("a", "PR 열기 ↗", footer);
      link.className = "primary-button";
      link.href = session.pr_url;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      link.dataset.action = "pr";
    } else if (state === "failed") {
      button(completionBusy ? "재시도 중…" : "PR 게시 재시도", "retry", retryCompletionPublication, true).disabled = completionBusy;
    } else if (state === "skipped") button("실행 기록 보기", "records", openDetails, true);
    else if (state === "publishing") button("PR 게시 중", "publishing", () => {}, true).disabled = true;
    if (focusKey) [...completionDialog.querySelectorAll("[data-action]")].find(element => element.dataset.action === focusKey)?.focus({preventScroll: true});
  }

  async function retryCompletionPublication() {
    if (completionBusy || !completionSession) return;
    const id = completionSession.id;
    completionBusy = true;
    completionError = "";
    renderCompletion();
    try {
      const result = await api(`/api/auto-run/sessions/${encodeURIComponent(id)}/publish`, {method: "POST"});
      if (completionSession?.id === id) completionSession = result;
    } catch (error) {
      if (completionSession?.id === id) completionError = error.message;
    } finally {
      completionBusy = false;
      renderCompletion();
      refresh();
    }
  }

  function node(tag, text, parent) {
    const element = document.createElement(tag);
    if (text) element.textContent = text;
    parent.append(element);
    return element;
  }

  // Shared semantic appearance, independent of the section rendering a pill.
  function pill(element, category, value = "", compact = false) {
    const tones = {
      pending: "waiting", queued: "waiting", running: "active", claimed: "active", publishing: "active",
      completed: "success", succeeded: "success", published: "success", passed: "success", closed: "success",
      paused: "warning", warning: "warning", pause_requested: "stopping",
      failed: "danger", cancelled: "neutral", interrupted: "neutral", skipped: "neutral", waived: "neutral", unknown: "neutral",
    };
    element.classList.add("harness-pill");
    element.dataset.pillCategory = category;
    element.dataset.pillSize = compact ? "compact" : "default";
    element.dataset.pillTone = category === "kind" ? (value === "final_check" ? "review" : "work")
      : category === "status" ? tones[value] || "neutral" : "neutral";
    element.dataset.pillBusy = String(category === "status" && ["running", "claimed", "publishing"].includes(value));
    return element;
  }

  const usageEnabled = document.querySelector("#auto-run-usage-enabled");
  const fiveHourMin = document.querySelector("#auto-run-five-hour-min");
  const weeklyMin = document.querySelector("#auto-run-weekly-min");
  usageEnabled.addEventListener("change", () => {
    fiveHourMin.disabled = weeklyMin.disabled = !usageEnabled.checked;
  });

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

  const wiPreview = node("section", "", document.body);
  wiPreview.id = "auto-run-wi-preview";
  wiPreview.className = "auto-run-wi-preview";
  wiPreview.setAttribute("popover", "manual");
  wiPreview.setAttribute("role", "tooltip");
  wiPreview.tabIndex = -1;
  let previewAnchor = null;
  let previewVersion = 0;
  let previewCloseTimer = null;
  const previewCache = new Map();

  function closeWIPreview() {
    clearTimeout(previewCloseTimer);
    previewVersion++;
    previewAnchor?.setAttribute("aria-expanded", "false");
    previewAnchor?.removeAttribute("aria-describedby");
    previewAnchor = null;
    if (wiPreview.matches(":popover-open")) wiPreview.hidePopover();
  }

  function positionWIPreview() {
    if (!previewAnchor?.isConnected) { closeWIPreview(); return; }
    const rect = previewAnchor.getBoundingClientRect();
    const workspace = previewAnchor.closest(".auto-run-create-body")?.getBoundingClientRect();
    const top = Math.max(8, workspace?.top ?? 0, document.querySelector(".top-bar")?.getBoundingClientRect().bottom ?? 0);
    const bottom = Math.min(window.innerHeight - 8, document.querySelector(".auto-run-create-actions")?.getBoundingClientRect().top ?? window.innerHeight);
    if (rect.bottom <= top || rect.top >= bottom || rect.right <= 0 || rect.left >= window.innerWidth) { closeWIPreview(); return; }
    wiPreview.style.width = `${Math.min(400, window.innerWidth - 24)}px`;
    wiPreview.style.maxHeight = `${Math.min(440, Math.max(80, bottom - top))}px`;
    const card = wiPreview.getBoundingClientRect();
    let left, cardTop;
    if (rect.right + 12 + card.width <= window.innerWidth - 12 || rect.left - card.width - 12 >= 12) {
      left = rect.right + 12 + card.width <= window.innerWidth - 12 ? rect.right + 12 : rect.left - card.width - 12;
      cardTop = Math.max(top, Math.min(rect.top - 12, bottom - card.height));
    } else {
      // On narrow screens use the space above/below, keeping the trigger
      // accessible instead of placing a top-layer card over its button.
      left = rect.right - card.width;
      const below = bottom - rect.bottom - 8;
      const above = rect.top - top - 8;
      const openBelow = below >= Math.min(card.height, 180) || below >= above;
      wiPreview.style.maxHeight = `${Math.max(0, Math.min(440, openBelow ? below : above))}px`;
      cardTop = openBelow ? rect.bottom + 8 : rect.top - 8 - wiPreview.getBoundingClientRect().height;
    }
    wiPreview.style.left = `${Math.max(12, Math.min(left, window.innerWidth - card.width - 12))}px`;
    wiPreview.style.top = `${cardTop}px`;
  }

  function schedulePreviewClose() {
    clearTimeout(previewCloseTimer);
    previewCloseTimer = setTimeout(() => {
      if (!previewAnchor?.matches(":hover, :focus") && !wiPreview.matches(":hover, :focus-within")) closeWIPreview();
    }, 180);
  }

  function renderWIPreview(item, criteria = null, error = "") {
    wiPreview.replaceChildren();
    node("code", item.id, wiPreview).className = "auto-run-wi-preview-id";
    node("h3", item.title, wiPreview);
    const meta = node("div", "", wiPreview);
    meta.className = "auto-run-wi-preview-meta";
    badgeFor(item, meta);
    if (item.kind) node("span", {implementation: "구현", bug: "버그 수정", research: "조사", decision: "결정", refactor: "리팩터링", migration: "이전", verification: "검증", maintenance: "유지보수"}[item.kind] || item.kind, meta);
    for (const [label, text] of [["목표", item.goal], ["설명", item.description], ["다음 행동", item.next_action]]) {
      if (!text) continue;
      node("h4", label, wiPreview);
      node("p", text, wiPreview);
    }
    node("h4", "완료 조건", wiPreview);
    if (error) {
      const message = node("p", error, wiPreview);
      message.className = "auto-run-wi-preview-error";
      message.setAttribute("role", "alert");
    } else if (criteria === null) node("p", "상세 정보를 불러오는 중…", wiPreview);
    else if (!criteria.length) node("p", item.is_draft ? "Draft WI입니다. 실행 전 완료 조건을 구체화합니다." : "등록된 완료 조건이 없습니다.", wiPreview);
    else {
      const list = node("ol", "", wiPreview);
      for (const criterion of criteria) node("li", criterion.description, list);
    }
    positionWIPreview();
  }

  async function openWIPreview(button, item) {
    clearTimeout(previewCloseTimer);
    if (previewAnchor === button && wiPreview.matches(":popover-open")) return;
    closeWIPreview();
    previewAnchor = button;
    const version = ++previewVersion;
    button.setAttribute("aria-expanded", "true");
    button.setAttribute("aria-describedby", wiPreview.id);
    wiPreview.showPopover();
    renderWIPreview(item);
    try {
      let cached = previewCache.get(item.id);
      if (!cached || Date.now() - cached.savedAt > 10000) {
        cached = {data: await api(`/api/work-items/${encodeURIComponent(item.id)}`), savedAt: Date.now()};
        previewCache.set(item.id, cached);
      }
      if (version === previewVersion) renderWIPreview(cached.data.work_item, cached.data.acceptance_criteria || []);
    } catch (error) {
      if (version === previewVersion) renderWIPreview(item, null, `상세 정보를 불러오지 못했습니다. ${error.message}`);
    }
  }

  function addWIPreviewButton(parent, item) {
    const button = node("button", "ⓘ", parent);
    button.type = "button";
    button.className = "auto-run-wi-info";
    button.setAttribute("aria-label", `${item.title} 상세 정보`);
    button.setAttribute("aria-expanded", "false");
    button.addEventListener("pointerenter", event => { if (event.pointerType !== "touch") openWIPreview(button, item); });
    button.addEventListener("focus", () => openWIPreview(button, item));
    button.addEventListener("click", () => openWIPreview(button, item));
    button.addEventListener("pointerleave", schedulePreviewClose);
    button.addEventListener("blur", schedulePreviewClose);
    button.addEventListener("keydown", event => {
      if (event.key === "ArrowDown") { event.preventDefault(); wiPreview.focus(); }
    });
  }

  wiPreview.addEventListener("pointerenter", () => clearTimeout(previewCloseTimer));
  wiPreview.addEventListener("pointerleave", schedulePreviewClose);
  wiPreview.addEventListener("focusout", schedulePreviewClose);
  document.addEventListener("keydown", event => {
    if (event.key === "Escape" && previewAnchor) {
      if (wiPreview.contains(document.activeElement)) previewAnchor.focus();
      closeWIPreview();
    }
  });
  document.addEventListener("pointerdown", event => {
    if (previewAnchor && !previewAnchor.contains(event.target) && !wiPreview.contains(event.target)) closeWIPreview();
  });
  window.addEventListener("resize", () => { if (previewAnchor) positionWIPreview(); });
  window.addEventListener("scroll", event => {
    if (previewAnchor && !wiPreview.contains(event.target)) positionWIPreview();
  }, true);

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
      const effortFrame = node("div", "", controls);
      effortFrame.className = "auto-run-effort-frame";
      const effort = node("select", "", effortFrame);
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
    closeWIPreview();
    options.replaceChildren();
    const query = search.value.trim().toLowerCase();
    const groups = new Map(data.features.map(feature => [feature.id, {title: feature.title, items: []}]));
    groups.set(null, {title: "Feature 미지정", items: []});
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
        const choice = node("div", "", section);
        choice.className = "auto-run-wi-choice";
        const label = node("label", "", choice);
        label.className = "auto-run-wi-label";
        const input = node("input", "", label);
        input.type = "checkbox";
        input.checked = checkedIds.has(item.id);
        input.disabled = !available(item);
        node("span", item.title, label).title = item.title;
        if (item.assigned_session_id) {
          choice.classList.add("is-disabled");
          node("small", "다른 세션에 배정됨", choice);
        } else badgeFor(item, choice);
        addWIPreviewButton(choice, item);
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
    document.querySelector("#visible-count").textContent = `${sessions.length} sessions`;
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

  const timelineConnections = new ResizeObserver(entries => {
    for (const {target} of entries) {
      const items = [...target.children];
      for (let index = 0; index < items.length; index++) {
        const next = items[index + 1];
        items[index].classList.toggle("has-next-in-row", Boolean(next && Math.abs(items[index].offsetTop - next.offsetTop) < 2));
      }
    }
  });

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
    const previousWorkspace = detail.querySelector(".auto-run-turn-workspace");
    const previousEvents = previousWorkspace?.querySelector(".auto-run-live-events");
    rememberActivityPosition(previousEvents);
    const previousEventsTop = previousEvents?.scrollTop || 0;
    const scrollParents = [];
    for (let parent = detail.parentElement; parent; parent = parent.parentElement) {
      if (parent.scrollHeight > parent.clientHeight) scrollParents.push([parent, parent.scrollTop, parent.scrollLeft]);
    }
    const previousError = detail.querySelector(".auto-run-error-details");
    const errorWasOpen = previousError?.open && previousError.dataset.reason === (session?.failure_diagnostics?.reason || session?.pause_reason);
    detail.replaceChildren();
    if (!session) return;
    document.querySelector("#dock-summary").textContent = `오토런 · ${labels[session.status] || session.status}`;
    const summary = node("section", "", detail);
    summary.className = "auto-run-panel auto-run-session-summary";
    summary.setAttribute("aria-label", "세션 정보");
    const header = node("div", "", summary);
    header.className = "auto-run-detail-header";
    const identity = node("div", "", header);
    identity.className = "auto-run-session-identity";
    node("h2", session.name || "오토런 세션", identity);
    pill(node("code", session.id.slice(0, 8), identity), "id").title = session.id;
    const stateGroup = node("div", "", header);
    stateGroup.className = "auto-run-session-statuses";
    function statusBadge(label, value, status) {
      const group = node("div", "", stateGroup);
      group.className = "auto-run-session-status";
      node("span", label, group);
      const badge = node("strong", value, group);
      badge.className = `auto-run-summary-badge is-${status}`;
      pill(badge, "status", status);
    }
    statusBadge("작업", labels[session.status] || session.status, session.status);
    const publicationLabels = {pending: "게시 대기", publishing: "게시 중", published: "게시 완료", failed: "게시 실패", skipped: "변경 없음 · PR 생략"};
    if (session.status === "completed") {
      statusBadge("PR", publicationLabels[session.publish_status] || "게시 대기", session.publish_status || "pending");
      if (session.publish_status === "published" && /^https?:\/\//i.test(session.pr_url || "")) {
        const link = node("a", "PR 보기 ↗", stateGroup);
        link.className = "primary-button auto-run-summary-pr";
        link.href = session.pr_url;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
      }
    }
    const metrics = node("div", "", summary);
    metrics.className = "auto-run-detail-metrics";
    const completed = session.items.filter(item => item.status === "completed").length;
    for (const [name, value] of [["완료한 WI", `${completed} / ${session.items.length}`], ["소요 시간", detailElapsed(session)], ["에이전트", "Codex"]]) {
      const metric = node("div", "", metrics);
      node("small", name, metric);
      const output = node("strong", value, metric);
      if (name === "소요 시간") output.className = "auto-run-detail-clock";
    }
    node("p", session.usage_guard_enabled
      ? `사용량 보호 켜짐 · 5시간 잔여 ${session.five_hour_min_remaining}% / 주간 잔여 ${session.weekly_min_remaining}% 이하에서 일시정지`
      : "사용량 보호 꺼짐", summary).className = "auto-run-usage-summary";
    const progress = node("progress", "", summary);
    progress.className = "auto-run-detail-progress";
    progress.max = Math.max(session.items.length, 1);
    progress.value = completed;
    progress.setAttribute("aria-label", "완료한 작업 항목");
    const controls = node("div", "", summary);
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
    if (["paused", "cancelled"].includes(session.status)) {
      const help = node("button", "중단 안내 · Codex 대화 열기", controls);
      help.type = "button"; help.className = "secondary-button";
      help.addEventListener("click", () => showInterruption(session.id));
    }
    if (session.status === "completed") {
      if (session.publish_error) node("p", session.publish_error, controls).setAttribute("role", "alert");
      if (["failed", "pending", "publishing"].includes(session.publish_status)) action("PR 게시 재시도", "publish");
    }
    if (controlError) node("p", controlError, controls).setAttribute("role", "alert");
    if (session.pause_reason) {
      node("p", session.pause_message || session.pause_reason, summary);
    }
    if (session.failure_diagnostics) {
      const failure = session.failure_diagnostics;
      const diagnostics = node("details", "", summary);
      diagnostics.className = "auto-run-error-details";
      diagnostics.dataset.reason = failure.reason;
      diagnostics.open = Boolean(errorWasOpen);
      const stageLabels = {worker: "워커 실행", ups: "UPS (요청 시작 훅)", codex: "Codex 실행", git: "Git 작업", publish: "PR 게시", run: "Run (작업 실행)"};
      node("summary", `상세 오류 · ${stageLabels[failure.stage] || failure.stage}`, diagnostics);
      node("p", failure.reason, diagnostics);
      node("p", failure.recovery, diagnostics);
      for (const [key, label] of [["session_id", "세션"], ["work_item_id", "WI (작업 항목)"], ["run_id", "Run (실행 기록)"], ["request_id", "실행 요청"]]) {
        if (failure[key]) node("p", `${label}: ${failure[key]}`, diagnostics);
      }
    }
    const current = session.status === "cancelled" ? null : session.items.find(item => item.work_item_id === session.current_work_item_id);
    const selectedItem = session.items.find(item => item.work_item_id === inspectedWI) || current || session.items.at(-1);
    const execution = node("section", "", detail);
    execution.className = "auto-run-panel auto-run-session-execution";
    execution.setAttribute("aria-label", "실행 타임라인 및 작업 기록");
    const timelineHeader = node("div", "", execution);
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

    timelineConnections.disconnect();
    const rows = node("ol", "", execution);
    rows.className = "auto-run-detail-timeline";
    timelineConnections.observe(rows);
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
      const top = node("div", "", button);
      top.className = "auto-run-timeline-top";
      node("small", String(item.sort_order).padStart(2, "0"), top).className = "auto-run-timeline-number";
      const timelineStatus = node("span", labels[status] || status, top);
      timelineStatus.className = "auto-run-timeline-status";
      pill(timelineStatus, "status", status, true);
      node("strong", item.title, button).className = "auto-run-timeline-title";
      let note = "실행 기록 보기 →";
      if (status === "pending" || status === "queued") {
        const pending = session.items.filter(entry => entry.status !== "completed");
        note = `대기열 #${pending.indexOf(item) + 1}`;
      } else if (status === "completed") note = item.commit_id ? `커밋 ${item.commit_id.slice(0, 8)}` : "작업 완료";
      else if (status === "running") note = "Live Execution 보기 →";
      else if (status === "failed") note = "실패 기록 보기 →";
      node("span", note, button).className = "auto-run-timeline-note";
      button.addEventListener("click", () => {
        choose(item.work_item_id);
        if (!["pending", "queued"].includes(status)) {
          const record = detail.querySelector(".auto-run-inspector");
          record.scrollIntoView({block: "start", behavior: "auto"});
        }
      });
    }

    const inspector = node("section", "", execution);
    inspector.className = "auto-run-inspector auto-run-unified";
    const heading = node("header", "", inspector);
    heading.className = "auto-run-inspector-header";
    node("h3", "작업 실행 기록", heading);
    if (!selectedItem) { node("p", "표시할 작업이 없습니다.", inspector); return; }
    const title = node("div", "", heading);
    title.className = "auto-run-inspector-title";
    node("strong", selectedItem.title, title);
    pill(node("code", selectedItem.work_item_id, title), "id").classList.add("auto-run-inspector-id", "auto-run-wi-pill");
    const stateLabel = selectedItem === current && session.status === "paused" ? "일시정지"
      : session.status === "cancelled" && selectedItem.status !== "completed" ? "종료"
        : labels[selectedItem.status] || selectedItem.status;
    pill(node("span", selectedItem.model, title), "model").classList.add("auto-run-inspector-model", "auto-run-wi-pill");
    const wiState = selectedItem === current && session.status === "paused" ? "paused"
      : session.status === "cancelled" && selectedItem.status !== "completed" ? "cancelled" : selectedItem.status;
    pill(node("span", stateLabel, title), "status", wiState).classList.add("auto-run-wi-status", "auto-run-wi-pill");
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
      if (previousWorkspace && previousEvents.dataset.wiId === selectedItem.work_item_id && previousEvents.dataset.sessionId === session.id) {
        content.append(previousWorkspace);
        previousEvents.scrollTop = previousEventsTop;
        loadSelectedActivity(session.id, selectedItem.work_item_id, previousEvents);
      } else {
        const workspace = node("div", "", content);
        workspace.className = "auto-run-turn-workspace";
        const navigation = node("nav", "", workspace);
        navigation.className = "auto-run-turn-list";
        navigation.setAttribute("aria-label", "대화 선택");
        const main = node("div", "", workspace);
        main.className = "auto-run-turn-main";
        node("div", "", main).className = "auto-run-turn-heading";
        const viewport = node("div", "", main);
        viewport.className = "auto-run-message-viewport";
        const events = node("ol", "", viewport);
        events.className = "auto-run-live-events auto-run-messages";
        events.dataset.wiId = selectedItem.work_item_id;
        events.dataset.sessionId = session.id;
        events.tabIndex = 0;
        events.setAttribute("aria-label", "실행 기록 메시지");
        const jump = node("button", "", viewport);
        jump.type = "button";
        jump.className = "auto-run-new-messages";
        jump.hidden = true;
        jump.addEventListener("click", () => {
          events.scrollTop = events.scrollHeight;
          const state = activityViewStates.get(events.dataset.viewKey);
          if (state) state.unread.clear();
          rememberActivityPosition(events);
          updateActivityJump(events);
          events.focus({preventScroll: true});
        });
        events.addEventListener("scroll", () => {
          rememberActivityPosition(events);
          updateActivityJump(events);
        }, {passive: true});
        loadSelectedActivity(session.id, selectedItem.work_item_id, events);
      }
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
        pill(node("strong", run.id, header), "id").classList.add("auto-run-history-id");
        const status = node("span", runLabels[run.status] || labels[run.status] || run.status, header);
        status.className = "auto-run-history-pill auto-run-history-status";
        pill(status, "status", run.status);
        pill(node("span", run.kind === "final_check" ? "최종 검토" : "일반 작업", header), "kind", run.kind).classList.add("auto-run-history-pill");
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
        pill(status, "status", criterion.status);
        node("p", criterion.description, card).className = "auto-run-criterion-description";
      }
      if (!criteria.children.length) node("p", "등록된 완료 조건이 없습니다.", content);
    }
    for (const [parent, top, left] of scrollParents) { parent.scrollTop = top; parent.scrollLeft = left; }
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
        const statusNames = {pending: "대기", claimed: "실행 중", closed: "완료", cancelled: "중단", running: "실행 중", succeeded: "성공", failed: "실패", interrupted: "중단"};
        const selectTurn = value => {
          rememberActivityPosition(list);
          if (value) selectedTurns.set(key, value);
          else selectedTurns.delete(key);
          list.dataset.snapshot = "";
          loadSelectedActivity(id, wi, list);
        };
        node("strong", "대화 목록", navigation);
        const dropdown = node("select", "", navigation);
        dropdown.className = "auto-run-turn-dropdown";
        dropdown.setAttribute("aria-label", "대화 선택");
        result.turns.forEach((turn, index) => {
          const phase = turn.kind === "final_check" ? "최종 검토" : "일반 작업";
          const state = statusNames[turn.run_status || turn.request_status] || turn.request_status;
          const label = `대화 ${index + 1} · ${phase} · ${state}`;
          dropdown.add(new Option(label, turn.id, false, turn.id === result.selected_request_id));
          const button = node("button", "", navigation);
          button.type = "button";
          button.className = "auto-run-turn-choice";
          button.setAttribute("aria-pressed", String(turn.id === result.selected_request_id));
          const row = node("div", "", button);
          row.className = "auto-run-conversation-row";
          node("code", `#${index + 1}`, row).className = "auto-run-conversation-wi";
          const outcome = node("small", state, row);
          outcome.className = "auto-run-conversation-result";
          outcome.dataset.status = turn.run_status || turn.request_status;
          pill(outcome, "status", turn.run_status || turn.request_status, true);
          const meta = node("div", "", button);
          meta.className = "auto-run-conversation-meta";
          pill(node("span", phase, meta), "kind", turn.kind, true).classList.add("auto-run-conversation-kind");
          node("time", formatCreated(turn.created_at), meta);
          button.addEventListener("click", () => selectTurn(turn.id));
          if (turn.id === result.selected_request_id) {
            const identity = node("div", "", heading);
            identity.className = "auto-run-conversation-heading-identity";
            node("strong", `대화 ${index + 1}`, identity);
            pill(node("span", phase, identity), "kind", turn.kind).classList.add("auto-run-conversation-kind");
            if (turn.run_id) pill(node("code", turn.run_id, identity), "id");
            const actions = node("div", "", heading);
            actions.className = "auto-run-conversation-heading-actions";
            const status = node("small", state, actions);
            status.className = "auto-run-conversation-result";
            status.dataset.status = turn.run_status || turn.request_status;
            pill(status, "status", turn.run_status || turn.request_status);
          }
        });
        dropdown.addEventListener("change", () => selectTurn(dropdown.value));
        if (requested && heading.querySelector(".auto-run-conversation-heading-actions")) {
          const live = node("button", "진행 중인 대화로 이동 →", heading.querySelector(".auto-run-conversation-heading-actions"));
          live.type = "button";
          live.className = "primary-button auto-run-conversation-live";
          live.addEventListener("click", () => selectTurn(null));
        }
      }
      renderActivity(list, result.activity, `${key}/${result.selected_request_id || "none"}`);
      const main = list.closest(".auto-run-turn-main");
      main.querySelector(".auto-run-activity-error")?.remove();
      main.querySelector(".auto-run-turn-notice")?.remove();
      const turn = result.turns.find(turn => turn.id === result.selected_request_id);
      if (turn && ["closed", "cancelled"].includes(turn.request_status)) {
        const notice = node("div", "", main);
        notice.className = "auto-run-turn-notice";
        notice.setAttribute("role", "status");
        const state = {succeeded: "성공", failed: "실패", interrupted: "중단", cancelled: "취소"};
        node("strong", `대화 종료 · ${state[turn.run_status] || (turn.request_status === "cancelled" ? "중단" : "완료")}`, notice);
        if (result.usage) {
          const format = value => Number.isInteger(value) ? value.toLocaleString("ko-KR") : "미제공";
          node("p", `대화 누적 사용량 · 입력 ${format(result.usage.input_tokens)} · 캐시 입력 ${format(result.usage.cached_input_tokens)} · 출력 ${format(result.usage.output_tokens)} 토큰`, notice);
          notice.title = "현재 대화 종료 시점의 Codex 대화 누적 사용량이며, 이전 대화 사용량을 포함합니다. 캐시 입력은 입력 토큰에 포함됩니다.";
        } else node("p", "토큰 사용량이 제공되지 않았습니다.", notice);
      }
    } catch (error) {
      if (list.isConnected && version === activityFetch) {
        const main = list.closest(".auto-run-turn-main");
        let message = main.querySelector(".auto-run-activity-error");
        if (!message) {
          message = node("p", "", main);
          message.className = "auto-run-activity-error";
          message.setAttribute("role", "alert");
        }
        message.textContent = error.message;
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

  function rememberActivityPosition(list) {
    const state = list && activityViewStates.get(list.dataset.viewKey);
    if (!state) return;
    state.scrollTop = list.scrollTop;
    const top = list.getBoundingClientRect().top;
    const anchor = [...list.querySelectorAll("[data-item-key]")].find(row => row.getBoundingClientRect().bottom > top + 1);
    state.anchorKey = anchor?.dataset.itemKey;
    state.anchorOffset = anchor ? anchor.getBoundingClientRect().top - top : 0;
  }

  function updateActivityJump(list) {
    const state = activityViewStates.get(list.dataset.viewKey);
    const jump = list.parentElement.querySelector(".auto-run-new-messages");
    if (!state || !jump) return;
    const atBottom = list.scrollHeight - list.clientHeight - list.scrollTop <= 4;
    if (atBottom) state.unread.clear();
    jump.hidden = atBottom;
    const label = state.unread.size ? `새 메시지 ${state.unread.size}개` : "맨 아래로";
    if (jump.dataset.label !== label) {
      jump.dataset.label = label;
      jump.replaceChildren();
      node("span", label, jump);
      node("span", "↓", jump).setAttribute("aria-hidden", "true");
      jump.setAttribute("aria-label", state.unread.size ? `${label}. 맨 아래로 이동` : "맨 아래로 이동");
    }
  }

  function renderActivity(list, activity, viewKey) {
    if (!list) return;
    const sameView = list.dataset.viewKey === viewKey;
    rememberActivityPosition(list);
    if (!sameView) {
      list.replaceChildren();
      list.dataset.snapshot = "";
      list.dataset.viewKey = viewKey;
    }
    let state = activityViewStates.get(viewKey);
    if (!state) {
      state = {scrollTop: 0, anchorKey: null, anchorOffset: 0, known: new Set(), unread: new Set(), initialized: false};
      activityViewStates.set(viewKey, state);
    }
    const snapshot = JSON.stringify(activity);
    if (list.dataset.snapshot === snapshot) { updateActivityJump(list); return; }
    list.dataset.snapshot = snapshot;
    const existing = new Map([...list.querySelectorAll("[data-item-key]")].map(row => [row.dataset.itemKey, row]));
    const existingGroups = new Map([...list.children].map(group => [group.dataset.groupKey, group]));
    const groups = [];
    const placements = new Map();
    let currentGroup = null;
    function createMessageGroup(key, preparation) {
      let group = existingGroups.get(key);
      if (!group) {
        group = document.createElement("li");
        group.className = "auto-run-chat-group";
        group.dataset.groupKey = key;
        const avatar = node("div", "", group);
        avatar.className = "auto-run-chat-avatar";
        const logo = node("img", "", avatar);
        logo.src = "/static/openai-blossom.svg";
        logo.alt = "Codex";
        const body = node("div", "", group);
        body.className = "auto-run-chat-body";
        const name = node("div", "", body);
        name.className = "auto-run-chat-author";
        node("strong", "Codex", name);
        node("span", preparation ? "실행 준비" : "에이전트", name);
        node("div", "", body).className = "auto-run-chat-bubble";
      }
      groups.push(group);
      placements.set(group.querySelector(".auto-run-chat-bubble"), []);
      return group;
    }
    const itemKeys = new Set();
    const activityLabels = {bash: "명령 실행", file_edit: "파일 변경", mcp: "MCP 도구 호출", lifecycle: "실행 상태 갱신", other: "도구 실행"};
    const statusLabels = {running: "실행 중", completed: "완료", succeeded: "성공", failed: "실패", warning: "경고", interrupted: "중단", unknown: "결과 미확인"};
    for (const event of activity) {
      const itemKey = event.raw?.id || JSON.stringify(event);
      itemKeys.add(itemKey);
      if (state.initialized && !state.known.has(itemKey)) state.unread.add(itemKey);
      if (event.type === "agent_message" || !currentGroup) currentGroup = createMessageGroup(event.type === "agent_message" ? itemKey : "preparation", event.type !== "agent_message");
      const row = existing.get(itemKey) || document.createElement("div");
      row.dataset.itemKey = itemKey;
      placements.get(currentGroup.querySelector(".auto-run-chat-bubble")).push(row);
      const signature = JSON.stringify(event);
      if (row.dataset.snapshot === signature) continue;
      const previousLogs = row.querySelector("details");
      const logsWereOpen = previousLogs?.open;
      const logScrollTop = previousLogs?.querySelector("pre")?.scrollTop || 0;
      const logsWereFocused = previousLogs?.contains(document.activeElement);
      row.replaceChildren();
      row.dataset.snapshot = signature;
      row.className = `is-${event.status} type-${event.type || "tool"}`;
      const card = node("article", "", row);
      card.className = "auto-run-message-card";
      const header = node("div", "", card);
      header.className = "auto-run-message-header";
      const typeLabel = event.type === "agent_message" ? "에이전트 알림"
        : event.type === "mcp_tool_call" ? "MCP 도구"
          : event.type === "command_execution" ? "bash"
            : event.type === "error" ? "오류" : "일반 도구";
      const description = node("div", "", header);
      description.className = "auto-run-message-description";
      node("span", `[${typeLabel}]`, description).className = "auto-run-message-type";
      if (event.type !== "agent_message") {
        const text = event.type === "command_execution" ? event.command || event.text || "명령 실행"
          : event.type === "error" ? event.text || (event.status === "warning" ? "경고가 발생했습니다" : "오류가 발생했습니다")
            : mcpActivityMessage(event) || event.tool || activityLabels[event.label] || event.label || "도구 실행";
        description.append(document.createTextNode(` ${text}`));
      }
      pill(node("small", event.type === "error" && event.status === "failed" ? "실패" : statusLabels[event.status] || event.status, header), "status", event.status, true);
      if (event.type === "agent_message") {
        const message = node("p", "", card);
        message.className = "auto-run-message-text";
        node("span", `[${typeLabel}]`, message).className = "auto-run-message-type";
        message.append(document.createTextNode(` ${event.text || ""}`));
      } else if (event.type !== "error" && event.type !== "command_execution" && event.text) {
        node("p", event.text, card).className = "auto-run-message-text";
      } else if (event.type === "command_execution" && event.command && event.text && event.text !== event.command) {
        node("p", event.text, card).className = "auto-run-message-text";
      }
      if (event.raw && event.status !== "running") {
        const logs = node("details", "", card);
        node("summary", "원본 로그", logs);
        const output = node("pre", JSON.stringify(event.raw, null, 2), logs);
        logs.open = Boolean(logsWereOpen);
        output.scrollTop = logScrollTop;
        if (logsWereFocused) logs.querySelector("summary").focus({preventScroll: true});
      }
    }
    // Reconcile existing nodes rather than rebuilding them: open logs and
    // the user's scroll anchor survive polling and item completion updates.
    function reconcile(parent, children) {
      const wanted = new Set(children);
      for (const child of [...parent.children]) if (!wanted.has(child)) child.remove();
      let cursor = parent.firstElementChild;
      for (const child of children) {
        if (child !== cursor) parent.insertBefore(child, cursor);
        cursor = child.nextElementSibling;
      }
    }
    for (const [bubble, children] of placements) reconcile(bubble, children);
    reconcile(list, groups);
    if (!activity.length) node("li", "아직 표시할 실행 활동이 없습니다.", list);
    state.known = itemKeys;
    state.initialized = true;
    // Disable native scroll anchoring in CSS and restore our visible message
    // anchor, including when a preceding item changes height on completion.
    list.scrollTop = state.scrollTop;
    const anchor = [...list.querySelectorAll("[data-item-key]")].find(row => row.dataset.itemKey === state.anchorKey);
    if (anchor) list.scrollTop += anchor.getBoundingClientRect().top - list.getBoundingClientRect().top - state.anchorOffset;
    rememberActivityPosition(list);
    updateActivityJump(list);
  }

  async function controlSession(id, path) {
    if (controlling) return;
    if ((path === "resume" || path.startsWith("resume-final-check/")) &&
        !window.confirm("직접 작업하던 Codex 세션을 종료한 뒤 재개하는 것이 맞나요?\n수동 작업을 하지 않았다면 그대로 재개할 수 있습니다.")) return;
    controlling = true;
    controlError = "";
    renderedDetail = null;
    detail.querySelectorAll("button").forEach(button => { button.disabled = true; });
    try {
      const session = await api(`/api/auto-run/sessions/${encodeURIComponent(id)}/${path}`, {method: "POST"});
      if (interruptionSessionId === id) interruptionDialog.close();
      if (sessionId === id) renderDetail(session);
    } catch (error) {
      if (sessionId === id) controlError = error.message;
      if (interruptionSessionId === id) node("p", error.message, interruptionDialog).setAttribute("role", "alert");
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
          observeCompletions(sessions);
          renderCards();
        } else if (page === "create") {
          renderSelection(data);
        } else {
          detailError.textContent = "";
          observeCompletions([data]);
          renderDetail(data);
        }
        if (completionSession && requestedPage !== "overview" && completionSession.id !== requestedId) {
          const popupId = completionSession.id;
          const updated = await api(`/api/auto-run/sessions/${encodeURIComponent(popupId)}`);
          if (active && completionSession?.id === popupId) observeCompletions([updated]);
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
      const session = await api("/api/auto-run/sessions", {method: "POST", body: JSON.stringify({items, name: sessionName.value.trim() || null, usage_guard_enabled: usageEnabled.checked, five_hour_min_remaining: Number(fiveHourMin.value) || 10, weekly_min_remaining: Number(weeklyMin.value) || 10})});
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
      closeWIPreview();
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
      document.querySelector("#page-title").textContent = page === "create" ? "오토런 세션 생성" : page === "detail" ? "오토런 세션 상세" : "Auto-run";
      document.querySelector("#visible-count").classList.toggle("hidden", page !== "overview");
      active = true;
      if (enteringCreate) { selectionSnapshot = null; loadModels(); renderOrder(); }
      if (page === "create") document.querySelector("#dock-summary").textContent = "오토런 세션 생성";
      if (page === "overview") renderedSessions = null;
      clearInterval(poll);
      poll = setInterval(refresh, 1500);
      refresh();
    },
    leave() {
      closeWIPreview();
      active = false;
      interruptionGeneration++;
      interruptionQueue.length = 0;
      if (interruptionDialog.open) interruptionDialog.close();
      if (completionDialog.open) completionDialog.close();
      createLink.classList.add("hidden");
      clearInterval(poll);
    },
  };
})();
