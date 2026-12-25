const bridge = window.AstrBotPluginView || window.AstrBotPluginPage;
const state = {
  data: null,
  busy: false,
  activeTab: "llm",
  dirtyFields: new Set(),
  regexDirty: false,
};
let modalResolver = null;
let toastTimer = null;

const $ = (id) => document.getElementById(id);
const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, (ch) => {
    switch (ch) {
      case "&":
        return "&amp;";
      case "<":
        return "&lt;";
      case ">":
        return "&gt;";
      case '"':
        return "&quot;";
      case "'":
        return "&#39;";
      default:
        return ch;
    }
  });
}

function formatRate(value) {
  const num = Number(value);
  if (!Number.isFinite(num)) return "-";
  return String(Number(num.toFixed(6)));
}

function errMessage(error) {
  if (!error) return "未知错误";
  if (typeof error === "string") return error;
  return error.message || String(error);
}

function assertSuccess(response) {
  if (
    response &&
    (response.ok === false ||
      response.success === false ||
      response.status === "error" ||
      Boolean(response.error))
  ) {
    throw new Error(response.error || response.message || response.detail || "请求失败");
  }
}

function showToast(message, type = "info") {
  const toast = $("toast");
  toast.textContent = message;
  toast.className = `toast ${type}`;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => toast.classList.add("hidden"), type === "error" ? 6000 : 3500);
}

function setBusy(flag) {
  state.busy = flag;
  document.body.classList.toggle("is-busy", flag);
  const refreshBtn = $("refresh-btn");
  if (refreshBtn) refreshBtn.disabled = flag;
}

function extractState(response) {
  const candidates = [response?.state, response?.data?.state, response?.data, response];
  for (const candidate of candidates) {
    if (candidate && candidate.llm && candidate.reply) return candidate;
  }
  return null;
}

function confirmDialog(message, options = {}) {
  const title = options.title || "确认操作";
  const confirmText = options.confirmText || "确认";
  return new Promise((resolve) => {
    $("modal-title").textContent = title;
    $("modal-message").textContent = message;
    $("modal-confirm").textContent = confirmText;
    $("modal").classList.remove("hidden");
    modalResolver = resolve;
    $("modal-confirm").focus();
  });
}

function closeModal(result) {
  $("modal").classList.add("hidden");
  if (modalResolver) {
    const resolve = modalResolver;
    modalResolver = null;
    resolve(result);
  }
}

async function refreshState(initial = false) {
  if (!bridge || state.busy) return;
  setBusy(true);
  try {
    const response = await bridge.apiGet("state");
    assertSuccess(response);
    const next = extractState(response);
    if (!next) throw new Error("后端返回的数据格式不正确");
    state.data = next;
    render();
    $("last-updated").textContent = `已更新 ${new Date().toLocaleTimeString("zh-CN", { hour12: false })}`;
    $("bridge-warning").classList.add("hidden");
  } catch (error) {
    const message = `加载失败：${errMessage(error)}`;
    showToast(message, "error");
    if (initial) {
      const warning = $("bridge-warning");
      warning.textContent = message;
      warning.classList.remove("hidden");
    }
  } finally {
    setBusy(false);
  }
}

async function postAction(action, payload = {}) {
  if (!bridge || state.busy) return false;
  setBusy(true);
  try {
    const response = await bridge.apiPost("action", { action, ...payload });
    assertSuccess(response);
    const next = extractState(response);
    if (next) {
      state.data = next;
      render();
    }
    showToast(response?.message || "操作成功", "success");
    return true;
  } catch (error) {
    showToast(`操作失败：${errMessage(error)}`, "error");
    return false;
  } finally {
    setBusy(false);
  }
}

function render() {
  if (!state.data) return;
  renderStats();
  renderLlm();
  renderReply();
  renderSelf();
  renderRegex();
}

function renderStats() {
  const { llm, reply } = state.data;
  const replyOn = Boolean(reply.plugin_enabled);
  const cards = [
    { label: "LLM 白名单群聊", value: llm.enabled_groups.length, sub: "允许普通 LLM 聊天" },
    { label: "LLM 白名单用户", value: llm.enabled_users.length, sub: "可跨群使用 LLM" },
    { label: "群回复概率", value: reply.group_rates.length, sub: "按群设置" },
    { label: "用户独立概率", value: reply.user_rates.length, sub: "按群 + 用户设置" },
    {
      label: "自助管理白名单",
      value: reply.self_whitelist.length,
      sub: `${reply.self_settings.length} 条个人设置`,
    },
    {
      label: "主动回复",
      value: replyOn ? "已开启" : "已关闭",
      sub: "仅影响自动回复",
      className: replyOn ? "status-on" : "status-off",
    },
  ];
  $("stats-grid").innerHTML = cards
    .map(
      (card) => `
      <div class="stat-card">
        <div class="stat-label">${escapeHtml(card.label)}</div>
        <div class="stat-value ${card.className || ""}">${escapeHtml(card.value)}</div>
        <div class="stat-sub">${escapeHtml(card.sub)}</div>
      </div>`,
    )
    .join("");

  $("count-llm").textContent = String(llm.enabled_groups.length + llm.enabled_users.length);
  $("count-reply").textContent = String(reply.group_rates.length + reply.user_rates.length);
  $("count-self").textContent = String(reply.self_whitelist.length + reply.self_settings.length);
  $("count-regex").textContent = String(reply.regex_commands.length);
}

function setValueIfClean(id, property, value) {
  if (state.dirtyFields.has(id)) return;
  const element = $(id);
  if (element) element[property] = value;
}

function renderLlm() {
  const { llm } = state.data;
  setValueIfClean("allow-command-llm", "checked", Boolean(llm.allow_command_llm));
  setValueIfClean("blocked-reply", "value", llm.blocked_reply || "");

  const groupList = $("group-list");
  if (!llm.enabled_groups.length) {
    groupList.innerHTML = `<div class="empty">尚未添加群聊白名单，所有群的普通 LLM 聊天都会被拦截。</div>`;
  } else {
    groupList.innerHTML = llm.enabled_groups
      .map(
        (groupId) => `
        <div class="item-row">
          <div class="item-main"><span class="mono">${escapeHtml(groupId)}</span></div>
          <button class="btn btn-danger-ghost btn-small" type="button" data-remove-group="${escapeHtml(groupId)}">移除</button>
        </div>`,
      )
      .join("");
  }

  const userList = $("llm-user-list");
  if (!llm.enabled_users.length) {
    userList.innerHTML = `<div class="empty">尚未添加用户 LLM 白名单。</div>`;
  } else {
    userList.innerHTML = llm.enabled_users
      .map(
        (userId) => `
        <div class="item-row">
          <div class="item-main"><span class="mono">${escapeHtml(userId)}</span></div>
          <button class="btn btn-danger-ghost btn-small" type="button" data-remove-llm-user="${escapeHtml(userId)}">移除</button>
        </div>`,
      )
      .join("");
  }
}

function renderReply() {
  const { reply } = state.data;
  setValueIfClean("plugin-enabled", "checked", Boolean(reply.plugin_enabled));
  const rate = Number(reply.self_enable_default_rate);
  setValueIfClean("default-rate-range", "value", String(rate));
  setValueIfClean("default-rate-number", "value", String(rate));

  const groupBody = $("group-rate-list");
  if (!reply.group_rates.length) {
    groupBody.innerHTML = `<tr><td colspan="3"><div class="empty">暂无群回复概率设置</div></td></tr>`;
  } else {
    groupBody.innerHTML = reply.group_rates
      .map(
        ({ group_id: groupId, rate: groupRate }) => `
        <tr data-group="${escapeHtml(groupId)}">
          <td><span class="mono">${escapeHtml(groupId)}</span></td>
          <td><input class="rate-input" type="number" min="0" max="1" step="any" value="${escapeHtml(formatRate(groupRate))}" aria-label="群 ${escapeHtml(groupId)} 的回复概率" /></td>
          <td class="col-actions">
            <div class="row-actions">
              <button class="btn btn-secondary btn-small" type="button" data-save-group-rate>保存</button>
              <button class="btn btn-danger-ghost btn-small" type="button" data-delete-group-rate>移除</button>
            </div>
          </td>
        </tr>`,
      )
      .join("");
  }

  const userBody = $("user-rate-list");
  if (!reply.user_rates.length) {
    userBody.innerHTML = `<tr><td colspan="4"><div class="empty">暂无用户独立回复概率设置</div></td></tr>`;
  } else {
    userBody.innerHTML = reply.user_rates
      .map(
        ({ group_id: groupId, user_id: userId, rate: userRate }) => `
        <tr data-group="${escapeHtml(groupId)}" data-user="${escapeHtml(userId)}">
          <td><span class="mono">${escapeHtml(groupId)}</span></td>
          <td><span class="mono">${escapeHtml(userId)}</span></td>
          <td><input class="rate-input" type="number" min="0" max="1" step="any" value="${escapeHtml(formatRate(userRate))}" aria-label="群 ${escapeHtml(groupId)} 用户 ${escapeHtml(userId)} 的回复概率" /></td>
          <td class="col-actions">
            <div class="row-actions">
              <button class="btn btn-secondary btn-small" type="button" data-save-user-rate>保存</button>
              <button class="btn btn-danger-ghost btn-small" type="button" data-delete-user-rate>移除</button>
            </div>
          </td>
        </tr>`,
      )
      .join("");
  }
}

function renderSelf() {
  const { reply } = state.data;
  const whitelist = $("self-whitelist-list");
  if (!reply.self_whitelist.length) {
    whitelist.innerHTML = `<div class="empty">自助管理白名单为空。</div>`;
  } else {
    whitelist.innerHTML = reply.self_whitelist
      .map(
        (userId) => `
        <div class="item-row">
          <div class="item-main">
            <span class="mono">${escapeHtml(userId)}</span>
            <span class="tag">自助管理</span>
          </div>
          <button class="btn btn-danger-ghost btn-small" type="button" data-remove-self-user="${escapeHtml(userId)}">移除</button>
        </div>`,
      )
      .join("");
  }

  const settingsBody = $("self-settings-list");
  if (!reply.self_settings.length) {
    settingsBody.innerHTML = `<tr><td colspan="6"><div class="empty">暂无用户个人回复设置</div></td></tr>`;
  } else {
    settingsBody.innerHTML = reply.self_settings
      .map(
        (item) => `
        <tr data-group="${escapeHtml(item.group_id)}" data-user="${escapeHtml(item.user_id)}">
          <td><span class="mono">${escapeHtml(item.group_id)}</span></td>
          <td><span class="mono">${escapeHtml(item.user_id)}</span></td>
          <td>${item.enabled ? `<span class="badge badge-on">已开启</span>` : `<span class="badge badge-off">已关闭</span>`}</td>
          <td>${escapeHtml(formatRate(item.rate))}</td>
          <td><span class="badge badge-accent">${escapeHtml(formatRate(item.effective_rate))}</span></td>
          <td class="col-actions">
            <button class="btn btn-danger-ghost btn-small" type="button" data-delete-self-setting>重置</button>
          </td>
        </tr>`,
      )
      .join("");
  }
}

function renderRegex() {
  if (state.regexDirty) return;
  $("regex-input").value = state.data.reply.regex_commands.join("\n");
}

function switchTab(tab) {
  state.activeTab = tab;
  $$(".tab").forEach((button) => {
    const active = button.dataset.tab === tab;
    button.classList.toggle("is-active", active);
    button.setAttribute("aria-selected", active ? "true" : "false");
  });
  $$(".tab-panel").forEach((panel) => {
    panel.classList.toggle("hidden", panel.dataset.panel !== tab);
  });
}

function readRateInput(input) {
  const raw = input.value.trim();
  if (raw === "") {
    showToast("请输入 0 到 1 之间的概率", "error");
    input.focus();
    return null;
  }
  const value = Number(raw);
  if (!Number.isFinite(value) || value < 0 || value > 1) {
    showToast("概率必须在 0 到 1 之间", "error");
    input.focus();
    return null;
  }
  return value;
}

function bindEvents() {
  $("refresh-btn").addEventListener("click", () => refreshState());

  $$(".tab").forEach((button) => {
    button.addEventListener("click", () => switchTab(button.dataset.tab));
  });

  $("allow-command-llm").addEventListener("change", () => state.dirtyFields.add("allow-command-llm"));
  $("blocked-reply").addEventListener("input", () => state.dirtyFields.add("blocked-reply"));
  $("plugin-enabled").addEventListener("change", () => state.dirtyFields.add("plugin-enabled"));

  $("default-rate-range").addEventListener("input", () => {
    state.dirtyFields.add("default-rate-range");
    state.dirtyFields.add("default-rate-number");
    $("default-rate-number").value = $("default-rate-range").value;
  });
  $("default-rate-number").addEventListener("input", () => {
    state.dirtyFields.add("default-rate-range");
    state.dirtyFields.add("default-rate-number");
    const value = Number($("default-rate-number").value);
    if (Number.isFinite(value)) {
      $("default-rate-range").value = String(Math.min(1, Math.max(0, value)));
    }
  });
  $("regex-input").addEventListener("input", () => {
    state.regexDirty = true;
  });

  $("save-llm-config").addEventListener("click", async () => {
    const ok = await postAction("set_llm_config", {
      allow_command_llm: $("allow-command-llm").checked,
      blocked_reply: $("blocked-reply").value,
    });
    if (ok) {
      state.dirtyFields.delete("allow-command-llm");
      state.dirtyFields.delete("blocked-reply");
      render();
    }
  });

  $("save-reply-config").addEventListener("click", async () => {
    const rateInput = $("default-rate-number");
    const rate = readRateInput(rateInput);
    if (rate === null) return;
    const ok = await postAction("set_reply_config", {
      plugin_enabled: $("plugin-enabled").checked,
      self_enable_default_rate: rate,
    });
    if (ok) {
      state.dirtyFields.delete("plugin-enabled");
      state.dirtyFields.delete("default-rate-range");
      state.dirtyFields.delete("default-rate-number");
      render();
    }
  });

  $("save-regex").addEventListener("click", async () => {
    const patterns = $("regex-input")
      .value.split(/\r?\n/)
      .map((line) => line.trim())
      .filter(Boolean);
    const ok = await postAction("set_regex", { patterns });
    if (ok) {
      state.regexDirty = false;
      render();
    }
  });

  $("group-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const input = $("group-id-input");
    const groupId = input.value.trim();
    if (!groupId) {
      showToast("请输入群 ID", "error");
      input.focus();
      return;
    }
    if (await postAction("add_group_llm", { group_id: groupId })) {
      input.value = "";
      input.focus();
    }
  });

  $("llm-user-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const input = $("llm-user-input");
    const userId = input.value.trim();
    if (!userId) {
      showToast("请输入用户 ID", "error");
      input.focus();
      return;
    }
    if (await postAction("add_user_llm", { user_id: userId })) {
      input.value = "";
      input.focus();
    }
  });

  $("group-rate-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const groupInput = $("group-rate-group");
    const rateInput = $("group-rate-value");
    const groupId = groupInput.value.trim();
    if (!groupId) {
      showToast("请输入群 ID", "error");
      groupInput.focus();
      return;
    }
    const rate = readRateInput(rateInput);
    if (rate === null) return;
    if (await postAction("set_group_rate", { group_id: groupId, rate })) {
      groupInput.value = "";
      groupInput.focus();
    }
  });

  $("user-rate-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const groupInput = $("user-rate-group");
    const userInput = $("user-rate-user");
    const rateInput = $("user-rate-value");
    const groupId = groupInput.value.trim();
    const userId = userInput.value.trim();
    if (!groupId || !userId) {
      showToast("请填写群 ID 和用户 ID", "error");
      (groupId ? userInput : groupInput).focus();
      return;
    }
    const rate = readRateInput(rateInput);
    if (rate === null) return;
    if (await postAction("set_user_rate", { group_id: groupId, user_id: userId, rate })) {
      groupInput.value = "";
      userInput.value = "";
      groupInput.focus();
    }
  });

  $("self-user-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const input = $("self-user-input");
    const userId = input.value.trim();
    if (!userId) {
      showToast("请输入用户 ID", "error");
      input.focus();
      return;
    }
    if (await postAction("add_self_whitelist", { user_id: userId })) {
      input.value = "";
      input.focus();
    }
  });

  $("group-list").addEventListener("click", async (event) => {
    const button = event.target.closest("button[data-remove-group]");
    if (!button) return;
    const groupId = button.dataset.removeGroup;
    const ok = await confirmDialog(`确定将群 ${groupId} 移出 LLM 白名单吗？`, {
      title: "移除群白名单",
      confirmText: "移除",
    });
    if (ok) await postAction("remove_group_llm", { group_id: groupId });
  });

  $("llm-user-list").addEventListener("click", async (event) => {
    const button = event.target.closest("button[data-remove-llm-user]");
    if (!button) return;
    const userId = button.dataset.removeLlmUser;
    const ok = await confirmDialog(`确定将用户 ${userId} 移出 LLM 白名单吗？`, {
      title: "移除用户白名单",
      confirmText: "移除",
    });
    if (ok) await postAction("remove_user_llm", { user_id: userId });
  });

  $("self-whitelist-list").addEventListener("click", async (event) => {
    const button = event.target.closest("button[data-remove-self-user]");
    if (!button) return;
    const userId = button.dataset.removeSelfUser;
    const ok = await confirmDialog(
      `确定将用户 ${userId} 移出自助管理白名单吗？该用户已有的个人回复设置不会被清除。`,
      { title: "移除自助白名单", confirmText: "移除" },
    );
    if (ok) await postAction("remove_self_whitelist", { user_id: userId });
  });

  $("group-rate-list").addEventListener("click", async (event) => {
    const row = event.target.closest("tr[data-group]");
    if (!row) return;
    const groupId = row.dataset.group;
    if (event.target.closest("[data-save-group-rate]")) {
      const input = row.querySelector(".rate-input");
      const rate = readRateInput(input);
      if (rate === null) return;
      await postAction("set_group_rate", { group_id: groupId, rate });
    } else if (event.target.closest("[data-delete-group-rate]")) {
      const ok = await confirmDialog(`确定移除群 ${groupId} 的回复概率设置吗？`, {
        title: "移除群回复概率",
        confirmText: "移除",
      });
      if (ok) await postAction("delete_group_rate", { group_id: groupId });
    }
  });

  $("user-rate-list").addEventListener("click", async (event) => {
    const row = event.target.closest("tr[data-group][data-user]");
    if (!row) return;
    const groupId = row.dataset.group;
    const userId = row.dataset.user;
    if (event.target.closest("[data-save-user-rate]")) {
      const input = row.querySelector(".rate-input");
      const rate = readRateInput(input);
      if (rate === null) return;
      await postAction("set_user_rate", { group_id: groupId, user_id: userId, rate });
    } else if (event.target.closest("[data-delete-user-rate]")) {
      const ok = await confirmDialog(
        `确定移除群 ${groupId} 中用户 ${userId} 的回复概率及个人设置吗？`,
        { title: "移除用户回复概率", confirmText: "移除" },
      );
      if (ok) await postAction("delete_user_rate", { group_id: groupId, user_id: userId });
    }
  });

  $("self-settings-list").addEventListener("click", async (event) => {
    const button = event.target.closest("[data-delete-self-setting]");
    if (!button) return;
    const row = button.closest("tr[data-group][data-user]");
    if (!row) return;
    const groupId = row.dataset.group;
    const userId = row.dataset.user;
    const ok = await confirmDialog(
      `确定重置群 ${groupId} 中用户 ${userId} 的个人回复设置吗？重置后将重新继承管理员或群概率。`,
      { title: "重置个人设置", confirmText: "重置" },
    );
    if (ok) await postAction("delete_self_setting", { group_id: groupId, user_id: userId });
  });

  $("modal-cancel").addEventListener("click", () => closeModal(false));
  $("modal-confirm").addEventListener("click", () => closeModal(true));
  $("modal").addEventListener("click", (event) => {
    if (event.target === $("modal")) closeModal(false);
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !$("modal").classList.contains("hidden")) {
      closeModal(false);
    }
  });
}

async function init() {
  bindEvents();
  if (!bridge) {
    $("bridge-warning").classList.remove("hidden");
    return;
  }
  try {
    const context = await bridge.ready();
    if (context?.locale) document.documentElement.lang = context.locale;
  } catch (error) {
    showToast(`页面初始化失败：${errMessage(error)}`, "error");
  }
  await refreshState(true);
}

init();
