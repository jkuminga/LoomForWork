(() => {
  const form = document.querySelector("#auto-run-form");
  const options = document.querySelector("#auto-run-options");
  const order = document.querySelector("#auto-run-order");
  const list = document.querySelector("#auto-run-sessions");
  const detail = document.querySelector("#auto-run-detail");
  const start = document.querySelector("#auto-run-start");
  const errorMessage = document.querySelector("#auto-run-error");
  const selected = [];
  let sessionId = null;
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

  function renderOrder() {
    order.replaceChildren();
    selected.forEach((entry, index) => {
      const row = node("li", entry.title, order);
      const label = node("label", "모델", row);
      const model = node("input", "", label);
      model.type = "text";
      model.value = entry.model;
      model.placeholder = "예: gpt-6.2-sol";
      model.required = true;
      model.setAttribute("aria-label", `${entry.title} 모델`);
      model.addEventListener("input", () => { entry.model = model.value; });
      for (const [direction, title] of [[-1, "위로"], [1, "아래로"]]) {
        const button = node("button", title, row);
        button.type = "button";
        button.className = "secondary-button";
        button.setAttribute("aria-label", `${entry.title} ${title}`);
        button.disabled = index + direction < 0 || index + direction >= selected.length;
        button.addEventListener("click", () => {
          [selected[index], selected[index + direction]] = [selected[index + direction], selected[index]];
          renderOrder();
        });
      }
    });
    start.disabled = submitting || !selected.length;
  }

  function renderOverview(data) {
    const previousSelectionCount = selected.length;
    const allowed = new Set(data.work_items.filter(item => !item.assigned_session_id && (item.status === "ready" || item.is_draft)).map(item => item.id));
    for (let i = selected.length - 1; i >= 0; i--) {
      if (!allowed.has(selected[i].work_item_id)) selected.splice(i, 1);
    }
    options.replaceChildren();
    if (!data.work_items.length) node("p", "표시할 작업 항목이 없습니다.", options);
    for (const item of data.work_items) {
      const label = node("label", "", options);
      const checkbox = node("input", "", label);
      checkbox.type = "checkbox";
      checkbox.checked = selected.some(entry => entry.work_item_id === item.id);
      checkbox.disabled = !allowed.has(item.id);
      label.append(` ${item.title} · ${item.id}${item.is_draft ? " · Draft" : ""}`);
      if (item.assigned_session_id) node("small", ` · 세션에 배정됨 (${item.assigned_session_id})`, label);
      checkbox.addEventListener("change", () => {
        if (checkbox.checked) selected.push({work_item_id: item.id, title: item.title, model: ""});
        else selected.splice(selected.findIndex(entry => entry.work_item_id === item.id), 1);
        renderOrder();
      });
    }
    if (selected.length !== previousSelectionCount) renderOrder();
    list.replaceChildren();
    if (!data.sessions.length) node("p", "저장된 세션이 없습니다.", list);
    else {
      const label = node("label", "저장된 세션", list);
      const picker = node("select", "", label);
      node("option", "세션 선택", picker).value = "";
      for (const session of data.sessions) {
        node("option", `${labels[session.status] || session.status} · ${session.id}`, picker).value = session.id;
      }
      picker.value = sessionId || "";
      picker.addEventListener("change", () => {
        location.hash = picker.value ? `auto-run/${picker.value}` : "auto-run";
      });
    }
  }

  function renderDetail(session) {
    const previousError = detail.querySelector(".auto-run-error-details");
    const errorWasOpen = previousError?.open && previousError.dataset.reason === session?.pause_reason;
    detail.replaceChildren();
    if (!session) return;
    node("h3", `세션 ${labels[session.status] || session.status}`, detail);
    node("small", session.id, detail);
    const controls = node("div", "", detail);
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
    const current = session.items.find(item => item.work_item_id === session.current_work_item_id);
    if (current && session.status !== "cancelled") node("p", `현재 항목: ${current.title}`, detail);
    const rows = node("ol", "", detail);
    for (const item of session.items) {
      let itemLabel = labels[item.status] || item.status;
      if (session.status === "cancelled" && item.status !== "completed") itemLabel = "종료";
      else if (session.status === "paused" && item.work_item_id === session.current_work_item_id) itemLabel = "일시정지";
      const row = node("li", `${item.title} · ${itemLabel}`, rows);
      node("small", `${item.work_item_id} · ${item.model}`, node("div", "", row));
      if (item.last_run_id) {
        const run = node("div", "", row);
        node("small", `최근 Run ${item.last_run_id} · ${labels[item.last_run_status] || item.last_run_status}`, run);
        if (item.last_run_summary) node("div", item.last_run_summary, run);
      }
    }
  }

  async function controlSession(id, path) {
    if (controlling) return;
    controlling = true;
    controlError = "";
    detail.querySelectorAll("button").forEach(button => { button.disabled = true; });
    try {
      const session = await api(`/api/auto-run/sessions/${encodeURIComponent(id)}/${path}`, {method: "POST"});
      if (sessionId === id) renderDetail(session);
    } catch (error) {
      if (sessionId === id) controlError = error.message;
    } finally {
      controlling = false;
      refresh();
    }
  }

  async function refresh() {
    if (!active || refreshing || submitting || controlling) return;
    refreshing = true;
    const requestedId = sessionId;
    try {
      const [overview, session] = await Promise.all([
        api("/api/auto-run"),
        requestedId ? api(`/api/auto-run/sessions/${encodeURIComponent(requestedId)}`) : null,
      ]);
      if (active && !controlling && requestedId === sessionId) {
        if (!options.contains(document.activeElement)) renderOverview(overview);
        renderDetail(session);
      }
    } catch (error) {
      if (active && requestedId === sessionId) errorMessage.textContent = error.message;
    } finally {
      refreshing = false;
    }
  }

  form.addEventListener("submit", async event => {
    event.preventDefault();
    submitting = true;
    start.disabled = true;
    errorMessage.textContent = "";
    try {
      const items = selected.map(({work_item_id, model}) => ({work_item_id, model: model.trim()}));
      const session = await api("/api/auto-run/sessions", {method: "POST", body: JSON.stringify({items})});
      selected.length = 0;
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
      const nextId = location.hash.split("/")[1] || null;
      if (sessionId !== nextId) { detail.replaceChildren(); controlError = ""; }
      sessionId = nextId;
      active = true;
      clearInterval(poll);
      poll = setInterval(refresh, 1500);
      refresh();
    },
    leave() {
      active = false;
      clearInterval(poll);
    },
  };
})();
