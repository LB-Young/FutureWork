/* Live Agent Team client: loads the API, submits messages, handles approvals, and refreshes activity. */
let clientConfig;
let bootstrap;
let agents = [];
let groups = [];
let activity = [];
let messages = [];
const pendingMessages = new Map();
const drafts = new Map();
let selected = 'assistant';
let expanded = false;
let approvalOnly = false;
let settingsAgent = null;
let eventSource;
let lastSequence = 0;
let refreshTimer;
let reconnectTimer;
let toastTimer;
let composingMessage = false;
let lastCompositionEnd = -Infinity;
const $ = (selector) => document.querySelector(selector);
const escapeHtml = (value) => String(value ?? '').replace(/[&<>"']/g, (character) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[character]));
const renderMessageText = (value) => String(value ?? '').split(/(https:\/\/[^\s<>"']+|\/api\/v1\/artifacts\/(?:media|outputs)\/[A-Za-z0-9_.-]+)/g).map((part) => {
  if (!part.startsWith('https://') && !part.startsWith('/api/v1/artifacts/')) return escapeHtml(part);
  const safe = escapeHtml(part);
  const image = /\.(png|jpe?g|webp|gif)(?:\?[^\s]*)?$/i.test(part);
  const video = /\.mp4(?:\?[^\s]*)?$/i.test(part);
  return image ? `<a href="${safe}" target="_blank" rel="noopener noreferrer"><img src="${safe}" alt="生成的图片" style="max-width:100%;max-height:320px;border-radius:9px"></a>`
    : video ? `<video controls src="${safe}" style="max-width:100%;max-height:320px;border-radius:9px"></video>`
    : `<a href="${safe}" target="_blank" rel="noopener noreferrer">${safe}</a>`;
}).join('');
const itemById = (id) => [...agents, ...groups].find((item) => item.id === id);
const avatar = (item, className = '') => `<span class="avatar ${className}" style="background:${item.color};color:${item.ink}">${escapeHtml(item.icon)}</span>`;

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
  const view = approvalOnly ? 'approvals' : expanded ? 'all' : 'recent';
  const requestedConversation = selected;
  const requests = [api('/bootstrap'), api(`/inbox?view=${view}`)];
  if (includeMessages) requests.push(api(`/conversations/${encodeURIComponent(selected)}/messages`));
  const results = await Promise.all(requests);
  bootstrap = results[0];
  agents = bootstrap.agents;
  groups = bootstrap.groups;
  activity = results[1];
  if (includeMessages && requestedConversation !== selected) return refresh();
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
  const latest = includeMessages ? messages.at(-1) : null;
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
  $('#teamCount').textContent = `${agents.length + 1} 位 Agent 正在协作`;
  const assistantRow = `<button class="contact-row assistant-contact ${selected === 'assistant' ? 'selected' : ''}" data-contact="assistant"><span class="avatar assistant-avatar">✦</span><span class="contact-copy"><strong>${escapeHtml(bootstrap.ui.assistant_name)}</strong><small>${escapeHtml(bootstrap.ui.assistant_role)}</small></span><span class="pinned-label">置顶</span></button>`;
  $('#agentList').innerHTML = assistantRow + agents.map((agent) => `<button class="contact-row ${selected === agent.id ? 'selected' : ''}" data-contact="${agent.id}">${avatar(agent)}<span class="contact-copy"><strong>${escapeHtml(agent.name)}</strong><small>${escapeHtml(agent.role)}</small></span><span class="tiny-dot"></span></button>`).join('');
  $('#groupList').innerHTML = groups.map((group) => `<button class="contact-row ${selected === group.id ? 'selected' : ''}" data-contact="${group.id}">${avatar(group)}<span class="contact-copy"><strong>${escapeHtml(group.name)}</strong><small>${escapeHtml(group.role)}</small></span></button>`).join('');
  document.querySelectorAll('[data-contact]').forEach((button) => button.addEventListener('click', () => selectConversation(button.dataset.contact)));
}

function renderChat() {
  const assistant = selected === 'assistant';
  const item = itemById(selected);
  if (!assistant && !item) { selected = 'assistant'; return renderChat(); }
  $('#chatAvatar').outerHTML = assistant ? '<div class="avatar assistant-avatar" id="chatAvatar">✦</div>' : `<div class="avatar" id="chatAvatar" style="background:${item.color};color:${item.ink}">${escapeHtml(item.icon)}</div>`;
  $('#chatTitle').innerHTML = assistant ? `${escapeHtml(bootstrap.ui.assistant_name)} <span class="assistant-label">${escapeHtml(bootstrap.ui.assistant_role)}</span>` : `${escapeHtml(item.name)} <span class="assistant-label">${agents.includes(item) ? 'Agent 好友' : '协作群聊'}</span>`;
  $('#chatSubtitle').textContent = `${assistant ? '在线 · 随时为你协调团队' : item.role}${bootstrap.model_provider === 'mock' ? ' · 本地演示模式' : ''}`;
  $('#agentSettings').hidden = !assistant && !agents.includes(item);
  $('#messageInput').placeholder = assistant ? `给${bootstrap.ui.assistant_name}发消息，或安排一个任务…` : `给${item.name}发消息…`;
  $('#suggestions').hidden = !assistant || messages.length > 0;
  $('#suggestions').innerHTML = bootstrap.ui.suggestions.map((prompt) => `<button data-prompt="${escapeHtml(prompt)}">${escapeHtml(prompt)}</button>`).join('');
  document.querySelectorAll('[data-prompt]').forEach((button) => button.addEventListener('click', () => { $('#messageInput').value = button.dataset.prompt; $('#messageForm').requestSubmit(); }));
  const welcome = assistant && !messages.length ? `<div class="day-marker">今天 · 你的团队已准备就绪</div><div class="welcome"><div class="avatar assistant-avatar">✦</div><div class="bubble"><p><strong>你好，我是${escapeHtml(bootstrap.ui.assistant_name)}。✦</strong></p><p>告诉我你想完成什么，我会匹配合适的 Agent、拆解并分派任务；需要新能力时，也会创建新的 Agent 好友。</p><p>任务分派会真实保存。模型和外部工具需单独配置，未执行的工作会明确标注。</p></div></div>` : '<div class="day-marker">对话记录</div>';
  $('#chatBody').innerHTML = welcome + messages.map((message) => {
    const own = message.from === 'me';
    const speakerAgent = agents.find((agent) => agent.name === message.speaker);
    const face = assistant || message.speaker === bootstrap.ui.assistant_name
      ? '<div class="avatar assistant-avatar">✦</div>' : avatar(speakerAgent || item);
    const approvalCard = message.approval ? `<div class="task-card"><span class="task-card-label">待我审批</span><h4>${escapeHtml(message.approval_description)}</h4><button class="approve-action" data-approval="${message.approval_id}" data-decision="approve">批准</button><button class="approve-action" data-approval="${message.approval_id}" data-decision="reject" style="margin-left:15px;color:#a08373">拒绝</button></div>` : '';
    const taskCard = message.task_id && !own ? `<div class="task-card"><span class="task-card-label">任务已记录</span><button class="task-action" data-task="${escapeHtml(message.task_id)}">查看任务分派</button><button class="task-cancel" data-task="${escapeHtml(message.task_id)}">终止任务</button></div>` : '';
    const deliveryCard = message.deliveryError ? `<div class="delivery-error">发送状态尚未确认 <button class="retry-message" data-message="${escapeHtml(message.client_message_id)}">用同一消息 ID 重试</button></div>` : '';
    return `<div class="message-row ${own ? 'mine' : ''}">${own ? '' : face}<div><div class="message-meta">${escapeHtml(message.speaker)} · ${formatTime(message.created_at)}</div><div class="bubble">${renderMessageText(message.text)}${approvalCard}${taskCard}${deliveryCard}</div></div></div>`;
  }).join('');
  document.querySelectorAll('.approve-action').forEach((button) => button.addEventListener('click', () => decideApproval(button.dataset.approval, button.dataset.decision)));
  document.querySelectorAll('.task-action').forEach((button) => button.addEventListener('click', () => viewTask(button.dataset.task)));
  document.querySelectorAll('.task-cancel').forEach((button) => button.addEventListener('click', () => cancelTask(button.dataset.task)));
  document.querySelectorAll('.retry-message').forEach((button) => button.addEventListener('click', () => {
    const message = pendingMessages.get(button.dataset.message);
    if (message) void deliverMessage(message);
  }));
  $('#chatBody').scrollTop = $('#chatBody').scrollHeight;
}

function renderActivity() {
  $('#activityTitle').innerHTML = `${approvalOnly ? '待我审批' : '最近动态'} <span class="activity-count" id="activityCount">${String(activity.length).padStart(2, '0')}</span>`;
  $('#activityIntro').textContent = approvalOnly ? '所有需要你做决定的对话，都汇集在这里。' : expanded ? '所有 Agent 好友和群聊的消息，一屏查看。' : '团队正在处理的事，随时一眼掌握。';
  $('#activityList').innerHTML = activity.length ? activity.map((entry) => {
    const item = itemById(entry.id);
    if (!item) return '';
    return `<button class="activity-card" data-activity="${entry.id}"><div class="card-top">${avatar(item)}<span class="card-title"><strong>${escapeHtml(item.name)}${entry.unread ? '<span class="unread-dot"></span>' : ''}</strong><small>${entry.kind === 'group' ? '协作群聊' : escapeHtml(item.role)}</small></span><span class="card-time">${formatTime(entry.time)}</span></div><p>${escapeHtml(entry.text)}</p><div class="card-footer"><span>${entry.kind === 'group' ? escapeHtml(item.role) : 'Agent 好友'}</span><span class="${entry.approval_count ? 'approval-status' : 'status'}">${entry.approval_count ? '● ' : ''}${escapeHtml(entry.status)}</span></div></button>`;
  }).join('') : `<div class="empty-state">${approvalOnly ? '没有待审批事项 ✦' : '暂无对话'}</div>`;
  document.querySelectorAll('[data-activity]').forEach((button) => button.addEventListener('click', () => selectConversation(button.dataset.activity)));
  $('#allFilter').classList.toggle('active', !approvalOnly);
  $('#approvalFilter').classList.toggle('active', approvalOnly);
  $('#workspace').classList.toggle('approvals', approvalOnly);
  $('#approvalFilter .approval-badge').textContent = bootstrap.pending_approval_count;
}

async function selectConversation(id) {
  if (id === selected) return;
  drafts.set(selected, $('#messageInput').value);
  selected = id;
  $('#messageInput').value = drafts.get(id) || '';
  $('#sidebar').classList.remove('mobile-open');
  try {
    await refresh();
  } catch (error) { showToast(error.message); }
}

async function deliverMessage(message) {
  if (message.sending) return;
  message.sending = true;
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

function openSettings() {
  const agent = selected === 'assistant' ? bootstrap.assistant : agents.find((item) => item.id === selected);
  if (!agent) return;
  settingsAgent = agent;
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
  if (external) note.textContent = `${agent.name} 自行管理模型、工具和操作权限。FutureWork 负责分派任务并展示结果；连接参数请在 ~/.FutureWork/agent_backends.toml 中配置。普通 CLI 接入无法转发内部审批，实际操作权限以该执行器自身配置为准；支持 JSONL 审批协议的进程可在这里请求审批。`;
  $('#drawerTitle').textContent = `${agent.name}的能力配置`;
  $('#drawerAgentName').textContent = agent.name;
  $('#drawerAgentRole').textContent = agent.role;
  $('#drawerAvatar').style.cssText = `background:${agent.color};color:${agent.ink}`;
  $('#drawerAvatar').textContent = agent.icon;
  $('#modelSelect').innerHTML = bootstrap.models.map((model) => `<option>${escapeHtml(model)}</option>`).join('');
  $('#modelSelect').value = agent.model;
  $('#approvalToggle').checked = agent.approval;
  $('#toolToggles').innerHTML = (agent.id === 'assistant' ? bootstrap.assistant_tools : bootstrap.tools).map((tool) => `<label class="setting-row"><span><strong>${escapeHtml(tool)}</strong></span><input type="checkbox" data-tool="${escapeHtml(tool)}" ${agent.tools.includes(tool) ? 'checked' : ''}/><span class="switch"></span></label>`).join('');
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
  $('#newAgentModel').innerHTML = bootstrap.models.map((model) => `<option value="${escapeHtml(model)}">${escapeHtml(model)}</option>`).join('');
  $('#newAgentModel').value = bootstrap.assistant.model;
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
      const prompt = `请创建一位 Agent 好友，名称：${name}；职责：${role}；模型：${abilities.model}。已选能力：Tool ${abilities.tools.join('、') || '无'}；Skill ${abilities.skills.join('、') || '无'}；Workflow ${abilities.workflows.join('、') || '无'}；MCP ${abilities.mcp.join('、') || '无'}。还需要补齐：${missing}。请先检查本机能力，缺少 Skill 时委派小技搜索、比较、安装或创建；缺少 Tool、MCP、Workflow 时逐项生成并申请审批。全部可用后再创建好友并赋予相应权限；失败时说明未完成的能力。`;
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
      showToast('已交给小未补齐能力并创建好友，请在小未对话中查看进度与审批');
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

async function createGroup() {
  const name = $('#newGroupName').value.trim();
  const memberIds = [...document.querySelectorAll('[data-group-member]:checked')].map((input) => input.dataset.groupMember);
  if (!name || !memberIds.length) return showToast('请填写群聊名称并选择成员');
  try {
    const group = await api('/groups', { method: 'POST', body: JSON.stringify({ name, member_ids: memberIds, mode: $('#groupMode').value }) });
    closeOverlays();
    $('#newGroupName').value = '';
    await selectConversation(group.id);
    showToast(`${group.name}已创建`);
  } catch (error) { showToast(error.message); }
}

async function decideApproval(approvalId, decision) {
  try {
    await api(`/approvals/${approvalId}/decision`, { method: 'POST', body: JSON.stringify({ decision }) });
    await refresh();
    showToast(decision === 'approve' ? '审批已通过' : '审批已拒绝');
  } catch (error) { showToast(error.message); await refresh(); }
}

async function viewTask(taskId) {
  try {
    const task = await api(`/tasks/${taskId}`);
    const names = task.steps.map((step) => `${step.title}：${itemById(step.agent_id)?.name || '未知 Agent'}`).join('；');
    showToast(`任务状态：${task.status}。${names}`);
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
  const onEvent = (event) => {
    lastSequence = Math.max(lastSequence, Number(event.lastEventId) || 0);
    clearTimeout(refreshTimer);
    refreshTimer = setTimeout(() => refresh().catch((error) => showToast(error.message)), clientConfig.eventRefreshMs);
  };
  for (const eventName of ['message.created', 'agent.created', 'agent.updated', 'group.created', 'approval.created', 'approval.resolved', 'task.updated', 'inbox.updated']) {
    eventSource.addEventListener(eventName, onEvent);
  }
  eventSource.onerror = () => {
    eventSource.close();
    reconnectTimer = setTimeout(connectEvents, clientConfig.eventReconnectMs);
  };
}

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
    field.value += `${field.value ? '\n' : ''}${isVideo ? '视频' : '图片'}：${uploaded.path}。请使用 ${isVideo ? 'video_analyze' : 'image_analyze'} 工具分析。`;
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
$('#homeButton').addEventListener('click', () => selectConversation('assistant'));
$('#railAgents').addEventListener('click', () => { $('#sidebar').classList.remove('collapsed'); $('#sidebar').classList.add('mobile-open'); $('#agentsToggle').setAttribute('aria-expanded', 'true'); $('#agentList').classList.remove('collapsed'); });
$('#railGroups').addEventListener('click', () => { $('#sidebar').classList.remove('collapsed'); $('#sidebar').classList.add('mobile-open'); $('#groupsToggle').setAttribute('aria-expanded', 'true'); $('#groupList').classList.remove('collapsed'); });
$('#collapseSidebar').addEventListener('click', () => { $('#sidebar').classList.toggle('collapsed'); $('#sidebar').classList.remove('mobile-open'); });
$('#mobileMenu').addEventListener('click', () => { $('#sidebar').classList.remove('collapsed'); $('#sidebar').classList.toggle('mobile-open'); });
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
  $('#expandButton').innerHTML = expanded ? '⤡ <span>收起</span>' : '⤢ <span>展开</span>';
  $('#expandButton').setAttribute('aria-label', expanded ? '收起所有对话' : '展开所有对话');
  try { await refresh({ includeMessages: false }); } catch (error) { showToast(error.message); }
});
$('#mobileActivityButton').addEventListener('click', () => $('#expandButton').click());
$('#allFilter').addEventListener('click', async () => { approvalOnly = false; try { await refresh({ includeMessages: false }); } catch (error) { showToast(error.message); } });
$('#approvalFilter').addEventListener('click', async () => {
  approvalOnly = true;
  try { await refresh({ includeMessages: false }); } catch (error) { showToast(error.message); }
});
$('#agentSettings').addEventListener('click', openSettings);
$('#closeDrawer').addEventListener('click', closeOverlays);
$('#overlay').addEventListener('click', closeOverlays);
$('#saveSettings').addEventListener('click', saveSettings);
$('#newAgentButton').addEventListener('click', () => { renderNewAgentCapabilities(); $('#createModal').hidden = false; $('#newAgentName').focus(); });
$('#newGroupButton').addEventListener('click', () => {
  $('#groupMemberList').innerHTML = agents.map((agent) => `<label class="setting-row"><span><strong>${escapeHtml(agent.name)}</strong><small>${escapeHtml(agent.role)}</small></span><input type="checkbox" data-group-member="${agent.id}"/><span class="switch"></span></label>`).join('');
  $('#groupModal').hidden = false;
  $('#newGroupName').focus();
});
$('#closeModal').addEventListener('click', closeOverlays);
$('#cancelCreate').addEventListener('click', closeOverlays);
$('#confirmCreate').addEventListener('click', createAgent);
$('#closeGroupModal').addEventListener('click', closeOverlays);
$('#cancelGroupCreate').addEventListener('click', closeOverlays);
$('#confirmGroupCreate').addEventListener('click', createGroup);
$('#createModal').addEventListener('click', (event) => { if (event.target.id === 'createModal') closeOverlays(); });
$('#groupModal').addEventListener('click', (event) => { if (event.target.id === 'groupModal') closeOverlays(); });
document.addEventListener('keydown', (event) => {
  if (event.key === 'Escape') closeOverlays();
  if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') { event.preventDefault(); $('#searchButton').click(); }
});
$('#searchButton').addEventListener('click', () => {
  const name = window.prompt('搜索 Agent 或群聊');
  if (!name) return;
  if (bootstrap.ui.assistant_name.includes(name.trim())) return selectConversation('assistant');
  const found = [...agents, ...groups].find((item) => item.name.includes(name.trim()) || item.role.includes(name.trim()));
  if (found) selectConversation(found.id); else showToast('没有找到相关对话');
});
$('#attachButton').addEventListener('click', () => showToast('附件功能尚未接入'));
$('#chatMore').addEventListener('click', () => showToast(`当前模型模式：${bootstrap.model_provider}`));

(async () => {
  try {
    clientConfig = await (await fetch('/config.json')).json();
    await refresh();
    connectEvents();
  } catch (error) { $('#chatBody').innerHTML = `<div class="empty-state">无法连接后端：${escapeHtml(error.message)}</div>`; }
})();
