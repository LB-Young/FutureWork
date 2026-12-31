/* Live Agent Team client: loads the API, submits messages, handles approvals, and refreshes activity. */
let clientConfig;
let bootstrap;
let agents = [];
let groups = [];
let activity = [];
let pendingApprovals = [];
let approvalRefreshId = 0;

async function refreshApprovals() {
  const id = ++approvalRefreshId;
  try {
    const items = await api('/approvals', { cache: 'no-store' });
    if (id !== approvalRefreshId) return;
    const hasNew = items.some((item) => !pendingApprovals.some((old) => old.id === item.id));
    const changed = JSON.stringify(items) !== JSON.stringify(pendingApprovals);
    pendingApprovals = items;
    if (changed) {
      updateStatuses();
      if (!approvalOnly) renderActivity();
    }
    if (hasNew && !approvalOnly) showToast('有新审批请求，请查看「待我审批」');
    if (approvalOnly && (changed || !$('#activityList').querySelector('[data-review]'))) renderActivity();
    updateApprovalBadge();
  } catch (error) {
    if (id === approvalRefreshId && approvalOnly) {
      $('#activityList').innerHTML = '<div class="empty-state">审批列表加载失败，正在重试…</div>';
    }
  }
}

function updateApprovalBadge() {
  const badge = $('#approvalFilter .approval-badge');
  badge.classList.toggle('pending', pendingApprovals.length > 0);
  badge.textContent = pendingApprovals.length;
}

function renderApproval(item) {
  const source = itemById(item.conversation_id)?.name ||
    (item.conversation_id === 'assistant' ? bootstrap?.ui.assistant_name : item.conversation_id);
  return `<article class="activity-card review-card" data-review="${escapeHtml(item.id)}">
    <div class="card-top"><strong>${escapeHtml(source)}</strong><span class="card-time">等待审批</span></div>
    <div class="review-description">${escapeHtml(item.description)}</div>
    <div class="review-actions"><button class="primary-button" data-decision="approve">批准</button>
    <button class="quiet-button" data-decision="reject">拒绝</button>
    <button class="quiet-button" data-activity="${escapeHtml(item.conversation_id)}">查看对话</button></div>
  </article>`;
}
let messages = [];
const pendingMessages = new Map();
const drafts = new Map();
const historyViews = new Map();
const compacting = new Set();
const currentView = () => historyViews.get(selected) || 'latest';
let historyRequest = 0;
let selected = 'assistant';
let railView = 'assistant';
let expanded = false;
let approvalOnly = false;
let settingsAgent = null;
let modelCatalog = null;
let eventSource;
let lastSequence = 0;
let refreshTimer;
let reconnectTimer;
let toastTimer;
let composingMessage = false;
let lastCompositionEnd = -Infinity;
const $ = (selector) => document.querySelector(selector);
const escapeHtml = (value) => String(value ?? '').replace(/[&<>"']/g, (character) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[character]));
const renderMessageText = (value) => window.FutureWorkMessages.render(value);
const itemById = (id) => [...agents, ...groups].find((item) => item.id === id);
const avatar = (item, className = '') => `<span class="avatar ${className}" style="background:${item.color};color:${item.ink}">${escapeHtml(item.icon)}</span>`;

let running = new Set();
let progress = [];
const taskLabels = { running: '执行中', completed: '已完成', failed: '执行失败', cancelled: '已取消' };

function renderProgress() {
  const node = $('#executionProgress');
  const lines = progress.filter(p => p.agent_id === selected || selected === 'assistant').map(p => {
    const name = p.agent_id === 'assistant' ? bootstrap.ui.assistant_name : itemById(p.agent_id)?.name || p.agent_id;
    const limit = p.timeout_seconds ? ` / ${p.timeout_seconds} 秒` : '';
    const output = p.output_bytes == null ? '' : ` · 已接收 ${p.output_bytes} 字节`;
    return `${name} · ${p.stage} · 已用 ${p.elapsed_seconds} 秒${limit}${output}`;
  });
  node.hidden = !lines.length;
  node.textContent = lines.join('\n');
}
let groupSpeakers = {};
let lastSpeaker = null;

function updateGroupSpeaker() {
  const node = $('#chatTitle .group-speaker');
  if (!node) {
    lastSpeaker = null;
    return;
  }
  const names = running.has(selected) ? groupSpeakers[selected] : null;
  const label = Array.isArray(names) ? names.join('、') : '';
  if (node.textContent !== label) {
    node.textContent = label;
    node.title = label;
    node.getAnimations().forEach(animation => animation.cancel());
    if (label && runState(selected) === 'running' &&
        (lastSpeaker?.id !== selected || lastSpeaker.label !== label) &&
        !matchMedia('(prefers-reduced-motion: reduce)').matches) {
      node.animate([
        { backgroundColor: '#86e6ca', boxShadow: '0 0 0 3px #44c9a43d' },
        { backgroundColor: '#e0f8ef', boxShadow: '0 0 0 0 transparent' }
      ], { duration: 850, easing: 'ease-out' });
    }
  }
  lastSpeaker = label ? { id: selected, label } : null;
}
let activityKnown = false;
let snapshotRequest = 0;
const sending = new Map();
const stateNames = { idle: '空闲', sending: '发送中', running: '执行中', waiting: '待审批', unknown: '同步中' };

function runState(id) {
  if (pendingApprovals.some((a) => a.conversation_id === id ||
      (a.agent_id === id && ['tool_call', 'external_operation', 'tool_budget'].includes(a.proposal?.kind)))) return 'waiting';
  if (running.has(id)) return 'running';
  if ([...sending.values()].includes(id)) return 'sending';
  return activityKnown ? 'idle' : 'unknown';
}

function statusLabel(id) {
  const state = runState(id);
  return `<span class="run-state" data-run="${escapeHtml(id)}" data-state="${state}">${stateNames[state]}</span>`;
}

function updateStatuses() {
  if (!bootstrap) return;
  renderProgress();
  updateCompactButton();
  document.querySelectorAll('[data-run]').forEach((node) => {
    const state = runState(node.dataset.run);
    if (node.dataset.state !== state) {
      node.dataset.state = state;
      node.textContent = stateNames[state];
    }
  });
  updateGroupSpeaker();
  const ids = ['assistant', ...agents.map(a => a.id), ...groups.map(g => g.id)];
  const states = ids.map(runState);
  const busy = states.filter(s => s === 'running' || s === 'sending').length;
  const waiting = states.filter(s => s === 'waiting').length;
  $('#teamState').textContent = busy ? '团队工作中' : waiting ? '等待审批' : activityKnown ? '团队空闲' : '同步中';
  $('#teamCount').textContent = `${busy} 个执行中 · ${waiting} 个待审批`;
  for (const [button, list] of [['#homeButton', ['assistant']], ['#railAgents', agents.map(a => a.id)], ['#railGroups', groups.map(g => g.id)]]) {
    const states = list.map(runState);
    $(button).dataset.busy = states.includes('waiting') ? 'waiting' : states.some(s => ['sending','running'].includes(s)) ? 'running' : '';
  }
}

function applySnapshot(ids) {
  ++snapshotRequest;
  running = new Set(ids);
  activityKnown = true;
  for (const [key, id] of sending) if (running.has(id)) sending.delete(key);
  updateStatuses();
  if (bootstrap && !approvalOnly) renderActivity();
}

async function syncActivity() {
  const request = ++snapshotRequest;
  try {
    const ids = await api('/activity', { cache: 'no-store' });
    if (request === snapshotRequest) applySnapshot(ids);
  } catch {
    if (request !== snapshotRequest) return;
    activityKnown = false;
    running.clear();
    updateStatuses();
  }
}

async function api(path, options = {}) {
  const response = await fetch(`${clientConfig.apiBase}${path}`, {
    ...options,
    headers: { 'Content-Type': 'application/json', ...options.headers }
  });
  if (!response.ok) {
    let detail = `请求失败 (${response.status})`;
    try { detail = (await response.json()).detail || detail; } catch { /* use status */ }
    throw new Error(detail);
  }
  return response.json();
}

function showToast(message) {
  clearTimeout(toastTimer);
  $('#toast').textContent = message;
  $('#toast').classList.add('show');
  toastTimer = setTimeout(() => $('#toast').classList.remove('show'), clientConfig.toastDurationMs);
}

function formatTime(value) {
  if (!value) return '';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? '' : date.toLocaleString('zh-CN', { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit' });
}

async function refresh({ includeMessages = true } = {}) {
  const view = expanded ? 'all' : 'recent';
  const requestedConversation = selected;
  const requestId = includeMessages ? ++historyRequest : null;
  const requests = [api('/bootstrap'), api(`/inbox?view=${view}`)];
  if (includeMessages) requests.push(api(`/conversations/${encodeURIComponent(selected)}/messages?view=${currentView()}`));
  const results = await Promise.all(requests);
  if (includeMessages && (requestId !== historyRequest || requestedConversation !== selected)) return;
  bootstrap = results[0];
  agents = bootstrap.agents;
  groups = bootstrap.groups;
  activity = results[1];
  if (includeMessages) {
    const saved = results[2];
    for (const item of saved) {
      if (item.client_message_id) pendingMessages.delete(item.client_message_id);
    }
    const pending = [...pendingMessages.values()]
      .filter((message) => message.conversation_id === requestedConversation
        && !saved.some((item) => item.client_message_id === message.client_message_id));
    messages = [...saved, ...pending];
  }
  renderContacts(); renderChat(); renderActivity();
  const latest = includeMessages ? messages.findLast(item => item.sender_kind !== 'compaction') : null;
  if (latest && requestedConversation !== 'assistant' && latest.from !== 'me') {
    await api(`/conversations/${encodeURIComponent(requestedConversation)}/read`, {
      method: 'POST', body: JSON.stringify({ message_id: latest.id })
    });
    const entry = activity.find((item) => item.id === requestedConversation);
    if (entry) { entry.unread = false; renderActivity(); }
  }
}

function renderContacts() {
  $('#agentCount').textContent = String(agents.length + 1).padStart(2, '0');
  $('#groupsToggle em').textContent = String(groups.length).padStart(2, '0');
  updateStatuses();
  const assistantRow = `<button class="contact-row assistant-contact ${selected === 'assistant' ? 'selected' : ''}" data-contact="assistant"><span class="avatar assistant-avatar">✦</span><span class="contact-copy"><strong>${escapeHtml(bootstrap.ui.assistant_name)}</strong><small>${escapeHtml(bootstrap.ui.assistant_role)}</small></span>${statusLabel('assistant')}</button>`;
  $('#agentList').innerHTML = assistantRow + agents.map((agent) => `<button class="contact-row ${selected === agent.id ? 'selected' : ''}" data-contact="${agent.id}">${avatar(agent)}<span class="contact-copy"><strong>${escapeHtml(agent.name)}</strong><small>${escapeHtml(agent.role)}</small></span>${statusLabel(agent.id)}</button>`).join('');
  $('#groupList').innerHTML = groups.map((group) => `<button class="contact-row ${selected === group.id ? 'selected' : ''}" data-contact="${group.id}">${avatar(group)}<span class="contact-copy"><strong>${escapeHtml(group.name)}</strong><small>${escapeHtml(group.role)}</small></span>${statusLabel(group.id)}</button>`).join('');
  document.querySelectorAll('[data-contact]').forEach((button) => button.addEventListener('click', () => selectConversation(button.dataset.contact)));
}

function renderSummary(message) {
  const actor = message.actor_id === 'assistant' ? bootstrap.ui.assistant_name :
    itemById(message.actor_id)?.name || message.actor_id;
  return `<section class="history-summary">
    <div class="summary-meta"><strong>上下文压缩 · 第 ${escapeHtml(message.stage)} 次</strong>
    <span>${escapeHtml(actor)} · ${formatTime(message.created_at)}</span></div>
    <div class="message-content">${renderMessageText(message.text || '本次压缩未保留摘要正文')}</div>
  </section>`;
}

function updateCompactButton() {
  const button = $('#compactContext');
  const busy = compacting.has(selected);
  const blocked = running.has(selected) || [...sending.values()].includes(selected);
  const native = agents.some(a => a.id === selected && a.execution_kind === 'native');
  const model = native ? '当前好友的模型' : bootstrap.ui.assistant_name + "的模型";
  button.disabled = busy || blocked;
  button.setAttribute('aria-busy', String(busy));
  button.querySelector('span').textContent = busy ? '压缩中…' : '压缩上下文';
  button.title = busy ? '正在生成会话摘要' : blocked ? '任务结束后可压缩' :
    `使用${model}合并上次摘要和新增消息，保留全部原文`;
}

$('#compactContext').addEventListener('click', async () => {
  const id = selected;
  if (compacting.has(id)) return;
  const name = itemById(id)?.name || bootstrap.ui.assistant_name;
  compacting.add(id);
  updateCompactButton();
  try {
    const result = await api(`/conversations/${encodeURIComponent(id)}/compact`, { method: 'POST' });
    if (result.status === 'unchanged') return showToast(`${name}没有需要压缩的新消息`);
    historyViews.set(id, 'latest');
    if (selected === id) {
      try { await refresh(); }
      catch { return showToast('摘要已保存，请刷新页面查看'); }
    }
    showToast(`${name}已压缩 ${result.count} 条消息，原文已保留`);
  } catch (error) {
    showToast(error.message);
  } finally {
    compacting.delete(id);
    updateCompactButton();
    void syncActivity();
  }
});

function renderChat() {
  updateCompactButton();
  const assistant = selected === 'assistant';
  const item = itemById(selected);
  if (!assistant && !item) { selected = 'assistant'; return renderChat(); }
  $('#chatAvatar').outerHTML = assistant ? '<div class="avatar assistant-avatar" id="chatAvatar">✦</div>' : `<div class="avatar" id="chatAvatar" style="background:${item.color};color:${item.ink}">${escapeHtml(item.icon)}</div>`;
  const home = $('#homeButton');
  home.querySelector('.rail-label').textContent = bootstrap.ui.assistant_name;
  home.setAttribute('aria-label', bootstrap.ui.assistant_name + '对话');
  home.title = '打开' + bootstrap.ui.assistant_name + '对话';
  $('#chatTitle').innerHTML = assistant ? `${escapeHtml(bootstrap.ui.assistant_name)} <span class="assistant-label">${escapeHtml(bootstrap.ui.assistant_role)}</span>` : `${escapeHtml(item.name)} <span class="assistant-label">${agents.includes(item) ? 'Agent 好友' : '协作群聊'}</span>`;
  $('#chatTitle').insertAdjacentHTML('beforeend', statusLabel(selected));
  const more = $('#chatMore');
  more.title = groups.includes(item) ? '群聊设置' : '查看模型模式';
  more.setAttribute('aria-label', more.title);
  more.classList.toggle('group-settings', groups.includes(item));
  const status = $('#chatTitle [data-run]');
  status.setAttribute('role', 'status');
  if (groups.includes(item)) {
    status.insertAdjacentHTML('afterend', '<span class="group-speaker" role="status"></span>');
    updateGroupSpeaker();
  }
  $('#chatSubtitle').textContent = `${assistant ? '在线 · 随时为你协调团队' : item.role}`;
  $('#agentSettings').hidden = !assistant && !agents.includes(item);
  $('#messageInput').placeholder = assistant ? `给${bootstrap.ui.assistant_name}发消息，或安排一个任务…` : `给${item.name}发消息…`;
  $('#suggestions').hidden = !assistant || messages.length > 0;
  $('#suggestions').innerHTML = bootstrap.ui.suggestions.map((prompt) => `<button data-prompt="${escapeHtml(prompt)}">${escapeHtml(prompt)}</button>`).join('');
  document.querySelectorAll('[data-prompt]').forEach((button) => button.addEventListener('click', () => { $('#messageInput').value = button.dataset.prompt; $('#messageForm').requestSubmit(); }));
  const mode = currentView();
  document.querySelectorAll('[data-history]').forEach(button => {
    button.setAttribute('aria-pressed', String(button.dataset.history === mode));
  });
  const hasSummary = messages.some(message => message.sender_kind === 'compaction');
  const marker = mode === 'all' ? '全部原始消息' : hasSummary ? '对话记录' : '暂无压缩摘要 · 已显示全部消息';
  const welcome = assistant && !messages.length
    ? `<div class="welcome"><img src="futurework.svg" width="68" height="68" alt="FutureWork"><h1>你好，我是${escapeHtml(bootstrap.ui.assistant_name)}</h1><p>说说今天想做什么，我来协调团队。</p></div>`
    : `<div class="day-marker">${marker}</div>`;
  const body = $('#chatBody');
  const latestReply = messages.findLast(message => message.sender_kind === 'agent');
  const lastId = messages.at(-1)?.id || '';
  const keepPosition = body.dataset.conversation === selected && body.dataset.lastId === lastId && body.dataset.view === mode;
  const previousTop = body.scrollTop;
  body.dataset.conversation = selected;
  body.dataset.lastId = lastId;
  body.dataset.view = mode;
  body.innerHTML = welcome + messages.map((message) => {
    if (message.sender_kind === 'compaction') return renderSummary(message);
    const own = message.from === 'me';
    const speakerAgent = agents.find((agent) => agent.name === message.speaker);
    const face = assistant || message.speaker === bootstrap.ui.assistant_name
      ? '<div class="avatar assistant-avatar">✦</div>' : avatar(speakerAgent || item);
    const approvalCard = message.approval ? `<div class="task-card"><span class="task-card-label">待我审批</span><h4>${escapeHtml(message.approval_description)}</h4><button class="approve-action" data-approval="${message.approval_id}" data-decision="approve">批准</button><button class="approve-action" data-approval="${message.approval_id}" data-decision="reject" style="margin-left:15px;color:#a08373">拒绝</button></div>` : '';
    const cancel = message.task_status === 'running' ? `<button class="task-cancel" data-task="${escapeHtml(message.task_id)}">终止任务</button>` : '';
    const taskCard = message.task_id && !own ? `<div class="task-card task-info"><span class="task-card-label" data-status="${escapeHtml(message.task_status || '')}">${taskLabels[message.task_status] || '任务已记录'}</span><button class="task-action" data-task="${escapeHtml(message.task_id)}">查看任务分派</button>${cancel}</div>` : '';
    const deliveryCard = message.deliveryError ? `<div class="delivery-error">发送状态尚未确认 <button class="retry-message" data-message="${escapeHtml(message.client_message_id)}">用同一消息 ID 重试</button></div>` : '';
    return `<div class="message-row ${own ? 'mine' : message === latestReply ? 'latest-reply' : ''}">${own ? '' : face}<div><div class="message-meta">${escapeHtml(message.speaker)} · ${formatTime(message.created_at)}</div><div class="bubble"><div class="message-content">${renderMessageText(message.text)}</div>${approvalCard}${taskCard}${deliveryCard}</div></div></div>`;
  }).join('');
  document.querySelectorAll('.approve-action').forEach((button) => button.addEventListener('click', () => decideApproval(button.dataset.approval, button.dataset.decision)));
  document.querySelectorAll('.task-action').forEach((button) => button.addEventListener('click', () => viewTask(button.dataset.task)));
  document.querySelectorAll('.task-cancel').forEach((button) => button.addEventListener('click', () => cancelTask(button.dataset.task)));
  document.querySelectorAll('.retry-message').forEach((button) => button.addEventListener('click', () => {
    const message = pendingMessages.get(button.dataset.message);
    if (message) void deliverMessage(message);
  }));
  const lastReply = body.querySelector('.latest-reply:last-child');
  if (keepPosition) body.scrollTo({ top: previousTop, behavior: 'instant' });
  else if (lastReply && lastReply.offsetHeight > body.clientHeight) {
    // Start long replies at their first line, without moving the outer page.
    const top = body.scrollTop + lastReply.getBoundingClientRect().top - body.getBoundingClientRect().top - 12;
    body.scrollTo({ top, behavior: 'instant' });
  } else body.scrollTop = body.scrollHeight;
}

function renderActivity() {
  const rows = [...activity];
  for (const id of new Set([...running, ...sending.values(), ...pendingApprovals.map(a => a.conversation_id)])) {
    if (rows.some(row => row.id === id) || (id !== 'assistant' && !itemById(id))) continue;
    rows.unshift({ id, kind: groups.some(g => g.id === id) ? 'group' : 'agent', text: '' });
  }
  $('#activityTitle').innerHTML = `${approvalOnly ? '待我审批' : '最近动态'} <span class="activity-count" id="activityCount">${String(approvalOnly ? pendingApprovals.length : rows.length).padStart(2, '0')}</span>`;
  $('#activityUpdated').textContent = '更新于 ' + new Date().toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' });
  if (approvalOnly) {
    $('#activityList').innerHTML = pendingApprovals.map(renderApproval).join('') ||
      '<div class="empty-state">没有待审批事项</div>';
    document.querySelectorAll('[data-review] [data-decision]').forEach((button) => {
      button.onclick = () => decideApproval(button.closest('[data-review]').dataset.review, button.dataset.decision);
    });
  } else $('#activityList').innerHTML = rows.length ? rows.map((entry) => {
    const item = entry.id === 'assistant' ? { ...bootstrap.ui, name: bootstrap.ui.assistant_name,
      role: bootstrap.ui.assistant_role, icon: '✦', color: '#dcf6ee', ink: '#097965' } : itemById(entry.id);
    if (!item) return '';
    return `<button class="activity-card" data-activity="${entry.id}"><div class="card-top">${avatar(item)}<span class="card-title"><strong>${escapeHtml(item.name)}${entry.unread ? '<span class="unread-dot"></span>' : ''}</strong><small>${entry.kind === 'group' ? '协作群聊' : escapeHtml(item.role)}</small></span><span class="card-time">${formatTime(entry.time)}</span></div><p>${escapeHtml(window.FutureWorkMessages.preview(entry.text))}</p><div class="card-footer">${statusLabel(entry.id)}<span>${entry.unread ? '有新消息' : entry.kind === 'group' ? '协作群聊' : entry.id === 'assistant' ? '个人助理' : 'Agent 好友'}</span></div></button>`;
  }).join('') : `<div class="empty-state">暂无对话</div>`;
  document.querySelectorAll('[data-activity]').forEach((button) => button.addEventListener('click', () => selectConversation(button.dataset.activity)));
  $('#allFilter').classList.toggle('active', !approvalOnly);
  $('#approvalFilter').classList.toggle('active', approvalOnly);
  $('#workspace').classList.toggle('approvals', approvalOnly);
  updateApprovalBadge();
}

async function selectConversation(id) {
  if (id === selected) return;
  drafts.set(selected, $('#messageInput').value);
  selected = id;
  $('#messageInput').value = drafts.get(id) || '';
  $('#sidebar').classList.remove('mobile-open');
  if (window.matchMedia('(max-width:760px)').matches) $('#sidebar').classList.add('collapsed');
  updateRailSelection();
  try {
    await refresh();
  } catch (error) { showToast(error.message); }
}

async function deliverMessage(message) {
  if (message.sending) return;
  message.sending = true;
  sending.set(message.client_message_id, message.conversation_id);
  updateStatuses();
  if (!approvalOnly) renderActivity();
  message.deliveryError = false;
  if (selected === message.conversation_id) renderChat();
  try {
    await api(`/conversations/${encodeURIComponent(message.conversation_id)}/messages`, {
      method: 'POST', body: JSON.stringify({ client_message_id: message.client_message_id, body: message.text })
    });
  } catch (error) {
    // A long running task may outlive its HTTP response. Check the saved message
    // before reporting failure; never put an accepted message back in the composer.
    let saved = !pendingMessages.has(message.client_message_id);
    if (!saved) {
      try {
        const history = await api(`/conversations/${encodeURIComponent(message.conversation_id)}/messages`);
        saved = history.some((item) => item.client_message_id === message.client_message_id);
      } catch { /* keep the message visible until delivery can be checked */ }
    }
    if (!saved) {
      message.deliveryError = true;
      showToast(`发送状态未确认：${error.message}。可在消息旁重试。`);
    }
  } finally {
    message.sending = false;
    sending.delete(message.client_message_id);
    updateStatuses();
    void syncActivity();
    if (selected === message.conversation_id) {
      try { await refresh(); } catch (error) { showToast(error.message); }
    }
  }
}

function sendMessage(event) {
  event.preventDefault();
  const field = $('#messageInput');
  const text = field.value.trim();
  if (!text) return;
  const clientMessageId = crypto.randomUUID();
  const optimistic = { id: clientMessageId, client_message_id: clientMessageId,
    conversation_id: selected, from: 'me', speaker: '你', text, created_at: new Date().toISOString() };
  field.value = '';
  drafts.delete(selected);
  pendingMessages.set(clientMessageId, optimistic);
  messages.push(optimistic);
  renderChat();
  void deliverMessage(optimistic);
}

function closeOverlays() {
  $('#settingsDrawer').classList.remove('open');
  $('#settingsDrawer').setAttribute('aria-hidden', 'true');
  $('#createModal').hidden = true;
  $('#groupModal').hidden = true;
  $('#overlay').hidden = true;
}

function showSettingsModule(module) {
  if (module === 'defaults') {
    renderDefaults();
    showDiscovery(modelCatalog.discovery || bootstrap.local_model_discovery);
  }
  document.querySelectorAll('[data-settings-panel]').forEach((panel) => {
    panel.hidden = panel.dataset.settingsPanel !== module;
  });
  document.querySelectorAll('[data-settings-module]').forEach((button) => {
    const active = button.dataset.settingsModule === module;
    button.classList.toggle('active', active);
    button.setAttribute('aria-current', active ? 'page' : 'false');
  });
  $('#settingsDefaultModel').textContent = modelCatalog?.default_model || '—';
  $('#settingsTeamSummary').textContent = `${agents.length + 1} 位好友 · ${groups.length} 个群聊`;
  $('#settingsPage .settings-scroll').scrollTop = 0;
}

function closeSettingsPage() {
  $('#settingsPage').hidden = true;
  document.body.classList.remove('settings-open');
  updateRailSelection();
}

function updateRailSelection() {
  const sidebarOpen = !$('#sidebar').classList.contains('collapsed');
  $('#sidebar').inert = !sidebarOpen;
  $('#sidebar').setAttribute('aria-hidden', sidebarOpen ? 'false' : 'true');
  for (const [id, view] of [['homeButton', 'assistant'], ['railAgents', 'agents'], ['railGroups', 'groups']]) {
    const active = $('#settingsPage').hidden && (view === 'assistant'
      ? !sidebarOpen && selected === 'assistant' : sidebarOpen && railView === view);
    $(`#${id}`).classList.toggle('active', active);
    $(`#${id}`).setAttribute('aria-current', active ? 'page' : 'false');
    if (view !== 'assistant') $(`#${id}`).setAttribute('aria-expanded', String(sidebarOpen && railView === view));
  }
  const settingsActive = !$('#settingsPage').hidden;
  $('#settingsButton').classList.toggle('active', settingsActive);
  $('#settingsButton').setAttribute('aria-current', settingsActive ? 'page' : 'false');
}

function activateRailView(view) {
  railView = view;
  const sidebar = $('#sidebar');
  sidebar.dataset.view = view;
  if (view === 'assistant') {
    sidebar.classList.add('collapsed');
    sidebar.classList.remove('mobile-open');
  } else {
    sidebar.classList.remove('collapsed');
    sidebar.classList.add('mobile-open');
  }
  $('#sidebarTitle').textContent = { assistant: '我的团队', agents: 'Agent 好友', groups: '协作群聊' }[view];
  $('#searchButton span').textContent = { assistant: '搜索 Agent 或群聊', agents: '搜索 Agent 好友', groups: '搜索协作群聊' }[view];
  $('#searchButton').setAttribute('aria-label', $('#searchButton span').textContent);
  if (view !== 'groups') {
    $('#agentsToggle').setAttribute('aria-expanded', 'true');
    $('#agentList').classList.remove('collapsed');
  }
  if (view !== 'agents') {
    $('#groupsToggle').setAttribute('aria-expanded', 'true');
    $('#groupList').classList.remove('collapsed');
  }
  $('#sidebar .sidebar-scroll').scrollTop = 0;
  updateRailSelection();
}

function toggleRailSection(view) {
  const fromSettings = !$('#settingsPage').hidden;
  closeSettingsPage();
  if (!fromSettings && railView === view && !$('#sidebar').classList.contains('collapsed')) {
    $('#sidebar').classList.add('collapsed');
    $('#sidebar').classList.remove('mobile-open');
    updateRailSelection();
  } else {
    activateRailView(view);
  }
}

function renderModelManager(providerId = '', modelAlias = '') {
  const providers = modelCatalog.providers;
  const models = modelCatalog.models;
  $('#providerChoice').innerHTML = '<option value="">＋ 新建平台</option>' + providers.map((item) => `<option value="${escapeHtml(item.id)}">${escapeHtml(item.id)}</option>`).join('');
  $('#providerChoice').value = providerId;
  $('#modelChoice').innerHTML = '<option value="">＋ 新建模型</option>' + models.map((item) => `<option value="${escapeHtml(item.alias)}">${escapeHtml(bootstrap?.model_labels?.[item.alias] || item.remote_id)} (${escapeHtml(item.alias)})</option>`).join('');
  $('#modelChoice').value = modelAlias;
  $('#modelProvider').innerHTML = providers.map((item) => `<option value="${escapeHtml(item.id)}">${escapeHtml(item.id)}</option>`).join('');
  fillProviderForm();
  fillModelForm();
}

function fillProviderForm() {
  const item = modelCatalog.providers.find((entry) => entry.id === $('#providerChoice').value);
  const dependentModels = item ? modelCatalog.models.filter((model) => model.provider === item.id) : [];
  $('#providerId').value = item?.id || '';
  $('#providerId').readOnly = Boolean(item);
  $('#providerAdapter').value = item?.adapter ?? 'openai_chat';
  const fileManaged = item?.adapter === 'http_provider';
  $('#providerAdapter').disabled = fileManaged;
  $('#providerUrl').readOnly = fileManaged;
  $('#providerKey').disabled = fileManaged;
  $('#saveProvider').disabled = fileManaged;
  $('#providerUrl').value = item?.base_url || '';
  $('#providerKey').value = '';
  $('#providerKeyStatus').textContent = item ? (item.has_key ? '密钥已配置。留空可保持原值。' : item.allow_no_key ? '本地服务无需密钥。' : '尚未配置密钥。') : '新建云平台时填写密钥；本地服务可留空。';
  if (fileManaged) $('#providerKeyStatus').textContent = '公司 HTTP 代理请在 models.toml 和 .env 中维护。';
  $('#deleteProvider').disabled = !item || dependentModels.length > 0;
  $('#deleteProvider').title = dependentModels.length ? `请先删除或迁移 ${dependentModels.length} 个模型` : '';
  $('#providerDeleteStatus').textContent = dependentModels.length
    ? `该平台下还有 ${dependentModels.length} 个模型，删除或迁移后才能删除平台。` : '删除平台不会清除 .env 中已有的密钥。';
}

function updateModelFields() {
  const decision = $('#modelType').value === 'decision';
  $('#modelOutput').disabled = $('#modelTools').disabled = decision;
  $('#modelContext').placeholder = decision ? '32768' : '';
}
$('#modelType').addEventListener('change', updateModelFields);
$('#modelProvider').addEventListener('change', () => {
  if (modelCatalog.providers.find(p => p.id === $('#modelProvider').value)?.adapter === 'systemone') {
    $('#modelType').value = 'decision';
    updateModelFields();
  }
});

function fillModelForm() {
  const item = modelCatalog.models.find((entry) => entry.alias === $('#modelChoice').value);
  $('#modelAlias').value = item?.alias || '';
  $('#modelAlias').readOnly = Boolean(item);
  $('#modelProvider').value = item?.provider || $('#providerChoice').value || modelCatalog.providers[0]?.id || '';
  $('#modelRemoteId').value = item?.remote_id || '';
  $('#modelContext').value = item?.context_window ?? '';
  const defaultOutput = modelCatalog.default_output_tokens ?? 8192;
  const configuredOutput = item && 'configured_output_tokens' in item
    ? item.configured_output_tokens : item?.max_output_tokens;
  $('#modelOutput').value = configuredOutput ?? defaultOutput;
  $('#modelOutputHint').textContent = configuredOutput == null && Number.isInteger(item?.max_output_tokens) && item.max_output_tokens < defaultOutput
    ? `默认 ${defaultOutput} tokens，受上下文长度限制，当前实际使用 ${item.max_output_tokens} tokens。` : '';
  const decisionProvider = modelCatalog.providers.find(p => p.id === $('#modelProvider').value)?.adapter === 'systemone';
  $('#modelType').value = item?.model_type || (decisionProvider ? 'decision' : 'text');
  $('#modelTools').checked = item?.supports_tools ?? true;
  updateModelFields();

  const usedBy = item?.used_by || [];
  $('#deleteModel').disabled = !item || usedBy.length > 0;
  $('#deleteModel').title = usedBy.length ? `正在使用：${usedBy.join('、')}` : '';
  $('#modelDeleteStatus').textContent = usedBy.length
    ? `正在使用：${usedBy.join('、')}。请先更换模型，之后才能删除。` : '当前模型没有被使用，可以删除。';
}

const abilityDefaults = [
  ['language', '语言对话', '新建好友时预选，保留已有成员的配置', ['text', 'vision']],
  ['decision', '决策模型', 'Swarm 成员排序 · System One', ['decision']],
  ['image_understanding', '视觉理解', '分析图片和截图', ['vision']],
  ['video_understanding', '视频理解', '分析视频抽取的画面', ['vision']],
  ['image_generation', '图片生成', '根据描述生成图片', ['image_generation']],
  ['image_edit', '图片编辑', '根据要求修改原图', ['image_edit']],
  ['video_generation', '视频生成', '根据描述生成视频', ['video_generation']],
];

function showDiscovery(status) {
  $('#scanStatus').textContent = Object.entries(status).map(([name, value]) =>
    (modelCatalog?.discovery_labels?.[name] || name) + ' · ' + value).join('　');
}

function renderDefaults() {
  const root = $('#abilityDefaults');
  root.replaceChildren();
  for (const [kind, title, description, types] of abilityDefaults) {
    const row = document.createElement('div');
    row.className = 'ability-row';
    row.innerHTML = `<div><label for="default-${kind}">${title}</label><small>${description}</small></div>
      <select id="default-${kind}"></select><button class="quiet-button" type="button" aria-label="保存${title}">保存</button>`;
    const select = row.querySelector('select');
    const button = row.querySelector('button');
    const models = modelCatalog.models.filter(m => types.includes(m.model_type));
    let current = modelCatalog.defaults[kind];
    if (kind === 'video_understanding') select.add(new Option('跟随视觉理解', ''));
    if (kind === 'decision' && !current) {
      const legacy = modelCatalog.jev;
      const match = models.find(m => m.remote_id === legacy.model &&
        modelCatalog.providers.some(p => p.id === m.provider && p.base_url.replace(/\/$/, '') + '/systemone' === legacy.url));
      if (match && !modelCatalog.embedding_active) current = match.alias;
      else select.add(new Option(modelCatalog.embedding_active ? '当前使用向量排序' : '当前配置 · ' + legacy.model, ''));
    }
    for (const m of models) {
      const provider = modelCatalog.discovery_labels?.[m.provider.split('_discovered_')[0]] || m.provider;
      select.add(new Option(provider + ' · ' + m.remote_id + (m.alias.includes('_auto_') ? '' : ' (' + m.alias + ')'), m.alias));
    }
    if (current && !models.some(m => m.alias === current)) select.add(new Option('不可用 · ' + current, current));
    select.value = current;
    button.disabled = !(kind === 'decision' && current && !modelCatalog.defaults.decision);
    select.onchange = () => { button.disabled = select.value === modelCatalog.defaults[kind] || (!select.value && kind !== 'video_understanding'); };
    button.onclick = async () => {
      select.disabled = button.disabled = true;
      try {
        modelCatalog = await api('/models/defaults/' + kind, { method: 'PUT', body: JSON.stringify({ alias: select.value }) });
        if (kind === 'language') bootstrap.default_model = select.value;
        if (kind === 'decision') select.querySelector('option[value=""]')?.remove();
        $('#settingsDefaultModel').textContent = modelCatalog.default_model;
        fillModelForm();
        showToast(title + '默认模型已保存');
      } catch (error) { showToast(error.message); }
      finally { select.disabled = false; select.onchange(); }
    };
    root.append(row);
  }
}

async function scanModels() {
  $('#scanModels').disabled = true;
  try {
    modelCatalog = await api('/models/config?rescan=true');
    await refresh({ includeMessages: false });
    renderModelManager($('#providerChoice').value, $('#modelChoice').value);
    renderDefaults();
    showDiscovery(bootstrap.local_model_discovery);
  } catch (error) { showToast(error.message); }
  finally { $('#scanModels').disabled = false; }
}

async function openSettingsPage() {
  try {
    modelCatalog = await api('/models/config?rescan=true');
    renderModelManager();
    closeOverlays();
    $('#settingsPage').hidden = false;
    document.body.classList.add('settings-open');
    updateRailSelection();
    showSettingsModule('models');
  } catch (error) { showToast(error.message); }
}

async function saveProviderSettings() {
  const apiKey = $('#providerKey').value;
  if (apiKey && !window.confirm('将密钥写入本机 .FutureWork/.env。已有密钥会被替换。确认保存吗？')) return;
  const id = $('#providerId').value.trim();
  try {
    modelCatalog = await api('/models/providers', { method: 'PUT', body: JSON.stringify({
      id, adapter: $('#providerAdapter').value, base_url: $('#providerUrl').value.trim(),
      api_key: apiKey, approve_key_change: Boolean(apiKey)
    }) });
    renderModelManager(id, $('#modelChoice').value);
    showToast('平台配置已保存');
  } catch (error) { showToast(error.message); }
}

async function deleteProviderSettings() {
  const id = $('#providerChoice').value;
  if (!id || !window.confirm(`确定删除平台「${id}」吗？此操作不会删除 .env 中的密钥。`)) return;
  try {
    modelCatalog = await api(`/models/providers/${encodeURIComponent(id)}`, { method: 'DELETE' });
    await refresh({ includeMessages: false });
    renderModelManager();
    showToast('平台已删除；密钥文件保持不变');
  } catch (error) { showToast(error.message); }
}

async function saveModelSettings() {
  const alias = $('#modelAlias').value.trim();
  const item = modelCatalog.models.find((entry) => entry.alias === alias);
  const decision = $('#modelType').value === 'decision';
  const output = Number($('#modelOutput').value);
  const inherited = (!item || ('configured_output_tokens' in item && item.configured_output_tokens == null))
    && output === modelCatalog.default_output_tokens;
  try {
    modelCatalog = await api('/models/aliases', { method: 'PUT', body: JSON.stringify({
      alias, provider: $('#modelProvider').value, remote_id: $('#modelRemoteId').value.trim(),
      context_window: Number($('#modelContext').value) || (decision ? 32768 : 0), max_output_tokens: inherited || decision ? null : output,
      supports_tools: !decision && $('#modelTools').checked, model_type: $('#modelType').value
    }) });
    await refresh({ includeMessages: false });
    renderModelManager($('#providerChoice').value, alias);
    showToast('模型已保存，可在「默认模型」中按能力选择');
  } catch (error) { showToast(error.message); }
}

async function deleteModelSettings() {
  const alias = $('#modelChoice').value;
  if (!alias || !window.confirm(`确定删除模型「${alias}」吗？`)) return;
  try {
    const provider = $('#providerChoice').value;
    modelCatalog = await api(`/models/aliases/${encodeURIComponent(alias)}`, { method: 'DELETE' });
    await refresh({ includeMessages: false });
    renderModelManager(provider);
    showToast('模型已删除');
  } catch (error) { showToast(error.message); }
}

async function showExecutionMode(agent, note) {
  note.textContent = '正在读取执行配置…';
  const path = `/agents/${encodeURIComponent(agent.id)}/execution-mode`;
  try {
    const data = await api(path, { cache: 'no-store' });
    if (settingsAgent !== agent) return;
    note.innerHTML = '<h3>执行模式</h3>';
    const timeout = data.timeout_seconds % 60 ? data.timeout_seconds + ' 秒' : data.timeout_seconds / 60 + ' 分钟';
    const info = document.createElement('p');
    info.textContent = '执行超时 · ' + timeout;
    if (!data.models) {
      note.append('此执行器自行管理权限。连接参数请在 ~/.FutureWork/agent_backends.toml 中配置。', info);
      return;
    }
    const select = document.createElement('select');
    select.id = 'executionMode';
    select.setAttribute('aria-label', '执行模式');
    for (const [mode, label] of Object.entries(data.options)) select.add(new Option(label, mode));
    if (!data.mode) {
      select.add(new Option('由执行器管理权限', ''));
      select.disabled = true;
    }
    select.value = data.mode || '';
    const hint = document.createElement('p');
    const describe = () => {
      const full = ['danger-full-access', 'bypassPermissions'].includes(select.value);
      hint.textContent = full ? '可在当前系统账户权限内读写文件、执行命令，无需逐次审批。仅分派可信任务。'
        : select.value === 'workspace-write' ? '工作区：' + data.workdir
        : '遵循所选模式的权限限制。普通 CLI 无法转发交互审批。';
      hint.hidden = !data.mode;
      hint.className = full ? 'mode-warning' : '';
    };
    describe();
    const title = document.createElement('h3');
    title.textContent = '模型';
    const model = document.createElement('select');
    model.id = 'externalModel';
    model.setAttribute('aria-label', '外接模型');
    model.add(new Option('跟随执行器默认模型', ''));
    for (const id of new Set([data.model, ...data.models])) {
      if (id) model.add(new Option(id, id));
    }
    model.add(new Option('自定义模型 ID…', '*'));
    model.value = data.model;
    const custom = document.createElement('input');
    custom.placeholder = '输入执行器支持的模型 ID';
    custom.setAttribute('aria-label', '自定义模型 ID');
    custom.maxLength = 200;
    const modelId = () => model.value === '*' ? custom.value.trim() : model.value;
    const save = document.createElement('button');
    save.className = 'primary-button';
    save.textContent = '保存配置';
    const changed = () => {
      describe();
      custom.hidden = model.value !== '*';
      save.disabled = (!custom.hidden && !modelId()) ||
        (select.value === (data.mode || '') && modelId() === data.model);
    };
    select.onchange = model.onchange = custom.oninput = changed;
    changed();
    save.onclick = async () => {
      const body = {};
      if (data.mode && select.value !== data.mode) body.mode = select.value;
      if (modelId() !== data.model) body.model = modelId();
      save.disabled = select.disabled = model.disabled = custom.disabled = true;
      try {
        Object.assign(data, await api(path, { method: 'PUT', body: JSON.stringify(body) }));
        showToast(agent.name + ' 配置已保存，下次执行生效');
      } catch (error) { showToast(error.message); }
      finally {
        select.disabled = !data.mode;
        model.disabled = custom.disabled = false;
        changed();
      }
    };
    info.textContent += ` · 保存后对使用 ${data.profile} 的新任务生效`;
    note.append(select, hint, title, model, custom, info, save);
  } catch (error) { if (settingsAgent === agent) note.textContent = error.message; }
}

function openSettings() {
  const agent = selected === 'assistant' ? bootstrap.assistant : agents.find((item) => item.id === selected);
  if (!agent) return;
  settingsAgent = agent;
  $('#drawerState').dataset.run = selected;
  updateStatuses();
  $('#settingsDrawer').querySelectorAll('.capability-section').forEach((section) => { section.open = false; });
  const external = agent.execution_kind && agent.execution_kind !== 'native';
  $('#settingsDrawer').querySelectorAll('.form-section, #saveSettings').forEach((element) => { element.hidden = external; });
  let note = $('#externalConnectionNote');
  if (!note) {
    note = document.createElement('div');
    note.id = 'externalConnectionNote';
    note.className = 'form-section';
    $('#settingsDrawer .drawer-body').append(note);
  }
  note.hidden = !external;
  if (external) void showExecutionMode(agent, note);
  $('#drawerTitle').textContent = `${agent.name}的能力配置`;
  $('#drawerAgentName').textContent = agent.name;
  $('#drawerAgentRole').textContent = agent.role;
  $('#drawerAvatar').style.cssText = `background:${agent.color};color:${agent.ink}`;
  $('#drawerAvatar').textContent = agent.icon;
  $('#modelSelect').innerHTML = bootstrap.models.map((model) => `<option value="${escapeHtml(model)}">${escapeHtml(bootstrap.model_labels?.[model] || model)}</option>`).join('');
  const modelSelect = $('#modelSelect');
  if (agent.model && !bootstrap.models.includes(agent.model)) {
    modelSelect.add(new Option(`${agent.model}（当前不可用）`, agent.model));
  }
  modelSelect.value = agent.model || bootstrap.models[0] || '';
  if (!modelSelect.value) modelSelect.add(new Option('暂无可用模型', ''));
  $('#approvalToggle').checked = agent.approval;
  const configurableTools = [...new Set([...bootstrap.tools, ...(bootstrap.private_tools[agent.id] || [])])];
  $('#toolToggles').innerHTML = configurableTools.map((tool) => `<label class="setting-row"><span><strong>${escapeHtml(tool)}</strong></span><input type="checkbox" data-tool="${escapeHtml(tool)}" ${agent.tools.includes(tool) ? 'checked' : ''}/><span class="switch"></span></label>`).join('');
  for (const [kind, container] of [['skills', 'skillToggles'], ['workflows', 'workflowToggles'], ['mcp', 'mcpToggles']]) {
    const ids = [...new Set((bootstrap.extensions?.[kind] || []).map((path) => {
      const parts = path.split('/');
      return kind === 'mcp' && parts.at(-1) !== 'manifest.toml' ? parts.at(-1).replace(/\.toml$/, '') : parts.at(-2);
    }))].sort();
    const enabled = agent.extensions?.[kind] || [];
    $('#' + container).innerHTML = ids.length ? ids.map((id) => `<label class="setting-row"><span><strong>${escapeHtml(id)}</strong></span><input type="checkbox" data-extension="${kind}" value="${escapeHtml(id)}" ${enabled.includes(id) ? 'checked' : ''}/><span class="switch"></span></label>`).join('') : '<p>尚无可用配置，请在 ~/.FutureWork/abilities/ 中安装并重启服务。</p>';
  }
  $('#mcpToggles').onchange = () => {
    if (document.querySelector('[data-extension="mcp"]:checked')) {
      for (const name of ['mcp_list', 'mcp_call']) {
        const input = document.querySelector(`[data-tool="${name}"]`);
        if (input) input.checked = true;
      }
    }
  };
  $('#overlay').hidden = false;
  $('#settingsDrawer').classList.add('open');
  $('#settingsDrawer').setAttribute('aria-hidden', 'false');
}

async function saveSettings() {
  if (!settingsAgent) return;
  try {
    const result = await api(`/agents/${settingsAgent.id}`, {
      method: 'PATCH', body: JSON.stringify({
        expected_version: settingsAgent.version,
        model: $('#modelSelect').value,
        tools: [...new Set([
          ...[...document.querySelectorAll('[data-tool]:checked')].map((input) => input.dataset.tool),
          ...settingsAgent.tools.filter((tool) => !document.querySelector(`[data-tool="${CSS.escape(tool)}"]`))
        ])],
        skills: [...document.querySelectorAll('[data-extension="skills"]:checked')].map((input) => input.value),
        workflows: [...document.querySelectorAll('[data-extension="workflows"]:checked')].map((input) => input.value),
        mcp: [...document.querySelectorAll('[data-extension="mcp"]:checked')].map((input) => input.value),
        approval: $('#approvalToggle').checked
      })
    });
    closeOverlays();
    showToast(result.status === 'pending_approval' ? '已提交权限审批；批准前不会生效' : '配置已保存');
    await refresh();
  } catch (error) { showToast(error.message); }
}

function newAgentSelections() {
  const tools = [...document.querySelectorAll('[data-new-agent-tool]:checked')].map((input) => input.value);
  const selected = (kind) => [...document.querySelectorAll(`[data-new-agent-extension="${kind}"]:checked`)].map((input) => input.value);
  return { model: $('#newAgentModel').value, tools, skills: selected('skills'),
    workflows: selected('workflows'), mcp: selected('mcp') };
}

function renderNewAgentCapabilities() {
  $('#newAgentModel').innerHTML = bootstrap.models.map((model) => `<option value="${escapeHtml(model)}">${escapeHtml(bootstrap.model_labels?.[model] || model)}</option>`).join('');
  const newAgentModel = $('#newAgentModel');
  const preferred = modelCatalog?.default_model || bootstrap.default_model || bootstrap.assistant.model;
  newAgentModel.value = bootstrap.models.includes(preferred) ? preferred : bootstrap.models[0] || '';
  if (!newAgentModel.value) newAgentModel.add(new Option('暂无可用模型', ''));
  const defaults = new Set(['calculator', 'read_file', 'find_files', 'search_file_contents', 'load_skill']);
  $('#newAgentTools').innerHTML = bootstrap.tools.map((tool) => `<label class="setting-row"><span><strong>${escapeHtml(tool)}</strong></span><input type="checkbox" data-new-agent-tool value="${escapeHtml(tool)}" ${defaults.has(tool) ? 'checked' : ''}/><span class="switch"></span></label>`).join('');
  for (const [kind, container] of [['skills', 'newAgentSkills'], ['workflows', 'newAgentWorkflows'], ['mcp', 'newAgentMcp']]) {
    const ids = [...new Set((bootstrap.extensions?.[kind] || []).map((path) => {
      const parts = path.split('/');
      return kind === 'mcp' && parts.at(-1) !== 'manifest.toml' ? parts.at(-1).replace(/\.toml$/, '') : parts.at(-2);
    }))].sort();
    $('#' + container).innerHTML = ids.length ? ids.map((id) => `<label class="setting-row"><span><strong>${escapeHtml(id)}</strong></span><input type="checkbox" data-new-agent-extension="${kind}" value="${escapeHtml(id)}"/><span class="switch"></span></label>`).join('') : '<p>暂无可用能力</p>';
  }
  $('#newAgentMcp').onchange = () => {
    if ($('#newAgentMcp input:checked')) {
      for (const name of ['mcp_list', 'mcp_call']) {
        const input = document.querySelector(`[data-new-agent-tool][value="${name}"]`);
        if (input) input.checked = true;
      }
    }
  };
}

async function createAgent() {
  const name = $('#newAgentName').value.trim();
  const role = $('#newAgentRole').value.trim();
  if (!name || !role) return showToast('请填写 Agent 名称和专长');
  const abilities = newAgentSelections();
  const missing = $('#newAgentNeeds').value.trim();
  try {
    if (missing) {
      const fields = { name, role, model: abilities.model, missing };
      for (const key of ['tools', 'skills', 'workflows', 'mcp']) fields[key] = abilities[key].join('、') || '无';
      const prompt = bootstrap.create_friend_prompt.replace(/\{(\w+)\}/g, (_, key) => fields[key] ?? '');
      closeOverlays();
      await selectConversation('assistant');
      const clientMessageId = crypto.randomUUID();
      const outgoing = { id: clientMessageId, client_message_id: clientMessageId,
        conversation_id: 'assistant', from: 'me', speaker: '你', text: prompt,
        created_at: new Date().toISOString() };
      pendingMessages.set(clientMessageId, outgoing);
      messages.push(outgoing);
      renderChat();
      void deliverMessage(outgoing);
      $('#newAgentName').value = '';
      $('#newAgentRole').value = '';
      $('#newAgentNeeds').value = '';
      showToast(`已交给${bootstrap.ui.assistant_name}补齐能力并创建好友，请在助理对话中查看进度与审批`);
      return;
    }
    const agent = await api('/agents', { method: 'POST', body: JSON.stringify({ name, role, ...abilities }) });
    closeOverlays();
    $('#newAgentName').value = '';
    $('#newAgentRole').value = '';
    $('#newAgentNeeds').value = '';
    await selectConversation(agent.id);
    showToast(`${agent.name}已加入团队`);
  } catch (error) { showToast(error.message); }
}

async function saveGroup() {
  const current = editingGroup;
  const name = $('#newGroupName').value.trim();
  const checked = [...document.querySelectorAll('[data-group-member]:checked')].map(input => input.dataset.groupMember);
  if (!name || !checked.length) return showToast('请填写群聊名称并选择成员');
  const previous = current?.members ?? [];
  const memberIds = [...previous.filter(id => checked.includes(id)), ...checked.filter(id => !previous.includes(id))];
  const button = $('#confirmGroupCreate');
  button.disabled = true;
  try {
    const group = await api(current ? '/groups/' + encodeURIComponent(current.id) : '/groups', {
      method: current ? 'PUT' : 'POST',
      body: JSON.stringify({ name, member_ids: memberIds, mode: $('#groupMode').value })
    });
    closeOverlays();
    if (current) await refresh();
    else await selectConversation(group.id);
    showToast(current ? '群聊设置已保存' : `${group.name}已创建`);
  } catch (error) { showToast(error.message); }
  finally { button.disabled = false; }
}

async function decideApproval(approvalId, decision) {
  try {
    await api(`/approvals/${approvalId}/decision`, { method: 'POST', body: JSON.stringify({ decision }) });
    await Promise.all([refreshApprovals(), refresh()]);
    showToast(decision === 'approve' ? '审批已通过' : '审批已拒绝');
  } catch (error) { showToast(error.message); await refresh(); }
}

async function viewTask(taskId) {
  try {
    const task = await api(`/tasks/${taskId}`);
    const names = task.steps.map((step) => `${step.title}：${itemById(step.agent_id)?.name || '未知 Agent'}`).join('；');
    showToast(`任务状态：${taskLabels[task.status] || task.status}。${names}`);
  } catch (error) { showToast(error.message); }
}

async function cancelTask(taskId) {
  try {
    const task = await api(`/tasks/${encodeURIComponent(taskId)}`);
    if (task.status !== 'running') return showToast(`任务当前状态：${task.status}`);
    if (!window.confirm('确定终止这个正在执行的任务吗？')) return;
    await api(`/tasks/${encodeURIComponent(taskId)}/cancel`, { method: 'POST' });
    await selectConversation('assistant');
    const field = $('#messageInput');
    const prefix = `关于已终止的任务 ${taskId}，请按以下修复指令重新处理：`;
    field.value = `${field.value ? `${field.value}\n` : ''}${prefix}`;
    drafts.set('assistant', field.value);
    field.focus();
    showToast('任务已终止。请补充修复指令后发送。');
  } catch (error) { showToast(error.message); }
}

function connectEvents() {
  clearTimeout(reconnectTimer);
  eventSource?.close();
  eventSource = new EventSource(`${clientConfig.apiBase}/events?after=${lastSequence}`);
  eventSource.addEventListener('activity.snapshot', (event) => applySnapshot(JSON.parse(event.data)));
  eventSource.addEventListener('execution.progress', (event) => {
    progress = JSON.parse(event.data);
    renderProgress();
  });
  eventSource.addEventListener('group.speakers', (event) => {
    groupSpeakers = JSON.parse(event.data);
    updateGroupSpeaker();
  });
  const onEvent = (event) => {
    if (event.type.startsWith('approval.')) void refreshApprovals();
    lastSequence = Math.max(lastSequence, Number(event.lastEventId) || 0);
    clearTimeout(refreshTimer);
    refreshTimer = setTimeout(() => refresh().catch((error) => showToast(error.message)), clientConfig.eventRefreshMs);
  };
  for (const eventName of ['context.compacted', 'message.created', 'agent.created', 'agent.updated', 'group.created', 'group.updated', 'approval.created', 'approval.resolved', 'task.updated', 'inbox.updated']) {
    eventSource.addEventListener(eventName, onEvent);
  }
  eventSource.onerror = () => {
    eventSource.close();
    progress = [];
    renderProgress();
    groupSpeakers = {};
    updateGroupSpeaker();
    reconnectTimer = setTimeout(connectEvents, clientConfig.eventReconnectMs);
  };
}

function toggleHistory(open) {
  $('#historyOptions').hidden = !open;
  $('#historyToggle').setAttribute('aria-expanded', String(open));
}

$('#historyToggle').addEventListener('click', () => toggleHistory($('#historyOptions').hidden));
for (const type of ['click', 'focusin']) {
  document.addEventListener(type, event => {
    if (!event.target.closest('.history-picker')) toggleHistory(false);
  });
}
$('.history-picker').addEventListener('keydown', event => {
  if (event.key === 'Escape') {
    toggleHistory(false);
    $('#historyToggle').focus();
  } else if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
    event.preventDefault();
    toggleHistory(true);
    const options = [...document.querySelectorAll('[data-history]')];
    const index = options.indexOf(document.activeElement);
    const direction = event.key === 'ArrowDown' ? 1 : -1;
    (index < 0 ? $('[data-history][aria-pressed=true]') :
      options[(index + direction + options.length) % options.length]).focus();
  }
});

document.querySelectorAll('[data-history]').forEach(button => {
  button.addEventListener('click', async () => {
    const id = selected;
    const previous = currentView();
    toggleHistory(false);
    $('#historyToggle').focus();
    const next = button.dataset.history;
    if (previous === next) return;
    historyViews.set(id, next);
    try {
      await refresh();
    } catch (error) {
      if (selected === id && currentView() === next) {
        historyViews.set(id, previous);
        showToast(`切换对话视图失败：${error.message}`);
      }
    }
  });
});

$('#messageForm').addEventListener('submit', sendMessage);
$('#attachButton').addEventListener('click', () => $('#imageInput').click());
$('#imageInput').addEventListener('change', async (event) => {
  const file = event.target.files[0];
  if (!file) return;
  try {
    const base64 = await new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result).split(',', 2)[1]);
      reader.onerror = reject;
      reader.readAsDataURL(file);
    });
    const isVideo = file.type.startsWith('video/');
    const uploaded = await api(isVideo ? '/videos' : '/images', {method: 'POST', body: JSON.stringify({filename: file.name, media_type: file.type, data_base64: base64})});
    const field = $('#messageInput');
    const filename = uploaded.path.split('/').at(-1);
    const preview = `/api/v1/artifacts/uploads/${encodeURIComponent(filename)}`;
    field.value += `${field.value ? '\n\n' : ''}${isVideo ? '视频' : '图片'}：${uploaded.path}。请使用 ${isVideo ? 'video_analyze' : 'image_analyze'} 工具分析。\n\n${isVideo ? `[查看上传视频](${preview})` : `![上传图片](${preview})`}`;
    field.focus();
  } catch (error) { showToast(error.message); }
  finally { event.target.value = ''; }
});
$('#messageInput').addEventListener('compositionstart', () => { composingMessage = true; });
$('#messageInput').addEventListener('compositionend', () => { composingMessage = false; lastCompositionEnd = performance.now(); });
$('#messageInput').addEventListener('keydown', (event) => {
  if (event.key !== 'Enter' || event.shiftKey) return;
  if (event.isComposing || composingMessage || event.keyCode === 229) return;
  // Some input methods emit the confirming Enter immediately after compositionend.
  event.preventDefault();
  if (performance.now() - lastCompositionEnd < 120 || event.repeat) return;
  $('#messageForm').requestSubmit();
});
function goToAssistant() { closeSettingsPage(); activateRailView('assistant'); void selectConversation('assistant'); }
$('#homeButton').addEventListener('click', goToAssistant);
$('#railAgents').addEventListener('click', () => toggleRailSection('agents'));
$('#railGroups').addEventListener('click', () => toggleRailSection('groups'));
$('#collapseSidebar').addEventListener('click', () => { $('#sidebar').classList.add('collapsed'); $('#sidebar').classList.remove('mobile-open'); updateRailSelection(); });
$('#mobileMenu').addEventListener('click', () => {
  if ($('#sidebar').classList.contains('mobile-open')) {
    $('#sidebar').classList.add('collapsed');
    $('#sidebar').classList.remove('mobile-open');
    updateRailSelection();
  } else activateRailView(railView === 'groups' ? 'groups' : 'agents');
});
for (const id of ['agents', 'groups']) {
  $(`#${id}Toggle`).addEventListener('click', () => {
    const button = $(`#${id}Toggle`);
    const open = button.getAttribute('aria-expanded') === 'true';
    button.setAttribute('aria-expanded', String(!open));
    $(`#${id === 'agents' ? 'agentList' : 'groupList'}`).classList.toggle('collapsed', open);
  });
}
$('#expandButton').addEventListener('click', async () => {
  expanded = !expanded;
  $('#workspace').classList.toggle('expanded', expanded);
  $('#expandButton path').setAttribute('d', expanded
    ? 'M20 10h-6V4m0 6 6-6M4 14h6v6m0-6-6 6'
    : 'M14 4h6v6m0-6-6 6M10 20H4v-6m0 6 6-6');
  $('#expandButton span').textContent = expanded ? '收起' : '展开';
  $('#expandButton').title = expanded ? '收起所有对话' : '展开所有对话';
  $('#expandButton').setAttribute('aria-label', expanded ? '收起所有对话' : '展开所有对话');
  try { await refresh({ includeMessages: false }); } catch (error) { showToast(error.message); }
});
$('#mobileActivityButton').addEventListener('click', () => $('#expandButton').click());
$('#allFilter').addEventListener('click', async () => { approvalOnly = false; try { await refresh({ includeMessages: false }); } catch (error) { showToast(error.message); } });
$('#approvalFilter').addEventListener('click', async () => {
  approvalOnly = true;
  renderActivity();
  await refreshApprovals();
});
$('#agentSettings').addEventListener('click', openSettings);
$('#settingsButton').addEventListener('click', openSettingsPage);
$('#mobileSettingsButton').addEventListener('click', openSettingsPage);
document.querySelectorAll('[data-settings-module], [data-settings-link]').forEach((button) => button.addEventListener('click', () => showSettingsModule(button.dataset.settingsModule || button.dataset.settingsLink)));
$('#settingsOpenTeam').addEventListener('click', closeSettingsPage);
$('#providerChoice').addEventListener('change', fillProviderForm);
$('#modelChoice').addEventListener('change', fillModelForm);
$('#saveProvider').addEventListener('click', saveProviderSettings);
$('#deleteProvider').addEventListener('click', deleteProviderSettings);
$('#saveModel').addEventListener('click', saveModelSettings);
$('#deleteModel').addEventListener('click', deleteModelSettings);
$('#defaultsBack').addEventListener('click', closeSettingsPage);
$('#scanModels').addEventListener('click', scanModels);

$('#closeModelModal').addEventListener('click', closeSettingsPage);
$('#closeDrawer').addEventListener('click', closeOverlays);
$('#overlay').addEventListener('click', closeOverlays);
$('#saveSettings').addEventListener('click', saveSettings);
$('#newAgentButton').addEventListener('click', () => { renderNewAgentCapabilities(); $('#createModal').hidden = false; $('#newAgentName').focus(); });
let editingGroup = null;

function updateModeHint() {
  $('#groupModeHint').textContent = $('#groupMode').value === 'swarm'
    ? '群成员自主参与、协作和交接任务。'
    : bootstrap.ui.assistant_name + "负责协调、分配任务和汇总结果。";
}

function openGroupModal(group = null) {
  editingGroup = group;
  $('#groupModalTitle').textContent = group ? '群聊设置' : '创建协作群聊';
  $('#confirmGroupCreate').textContent = group ? '保存修改' : '创建群聊';
  $('#newGroupName').value = group?.name ?? '';
  $('#groupMode').value = group?.mode ?? 'controlled';
  updateModeHint();
  $('#groupMemberList').innerHTML = agents.map((agent) => `<label class="setting-row"><span><strong>${escapeHtml(agent.name)}</strong><small>${escapeHtml(agent.role)}</small></span><input type="checkbox" data-group-member="${escapeHtml(agent.id)}" ${group?.members.includes(agent.id) ? 'checked' : ''}/><span class="switch"></span></label>`).join('');
  $('#groupModal').hidden = false;
  $('#newGroupName').focus();
}

$('#groupMode').addEventListener('change', updateModeHint);
$('#newGroupButton').addEventListener('click', () => openGroupModal());
$('#closeModal').addEventListener('click', closeOverlays);
$('#cancelCreate').addEventListener('click', closeOverlays);
$('#confirmCreate').addEventListener('click', createAgent);
$('#closeGroupModal').addEventListener('click', closeOverlays);
$('#cancelGroupCreate').addEventListener('click', closeOverlays);
$('#confirmGroupCreate').addEventListener('click', saveGroup);
$('#createModal').addEventListener('click', (event) => { if (event.target.id === 'createModal') closeOverlays(); });
$('#groupModal').addEventListener('click', (event) => { if (event.target.id === 'groupModal') closeOverlays(); });
document.addEventListener('keydown', (event) => {
  if (event.key === 'Escape') { closeOverlays(); if (!$('#settingsPage').hidden) closeSettingsPage(); }
  if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') { event.preventDefault(); $('#searchButton').click(); }
});
$('#searchButton').addEventListener('click', () => {
  const name = window.prompt($('#searchButton span').textContent);
  if (!name) return;
  if (railView !== 'groups' && bootstrap.ui.assistant_name.includes(name.trim())) return selectConversation('assistant');
  const candidates = railView === 'groups' ? groups : agents;
  const found = candidates.find((item) => item.name.includes(name.trim()) || item.role.includes(name.trim()));
  if (found) selectConversation(found.id); else showToast('没有找到相关对话');
});

$('#chatMore').addEventListener('click', () => {
  const group = groups.find(item => item.id === selected);
  if (group) openGroupModal(group);
  else showToast(`当前模型模式：${bootstrap.model_provider}`);
});

(async () => {
  try {
    clientConfig = await (await fetch('/config.json')).json();
    await refresh();
    await Promise.all([refreshApprovals(), syncActivity()]);
    setInterval(() => {
      if (!document.hidden && eventSource?.readyState !== EventSource.OPEN) void syncActivity();
    }, clientConfig.activityPollMs);
    setInterval(refreshApprovals, clientConfig.approvalPollMs);
    document.addEventListener('visibilitychange', () => {
      if (!document.hidden) { void refreshApprovals(); void syncActivity(); }
    });
    connectEvents();
  } catch (error) { $('#chatBody').innerHTML = `<div class="empty-state">无法连接后端：${escapeHtml(error.message)}</div>`; }
})();
