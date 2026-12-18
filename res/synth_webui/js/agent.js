(function(){
'use strict';

// compute base URL for API calls
const _apiBase = (window.__getApiBase && window.__getApiBase()) || '';
let _selectedAgentTaskId = null;

// True when the user currently has a (non-collapsed) text selection whose
// anchor lives inside `el`. Periodic refreshes must NOT rewrite innerHTML while
// this is true, otherwise the DOM nodes backing the selection are destroyed and
// the highlight vanishes the instant the user tries to copy.
function _userIsSelectingIn(el){
  if(!el) return false;
  const sel = window.getSelection && window.getSelection();
  if(!sel || sel.isCollapsed || sel.rangeCount === 0) return false;
  const node = sel.anchorNode;
  return !!(node && el.contains(node.nodeType === 1 ? node : node.parentNode));
}

// Replace `el`'s markup ONLY when it actually changed, and never while the user
// is selecting text inside it. This kills the flicker/scroll-jump caused by the
// 5s poll blindly rewriting identical HTML on every tick, and lets the user
// select/copy freely — the view still updates the moment real new content lands
// (and the deferred flag catches up once the selection is released).
// Returns true when the DOM was actually rewritten.
function _renderIfChanged(el, html){
  if(!el) return false;
  if(el.__lastRenderedHtml === html) return false;
  if(_userIsSelectingIn(el)){
    el.__pendingRenderHtml = html;
    return false;
  }
  el.__pendingRenderHtml = null;
  el.__lastRenderedHtml = html;
  el.innerHTML = html;
  return true;
}

function _escapeHtml(value){
  return String(value == null ? '' : value)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

// Render the task status as either an animated 3-dot "thinking" indicator
// (while running) or a colour-coded text badge. Colours: failed=red,
// completed=green, pending=white (see agent.html <style>).
function _renderAgentStatus(status){
  const s = String(status || '').toLowerCase();
  if(s === 'running'){
    return '<span class="agent-typing" aria-label="running">'
      + '<span class="agent-dot"></span>'
      + '<span class="agent-dot"></span>'
      + '<span class="agent-dot"></span></span>';
  }
  const cls = (s === 'failed' || s === 'completed' || s === 'pending')
    ? `agent-status-${s}`
    : 'agent-status-other';
  return `<small class="${cls}">${_escapeHtml(status || '-')}</small>`;
}

// ── Conversation stream builders ──────────────────────────────────────────

function _bubble(role, text){
  return `<div class="agent-msg ${role}">${_escapeHtml(text)}</div>`;
}

// The call as the shell command line that would have produced it:
// `tool --key value`. This is what the agent actually ran, so it is always
// shown, never hidden behind the result.
function _formatToolCommand(name, args){
  const parts = [String(name || 'tool')];
  if(args && typeof args === 'object' && !Array.isArray(args)){
    for(const [key, value] of Object.entries(args)){
      if(value == null) continue;
      const text = typeof value === 'object' ? JSON.stringify(value) : String(value);
      const quoted = /^[A-Za-z0-9_@%+=:,./-]+$/.test(text)
        ? text
        : `'${text.replace(/'/g, `'\\''`)}'`;
      parts.push(`--${key}`, quoted);
    }
  }
  return parts.join(' ');
}

// Short results stay open so the stream reads as a session; long ones fold.
const _AGENT_TOOL_OPEN_MAX_CHARS = 400;
const _AGENT_TOOL_OPEN_MAX_LINES = 8;

// ── Sub-agents ────────────────────────────────────────────────────────────
// When an agent hands part of the work to a sub-agent (the spawn_drone tool),
// say so in the conversation: a card with the goal, its steps and its answer,
// instead of a bare tool row. The steps come from the sub-agent's own task and
// are cached so the 5s poll does not make the card flicker.
const _subTaskCache = {};

function _parseDroneResult(result){
  if(typeof result === 'string'){
    try{ return JSON.parse(result) || {}; }catch(e){ return { final_text: result }; }
  }
  return result && typeof result === 'object' ? result : {};
}

function _subTaskBodyHtml(task){
  const meta = Array.isArray(task.iterations_meta) ? task.iterations_meta : [];
  const output = task.output && typeof task.output === 'object' ? task.output : {};
  const parts = meta.map(renderTimelineEntry).filter(Boolean);
  if(output.final_text){
    parts.push(`<div class="agent-msg assistant"><strong>Sub-agent answer</strong>\n${_escapeHtml(output.final_text)}</div>`);
  }
  if(!parts.length){
    parts.push(`<div class="agent-tool-none">${task.status === 'running' ? 'working…' : 'no steps recorded'}</div>`);
  }
  return parts.join('');
}

function _subAgentCard(item){
  const goal = item.arguments && item.arguments.goal ? String(item.arguments.goal) : '';
  const res = _parseDroneResult(item.result);
  const id = res.task_id != null ? res.task_id : null;
  const ok = !!item.ok && !item.error && res.ok !== false;
  const badge = ok
    ? '<span class="agent-tool-badge ok">done</span>'
    : '<span class="agent-tool-badge err">error</span>';
  const label = id != null ? `Sub-agent #${_escapeHtml(String(id))}` : 'Sub-agent';
  const cached = id != null ? _subTaskCache[id] : null;
  let body = cached ? cached.html : '';
  if(!body){
    body = res.final_text
      ? `<div class="agent-msg assistant"><strong>Sub-agent answer</strong>\n${_escapeHtml(res.final_text)}</div>`
      : '<div class="agent-tool-none">…</div>';
  }
  const err = item.error ? `<div class="agent-tool-err">${_escapeHtml(item.error)}</div>` : '';
  const dataAttr = id != null ? ` data-subtask="${_escapeHtml(String(id))}"` : '';
  return `<details class="agent-tool agent-subagent"${dataAttr} open>
    <summary><span class="agent-tool-cmd-line" title="${_escapeHtml(goal)}">↳ ${label}: ${_escapeHtml(goal)}</span>${badge}</summary>
    <div class="agent-subagent-body">${body}</div>${err}
  </details>`;
}

// Fill each sub-agent card from its own task. Finished sub-agents are fetched
// once; running ones are refreshed on every poll.
async function _hydrateSubTasks(){
  const cards = document.querySelectorAll('#agent-conversation [data-subtask]');
  for(const card of cards){
    const id = card.getAttribute('data-subtask');
    const cached = _subTaskCache[id];
    if(cached && cached.status !== 'running') continue;
    try{
      const resp = await fetch(_apiBase + `/api/agent/tasks/${encodeURIComponent(id)}`);
      if(!resp.ok) continue;
      const task = await resp.json();
      const html = _subTaskBodyHtml(task);
      _subTaskCache[id] = { html, status: task.status };
      const body = card.querySelector('.agent-subagent-body');
      if(body && body.__lastHtml !== html && !_userIsSelectingIn(body)){
        body.__lastHtml = html;
        body.innerHTML = html;
      }
    }catch(e){ console.error(e); }
  }
}

function _toolRow(item){
  if(item && item.tool === 'spawn_drone') return _subAgentCard(item);
  const ok = !!item.ok && !item.error;
  const badge = ok
    ? '<span class="agent-tool-badge ok">ok</span>'
    : '<span class="agent-tool-badge err">error</span>';
  const command = _formatToolCommand(item.tool, item.arguments);
  const resultText = item.result != null
    ? (typeof item.result === 'object' ? JSON.stringify(item.result, null, 2) : String(item.result))
    : '';
  const short = resultText.length <= _AGENT_TOOL_OPEN_MAX_CHARS
    && resultText.split('\n').length <= _AGENT_TOOL_OPEN_MAX_LINES;
  const hasBody = !!(resultText || item.error);
  const outputPre = resultText ? `<pre class="agent-tool-out">${_escapeHtml(resultText)}</pre>` : '';
  const errBody = item.error ? `<div class="agent-tool-err">${_escapeHtml(item.error)}</div>` : '';
  const noOutput = hasBody ? '' : '<div class="agent-tool-none">(no output)</div>';
  return `<details class="agent-tool"${short ? ' open' : ''}>
    <summary><span class="agent-tool-cmd-line" title="${_escapeHtml(command)}">$ ${_escapeHtml(command)}</span>${badge}</summary>
    ${outputPre}${errBody}${noOutput}
  </details>`;
}

// Renders a single iterations_meta entry as one or more stream elements.
function renderTimelineEntry(entry){
  if(!entry || typeof entry !== 'object') return '';
  const role = entry.role || 'observation';
  const raw = entry.result ?? entry.actions_result ?? entry.content ?? entry;

  // Explicit human intervention typed via the composer.
  if(role === 'user_message'){
    const txt = typeof raw === 'string' ? raw : JSON.stringify(raw, null, 2);
    return _bubble('user', txt);
  }

  // The model's own text of a step: its thinking, not a message to anyone.
  if(role === 'assistant' && typeof raw === 'string'){
    return `<div class="agent-think"><span class="agent-think-label">Thinking</span>${_escapeHtml(raw)}</div>`;
  }
  // A reminder the loop gave the model.
  if(role === 'system' && typeof raw === 'string'){
    return `<div class="agent-note"><span class="agent-think-label">Loop</span>${_escapeHtml(raw)}</div>`;
  }

  // Tool result rows (array of {tool, ok, result, error}).
  if(Array.isArray(raw)){
    return raw.map(item=>{
      if(item && typeof item === 'object' && ('tool' in item || 'ok' in item || 'error' in item)){
        return _toolRow(item);
      }
      return `<div class="agent-msg assistant"><pre>${_escapeHtml(JSON.stringify(item, null, 2))}</pre></div>`;
    }).join('');
  }

  if(role === 'error'){
    const txt = typeof raw === 'string' ? raw : JSON.stringify(raw, null, 2);
    return _bubble('error', txt);
  }

  // Plain assistant reasoning / text.
  if(raw && typeof raw === 'object'){
    return `<div class="agent-msg assistant"><pre>${_escapeHtml(JSON.stringify(raw, null, 2))}</pre></div>`;
  }
  return _bubble('assistant', raw);
}

// Agent tab helpers (migrated from inline template)
async function fetchAgentTools(){
  try{
    const resp = await fetch(_apiBase + '/api/agent/tools');
    const data = await resp.json();
    const tools = data.tools || [];
    const container = document.getElementById('agent-tools-list');
    if(!container) return;
    if(!tools.length){
      _renderIfChanged(container, '<div class="card">No tools available.</div>');
      return;
    }
    const html = tools.map(t=>{
      const params = (t.parameters || []).map(p=>`${p.name}:${p.type}${p.required ? ' (required)' : ''}`).join(', ') || 'no-params';
      const effects = (t.external_effects || []).join(', ') || '-';
      return `<div class="card" style="margin-bottom:8px;">
        <div style="display:flex;justify-content:space-between;gap:8px;flex-wrap:wrap;">
          <div><strong>${t.name}</strong></div>
          <div><small>${t.source} | security:${t.security_level}</small></div>
        </div>
        <div style="margin-top:4px;"><small>${t.description || ''}</small></div>
        <div style="margin-top:6px;"><small><strong>params:</strong> ${params}</small></div>
        <div style="margin-top:4px;"><small><strong>effects:</strong> ${effects}</small></div>
      </div>`;
    }).join('');
    _renderIfChanged(container, html);
  }catch(e){
    console.error(e);
    const el = document.getElementById('agent-tools-list');
    if(el) el.innerText = 'Failed to load tools';
  }
}

async function runAgenticTurn(){
  const goalEl = document.getElementById('agent-goal-input');
  const engineEl = document.getElementById('agent-engine-input');
  const maxIterEl = document.getElementById('agent-max-iter-input');
  const timeoutEl = document.getElementById('agent-timeout-input');
  const out = document.getElementById('agent-run-result');

  if(!goalEl || !out) return;
  const prompt = (goalEl.value || '').trim();
  if(!prompt){
    out.innerHTML = '<div class="card">Insert a goal first.</div>';
    return;
  }

  out.innerHTML = '<div class="card">Running agentic turn...</div>';
  try{
    const payload = {
      prompt,
      engine: (engineEl && engineEl.value || '').trim() || undefined,
      max_iterations: maxIterEl ? parseInt(maxIterEl.value || '5', 10) : 5,
      timeout_seconds: timeoutEl ? parseInt(timeoutEl.value || '120', 10) : 120,
    };
    const resp = await fetch(_apiBase + '/api/agent/run', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(payload),
    });
    const data = await resp.json();
    if(!resp.ok){
      out.innerHTML = `<div class="card">Run failed: ${data.detail || resp.statusText}</div>`;
      return;
    }

    const result = data.result || {};
    const observations = result.observations || [];
    const obsHtml = observations.map(o=>`<div style="border-top:1px solid var(--border);padding:6px 0;">
      <div><strong>Iter ${o.iteration || '-'} - ${o.role || 'observation'}</strong></div>
      <pre style="white-space:pre-wrap;overflow:auto;">${JSON.stringify(o.content, null, 2)}</pre>
    </div>`).join('');

    out.innerHTML = `<div class="card">
      <div><strong>Stop reason:</strong> ${result.stop_reason || '-'}</div>
      <div><strong>Iterations:</strong> ${result.iterations || 0}</div>
      <div style="margin-top:8px;"><strong>Final text:</strong></div>
      <pre style="white-space:pre-wrap;overflow:auto;">${result.final_text || ''}</pre>
      <div style="margin-top:8px;"><strong>Observations:</strong></div>
      ${obsHtml || '<div>No observations</div>'}
    </div>`;

    fetchAgentTasks();
  }catch(e){
    console.error(e);
    out.innerHTML = '<div class="card">Run failed due to network/runtime error.</div>';
  }
}

async function fetchAgentTasks(){
  try{
    const resp = await fetch(_apiBase + '/api/agent/tasks');
    const data = await resp.json();
    const list = data.tasks || [];
    const container = document.getElementById('agent-tasks-list');
    if(!container) return;
    if(!list.length){
      _renderIfChanged(container, '<div class="card">No agent tasks found.</div>');
      const emptyClear = document.getElementById('agent-clear-failed-btn');
      if(emptyClear) emptyClear.style.display = 'none';
      _renderLiveStrip({status: ''});
      const conv = document.getElementById('agent-conversation');
      if(conv) _renderIfChanged(conv, '<div class="agent-empty">No task selected.</div>');
      const meta = document.getElementById('agent-task-meta');
      if(meta) meta.textContent = 'No task selected.';
      _selectedAgentTaskId = null;
      return;
    }

    const failedCount = list.filter(t => String(t.status || '').toLowerCase() === 'failed').length;
    const clearBtn = document.getElementById('agent-clear-failed-btn');
    if(clearBtn){
      clearBtn.style.display = failedCount ? '' : 'none';
      clearBtn.textContent = `Clear failed (${failedCount})`;
    }
    const ids = new Set(list.map(t => String(t.id)));
    if(_selectedAgentTaskId == null || !ids.has(_selectedAgentTaskId)){
      _selectedAgentTaskId = String(list[0].id);
    }

    const html = list.map(t=>{
      const idStr = String(t.id);
      const isSelected = idStr === _selectedAgentTaskId;
      const when = t.created_at ? new Date(t.created_at).toLocaleString() : '';
      // Where the task came from, so two tasks from one message are not a mystery.
      const origin = t.parent_task_id != null
        ? `↳ sub-agent of #${t.parent_task_id}`
        : (t.source === 'web_search' ? 'from a web search' : (t.source || ''));
      const subtitle = origin ? `${origin} · ${when}` : when;
      const label = t.name ? _escapeHtml(t.name) : `<small>Task</small>`;
      const nameAttr = t.name ? _escapeHtml(t.name) : '';
      return `<div class="agent-task-row">
        <button type="button" data-agent-task-id="${idStr}" class="agent-task-card${isSelected ? ' selected' : ''}">
          <div class="agent-task-title"><strong>#${t.id}</strong> ${label}</div>
          <div class="agent-task-sub">
            <span class="agent-task-when">${_escapeHtml(subtitle)}</span>
            <span class="agent-card-status">${_renderTaskState(t)}</span>
          </div>
        </button>
        <div class="agent-task-tools">
          <button type="button" class="agent-btn agent-icon-btn neutral" data-agent-task-rename="${idStr}" data-agent-task-name="${nameAttr}" title="Rename this task">✏️</button>
          <button type="button" class="agent-btn agent-icon-btn danger" data-agent-task-delete="${idStr}" title="Delete this task">🗑</button>
        </div>
      </div>`;
    }).join('');

    // Only (re)bind click handlers when the list markup actually changed. When
    // the poll re-fetches identical tasks, the DOM (and its existing listeners)
    // is left untouched, so an in-progress text selection survives.
    const listChanged = _renderIfChanged(container, html);
    if(listChanged){
      container.querySelectorAll('[data-agent-task-id]').forEach(btn=>{
        btn.addEventListener('click', ()=>{
          const id = parseInt(btn.getAttribute('data-agent-task-id') || '', 10);
          if(!Number.isFinite(id)) return;
          _selectedAgentTaskId = String(id);
          fetchAgentTasks();
          loadAgentTask(id);
        });
      });

      container.querySelectorAll('[data-agent-task-rename]').forEach(btn=>{
        btn.addEventListener('click', (ev)=>{
          ev.stopPropagation();
          const id = parseInt(btn.getAttribute('data-agent-task-rename') || '', 10);
          if(!Number.isFinite(id)) return;
          renameAgentTask(id, btn.getAttribute('data-agent-task-name') || '');
        });
      });

      container.querySelectorAll('[data-agent-task-delete]').forEach(btn=>{
        btn.addEventListener('click', (ev)=>{
          ev.stopPropagation();
          const id = parseInt(btn.getAttribute('data-agent-task-delete') || '', 10);
          if(!Number.isFinite(id)) return;
          deleteAgentTask(id);
        });
      });
    }

    if(_selectedAgentTaskId != null){
      loadAgentTask(_selectedAgentTaskId);
    }
  }catch(e){ console.error(e); const el = document.getElementById('agent-tasks-list'); if (el) el.innerText = 'Failed to load agent tasks'; }
}

// ── Selected task: linear conversation stream ─────────────────────────────

// Distance from the bottom (px) within which we still consider the user
// "pinned" to the latest content and are allowed to auto-scroll.
const _AGENT_SCROLL_STICK_THRESHOLD = 60;

// True when the user is at (or very near) the bottom of the conversation.
// Used to decide whether a re-render should keep following new content or
// leave the scroll position alone so the user can read earlier messages.
function _isConversationNearBottom(conv){
  if(!conv) return true;
  const distance = conv.scrollHeight - conv.scrollTop - conv.clientHeight;
  return distance <= _AGENT_SCROLL_STICK_THRESHOLD;
}

// Auto-scroll to the bottom ONLY if the user was already near the bottom.
// While the agent runs, re-renders would otherwise keep yanking the view
// back down and prevent the user from scrolling up to read earlier steps.
function _scrollConversationToBottom(force){
  const conv = document.getElementById('agent-conversation');
  if(!conv) return;
  if(force || _isConversationNearBottom(conv)){
    conv.scrollTop = conv.scrollHeight;
  }
}

async function loadAgentTask(id){
  try{
    const resp = await fetch(_apiBase + `/api/agent/tasks/${id}`);
    const conv = document.getElementById('agent-conversation');
    const metaBar = document.getElementById('agent-task-meta');
    if(!conv) return;
    if(!resp.ok){
      conv.innerHTML = '<div class="agent-empty">Failed to fetch task.</div>';
      return;
    }
    const data = await resp.json();

    const iterationsMeta = Array.isArray(data.iterations_meta) ? data.iterations_meta : [];
    const output = data.output && typeof data.output === 'object' ? data.output : {};
    const finalText = output.final_text || '';
    const stopReason = output.stop_reason || '-';
    const status = data.status || '-';
    const createdAt = data.created_at ? new Date(data.created_at).toLocaleString() : '-';
    const goal = (data.input && data.input.goal) || '';

    const actionsExecuted = Number.isFinite(output.actions_executed) ? output.actions_executed : null;

    // Slim meta bar. A ``pending`` task (ran out of iterations) gets a
    // "Continue" button; a ``failed`` task gets a "Retry" button; a
    // ``completed`` task gets none. Both actions relaunch the SAME task.
    if(metaBar){
      let actionBtn = '';
      if(status === 'pending'){
        const done = actionsExecuted != null ? actionsExecuted : '?';
        actionBtn = `<button type="button" class="agent-btn agent-continue-btn" onclick="continueAgentTask(${Number(data.id)})" title="Grant another batch of iterations">▶ Continue (${_escapeHtml(String(done))} actions so far)</button>`;
      } else if(status === 'failed'){
        actionBtn = `<button type="button" class="agent-btn agent-retry-btn" onclick="retryAgentTask(${Number(data.id)})" title="Relaunch this task from where it failed">↻ Retry</button>`;
      }
      metaBar.innerHTML = `
        <span>Task <strong>#${_escapeHtml(String(data.id))}</strong></span>
        <span>status ${_renderAgentStatus(status)}</span>
        <span>stop <strong>${_escapeHtml(stopReason)}</strong></span>
        <span>${_escapeHtml(createdAt)}</span>
        ${actionBtn}`;
    }

    _renderLiveStrip(data);

    const parts = [];

    // Goal bubble — shown ONCE at the top of the stream, never repeated per step.
    if(goal){
      parts.push(`<div class="agent-msg user">${_escapeHtml(goal)}</div>`);
    }

    // Reasoning / tool timeline, folded into "Worked for ..." like a chat app does;
    // it stays open while the task runs so the steps can be followed live. A message the
    // person typed stays outside the fold.
    const stepHtml = [];
    const flush = () => { if(stepHtml.length) parts.push(_workedBlock(stepHtml.splice(0), data, status)); };
    for(const entry of iterationsMeta){
      if(entry && entry.role === 'user_message'){
        flush();
        const typed = renderTimelineEntry(entry);
        if(typed) parts.push(typed);
        continue;
      }
      const raw = entry ? (entry.result ?? entry.actions_result ?? entry.content) : null;
      if(Array.isArray(raw)){
        // One tool call at a time: what the synth wrote to a chat is a message, the rest is work.
        for(const item of raw){
          if(_isSentMessage(item)){ flush(); parts.push(_sentMessage(item)); }
          else{
            const row = renderTimelineEntry({...entry, result: [item]});
            if(row) stepHtml.push(row);
          }
        }
        continue;
      }
      const rendered = renderTimelineEntry(entry);
      if(rendered) stepHtml.push(rendered);
    }
    flush();

    // Final answer bubble.
    if(finalText){
      parts.push(`<div class="agent-msg assistant">${_escapeHtml(finalText)}</div>`);
    }

    // The total time belongs to the last block only; the earlier ones are just "Steps".
    let lastWorked = -1;
    parts.forEach((h, idx) => { if(h.startsWith('<details class="agent-worked"')) lastWorked = idx; });
    parts.forEach((h, idx) => {
      if(idx !== lastWorked && h.startsWith('<details class="agent-worked"')){
        parts[idx] = h.replace(/<summary>(?:Worked|Working)[^<]*<\/summary>/, '<summary>Steps</summary>');
      }
    });

    const failure = _failureBlock(data, iterationsMeta, output);
    if(failure) parts.push(failure);

    if(!parts.length){
      parts.push('<div class="agent-empty">No steps captured for this task yet.</div>');
    }

    // Capture whether the user was pinned to the bottom BEFORE we replace the
    // HTML (which resets scrollTop). Only re-follow new content if they were.
    const wasNearBottom = _isConversationNearBottom(conv);
    // Rewrite the stream ONLY when the content changed and the user is not
    // mid-selection. Blindly rewriting identical HTML on every 5s poll is what
    // made the pane feel like it was constantly "refreshing" and wiped any text
    // the user was trying to select or copy.
    const changed = _renderIfChanged(conv, parts.join(''));

    _hydrateSubTasks();
    if(changed && wasNearBottom) _scrollConversationToBottom(true);
  }catch(e){ console.error(e); }
}


// ── What is it doing right now ────────────────────────────────────────────

const _PHASE_LABEL = {
  waiting: 'Waiting for the model',
  thinking: 'Thinking',
  tool: 'Running a command',
};

function _duration(seconds){
  const n = Math.max(0, Math.round(Number(seconds) || 0));
  if(n < 60) return `${n}s`;
  const m = Math.floor(n / 60);
  if(m < 60) return `${m}m ${n % 60}s`;
  return `${Math.floor(m / 60)}h ${m % 60}m`;
}

// One short state for the task list: dots + what it is doing, or the plain status.
function _renderTaskState(t){
  if(String(t.status || '').toLowerCase() !== 'running') return _renderAgentStatus(t.status);
  if(t.activity){
    const phase = t.activity.phase || 'thinking';
    const label = phase === 'tool' ? 'running a command' : (phase === 'waiting' ? 'waiting for the model' : 'thinking');
    return `${_renderAgentStatus('running')} <small>${_escapeHtml(label)} · ${_escapeHtml(_duration(t.activity.phase_seconds))}</small>`;
  }
  return '<small class="agent-status-failed">stalled</small>';
}

// The strip above the conversation: what the selected task is doing right now.
function _renderLiveStrip(data){
  const el = document.getElementById('agent-live');
  if(!el) return;
  if(String(data.status || '').toLowerCase() !== 'running'){
    el.style.display = 'none';
    el.innerHTML = '';
    return;
  }
  let html;
  const act = data.activity;
  if(act){
    const phase = act.phase || 'thinking';
    const step = (act.iteration != null)
      ? `step ${act.iteration}${act.max_iterations ? ' of ' + act.max_iterations : ''}`
      : '';
    const meta = [step, `${_duration(act.phase_seconds)} in this phase`, `${_duration(act.running_seconds)} since it started`]
      .filter(Boolean).join(' · ');
    const detail = act.detail
      ? `<div class="agent-live-detail">${phase === 'tool' ? '$ ' : ''}${_escapeHtml(act.detail)}</div>` : '';
    html = `${_renderAgentStatus('running')}
      <div class="agent-live-body">
        <div class="agent-live-title">${_escapeHtml(_PHASE_LABEL[phase] || phase)} <span class="agent-live-badge ${_escapeHtml(phase)}">${_escapeHtml(phase)}</span></div>
        <div class="agent-live-meta">${_escapeHtml(meta)}</div>
        ${detail}
      </div>`;
    el.className = `agent-live ${phase}`;
  }else{
    const idle = data.idle_seconds != null ? ` It has not changed for ${_duration(data.idle_seconds)}.` : '';
    html = `<div class="agent-live-body">
      <div class="agent-live-title">Stalled <span class="agent-live-badge stalled">stalled</span></div>
      <div class="agent-live-meta">The task is marked running, but nothing is executing it any more (the server was probably restarted, or the loop ended without closing it).${_escapeHtml(idle)}</div>
    </div>`;
    el.className = 'agent-live stalled';
  }
  el.innerHTML = html;
  el.style.display = 'flex';
}

// What the synth wrote to a chat with the outbound action is a message to a person.
function _isSentMessage(item){
  return !!(item && typeof item === 'object' && item.tool === 'send_message'
    && item.ok && !item.error && item.arguments
    && typeof item.arguments.text === 'string' && item.arguments.text.trim());
}

function _sentMessage(item){
  const args = item.arguments || {};
  const to = args.interface_path ? `<div class="agent-msg-to">to ${_escapeHtml(String(args.interface_path))}</div>` : '';
  return `<div class="agent-msg assistant sent">${to}${_escapeHtml(args.text)}</div>`;
}

// Why a task stopped, in words. The loop records a stop reason; nothing is parsed from text.
const _STOP_REASON = {
  timeout: 'The model did not answer within the time limit.',
  empty_response: 'The model kept returning an empty reply.',
  engine_error: 'The engine returned an error.',
  malformed_response: "The model's reply could not be understood.",
  interrupted_by_restart: 'The task was interrupted: the server restarted while it was running.',
  delivery_failed: 'The answer could not be delivered to the chat.',
  max_iterations: 'The task ran out of steps before it finished.',
  paused_max_iterations: 'The task ran out of steps and was paused.',
  paused_timeout: 'The task ran out of time and was paused.',
  paused_engine_unresponsive: 'The engine stopped answering, so the task was paused. Continue it once the engine is back.',
};

function _failureBlock(data, iterationsMeta, output){
  const status = String(data.status || '').toLowerCase();
  const stop = String((output && output.stop_reason) || (data.output && data.output.stop_reason) || '');
  if(status !== 'failed') return '';
  const reason = _STOP_REASON[stop] || (stop ? `It stopped with “${stop}”.` : 'The task failed and left no reason.');
  // The last error the loop recorded says what actually went wrong.
  let detail = '';
  for(let i = iterationsMeta.length - 1; i >= 0; i--){
    const e = iterationsMeta[i];
    if(e && e.role === 'error'){
      detail = typeof e.result === 'string' ? e.result : JSON.stringify(e.result, null, 2);
      break;
    }
  }
  const more = detail
    ? `<details class="agent-fail-detail"><summary>Details</summary><pre>${_escapeHtml(detail.slice(0, 1500))}</pre></details>` : '';
  return `<div class="agent-fail"><div class="agent-fail-title">Failed</div>
    <div>${_escapeHtml(reason)}</div>${more}</div>`;
}

// "Worked for 2m 27s": how long the task took, with its steps inside.
function _workedBlock(items, data, status){
  const running = String(status || '').toLowerCase() === 'running';
  const start = data.created_at ? new Date(data.created_at).getTime() : NaN;
  const end = running ? Date.now() : (data.updated_at ? new Date(data.updated_at).getTime() : NaN);
  const span = (Number.isFinite(start) && Number.isFinite(end) && end >= start)
    ? ` for ${_duration((end - start) / 1000)}` : '';
  const label = running ? `Working${span}` : `Worked${span}`;
  return `<details class="agent-worked"${running ? ' open' : ''}>
    <summary>${_escapeHtml(label)}</summary>
    <div class="agent-worked-body">${items.join('')}</div>
  </details>`;
}

async function clearFailedAgentTasks(){
  if(!window.confirm('Delete every failed agent task? This cannot be undone.')) return;
  const btn = document.getElementById('agent-clear-failed-btn');
  if(btn) btn.disabled = true;
  try{
    const resp = await fetch(_apiBase + '/api/agent/tasks/clear-failed', {method:'POST'});
    if(!resp.ok){ console.error('Failed to clear failed agent tasks', resp.status); return; }
    _selectedAgentTaskId = null;
    await fetchAgentTasks();
  }catch(e){ console.error(e); }
  finally{ if(btn) btn.disabled = false; }
}

async function deleteAgentTask(id){
  if(!window.confirm(`Delete agent task #${id}? This cannot be undone.`)) return;
  try{
    const resp = await fetch(_apiBase + `/api/agent/tasks/${id}`, {method:'DELETE'});
    if(!resp.ok){ console.error('Failed to delete agent task', id, resp.status); return; }
    if(String(_selectedAgentTaskId) === String(id)) _selectedAgentTaskId = null;
    await fetchAgentTasks();
  }catch(e){ console.error(e); }
}

async function renameAgentTask(id, currentName){
  const next = window.prompt(`Rename task #${id} (leave empty to clear):`, currentName || '');
  if(next === null) return; // cancelled
  try{
    const resp = await fetch(_apiBase + `/api/agent/tasks/${id}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name: next.trim() }),
    });
    if(!resp.ok){ console.error('Failed to rename agent task', id, resp.status); return; }
    await fetchAgentTasks();
  }catch(e){ console.error(e); }
}

// ── Composer: send a user message into the task timeline ──────────────────

function _autoGrow(el){
  if(!el) return;
  el.style.height = 'auto';
  el.style.height = Math.min(el.scrollHeight, 140) + 'px';
}

async function sendTaskMessage(){
  const input = document.getElementById('agent-msg-input');
  const btn = document.getElementById('agent-send-btn');
  if(!input) return;
  const text = (input.value || '').trim();
  if(!text) return;
  if(_selectedAgentTaskId == null){
    console.warn('No task selected; cannot send message.');
    return;
  }
  if(btn) btn.disabled = true;
  try{
    const resp = await fetch(_apiBase + `/api/agent/tasks/${_selectedAgentTaskId}/message`, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({text}),
    });
    if(!resp.ok){
      const data = await resp.json().catch(()=>({}));
      console.error('Send failed', data.detail || resp.statusText);
      return;
    }
    input.value = '';
    _autoGrow(input);
    await loadAgentTask(_selectedAgentTaskId);
  }catch(e){
    console.error('Send failed', e);
  }finally{
    if(btn) btn.disabled = false;
  }
}

// ── Continue: resume a paused (pending) task for another iteration batch ──

async function continueAgentTask(id){
  const taskId = id != null ? id : _selectedAgentTaskId;
  if(taskId == null) return;
  const btn = document.querySelector('.agent-continue-btn');
  if(btn){ btn.disabled = true; btn.textContent = '▶ Continuing…'; }
  try{
    const resp = await fetch(_apiBase + `/api/agent/tasks/${taskId}/continue`, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({}),
    });
    if(!resp.ok){
      const data = await resp.json().catch(()=>({}));
      console.error('Continue failed', data.detail || resp.statusText);
      if(btn){ btn.disabled = false; btn.textContent = '▶ Continue'; }
      return;
    }
    await loadAgentTask(taskId);
    await fetchAgentTasks();
  }catch(e){
    console.error('Continue failed', e);
    if(btn){ btn.disabled = false; btn.textContent = '▶ Continue'; }
  }
}

async function retryAgentTask(id){
  const taskId = id != null ? id : _selectedAgentTaskId;
  if(taskId == null) return;
  const btn = document.querySelector('.agent-retry-btn');
  if(btn){ btn.disabled = true; btn.textContent = '↻ Retrying…'; }
  try{
    const resp = await fetch(_apiBase + `/api/agent/tasks/${taskId}/retry`, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({}),
    });
    if(!resp.ok){
      const data = await resp.json().catch(()=>({}));
      console.error('Retry failed', data.detail || resp.statusText);
      if(btn){ btn.disabled = false; btn.textContent = '↻ Retry'; }
      return;
    }
    await loadAgentTask(taskId);
    await fetchAgentTasks();
  }catch(e){
    console.error('Retry failed', e);
    if(btn){ btn.disabled = false; btn.textContent = '↻ Retry'; }
  }
}

// Keep compatibility with inline onclick handlers rendered in template strings.
window.deleteAgentTask = deleteAgentTask;
window.renameAgentTask = renameAgentTask;
window.sendTaskMessage = sendTaskMessage;
window.continueAgentTask = continueAgentTask;
window.retryAgentTask = retryAgentTask;
window.clearFailedAgentTasks = clearFailedAgentTasks;
// Used by the Queue tab: open the Agent tab on this task.
window.SynthWebUI = window.SynthWebUI || {};
window.SynthWebUI.selectAgentTask = function(id){
  _selectedAgentTaskId = String(id);
  try{ fetchAgentTasks(); }catch(e){ console.error(e); }
};

// Expose for loader
window.SynthWebUI = window.SynthWebUI || {};
window.SynthWebUI.initAgentTab = function(){
  // Initial load and periodic refreshes
  try{
    fetchAgentTools();
    fetchAgentTasks();

    const layout = document.getElementById('agent-legacy-layout');
    if(layout){
      const resizer = document.getElementById('agent-col-resizer');
      const LS_KEY = 'synth.agent.leftPaneWidth';
      const MIN_LEFT = 200;   // px
      const MIN_RIGHT = 320;  // px reserved for the detail pane

      const isNarrow = ()=> window.innerWidth < 900;

      const applyLayout = ()=>{
        if(isNarrow()){
          layout.style.gridTemplateColumns = '1fr';
          if(resizer) resizer.style.display = 'none';
          return;
        }
        if(resizer) resizer.style.display = '';
        const stored = parseFloat(localStorage.getItem(LS_KEY) || '');
        if(stored && !Number.isNaN(stored)){
          const maxLeft = Math.max(MIN_LEFT, layout.clientWidth - MIN_RIGHT - 6);
          const w = Math.min(Math.max(stored, MIN_LEFT), maxLeft);
          layout.style.setProperty('--agent-left-w', w + 'px');
        }else{
          layout.style.removeProperty('--agent-left-w');
        }
      };
      applyLayout();
      window.addEventListener('resize', applyLayout);

      if(resizer && !resizer.__agentBound){
        let dragging = false;
        const onMove = (ev)=>{
          if(!dragging) return;
          const rect = layout.getBoundingClientRect();
          const clientX = (ev.touches && ev.touches[0]) ? ev.touches[0].clientX : ev.clientX;
          let w = clientX - rect.left;
          const maxLeft = Math.max(MIN_LEFT, layout.clientWidth - MIN_RIGHT - 6);
          w = Math.min(Math.max(w, MIN_LEFT), maxLeft);
          layout.style.setProperty('--agent-left-w', w + 'px');
          if(ev.cancelable) ev.preventDefault();
        };
        const onUp = ()=>{
          if(!dragging) return;
          dragging = false;
          resizer.classList.remove('dragging');
          document.body.classList.remove('agent-col-resizing');
          const cur = layout.style.getPropertyValue('--agent-left-w');
          const px = parseFloat(cur);
          if(px && !Number.isNaN(px)) localStorage.setItem(LS_KEY, String(Math.round(px)));
          document.removeEventListener('mousemove', onMove);
          document.removeEventListener('mouseup', onUp);
          document.removeEventListener('touchmove', onMove);
          document.removeEventListener('touchend', onUp);
        };
        const onDown = (ev)=>{
          if(isNarrow()) return;
          dragging = true;
          resizer.classList.add('dragging');
          document.body.classList.add('agent-col-resizing');
          document.addEventListener('mousemove', onMove);
          document.addEventListener('mouseup', onUp);
          document.addEventListener('touchmove', onMove, {passive:false});
          document.addEventListener('touchend', onUp);
          if(ev.cancelable) ev.preventDefault();
        };
        resizer.addEventListener('mousedown', onDown);
        resizer.addEventListener('touchstart', onDown, {passive:false});
        resizer.__agentBound = true;
      }
    }

    const runBtn = document.getElementById('agent-run-btn');
    if(runBtn && !runBtn.__agentBound){
      runBtn.addEventListener('click', runAgenticTurn);
      runBtn.__agentBound = true;
    }

    // Composer bindings: Send button + Enter-to-send (Shift+Enter = newline).
    const sendBtn = document.getElementById('agent-send-btn');
    if(sendBtn && !sendBtn.__agentBound){
      sendBtn.addEventListener('click', sendTaskMessage);
      sendBtn.__agentBound = true;
    }
    const msgInput = document.getElementById('agent-msg-input');
    if(msgInput && !msgInput.__agentBound){
      msgInput.addEventListener('keydown', (ev)=>{
        if(ev.key === 'Enter' && !ev.shiftKey){
          ev.preventDefault();
          sendTaskMessage();
        }
      });
      msgInput.addEventListener('input', ()=>_autoGrow(msgInput));
      msgInput.__agentBound = true;
    }

    window.__synth_agent_tasks_timer = setInterval(fetchAgentTasks, 3000);
    window.__synth_agent_tools_timer = setInterval(fetchAgentTools, 15000);
  }catch(e){ console.error('initAgentTab failed', e); }
};

})();
