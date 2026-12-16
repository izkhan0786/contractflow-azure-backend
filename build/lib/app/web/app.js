const $ = (id) => document.getElementById(id);
const state = { token: null, teams: [], team: null, refreshTimer: null };
const prefix = () => `/teams/${encodeURIComponent(state.team)}`;

function notice(message, error = false) {
  const box = $('notice');
  box.textContent = message;
  box.classList.toggle('error', error);
  box.hidden = !message;
}
function node(tag, className, content) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (content !== undefined) element.textContent = String(content);
  return element;
}
function clearList(id, emptyMessage) {
  const list = $(id);
  list.replaceChildren();
  list.classList.add('empty');
  if (emptyMessage) list.textContent = emptyMessage;
  return list;
}
function setBusy(button, busy) {
  button.disabled = busy;
  button.setAttribute('aria-busy', String(busy));
}
async function request(path, options = {}) {
  const headers = new Headers(options.headers || {});
  if (state.token) headers.set('Authorization', `Bearer ${state.token}`);
  if (options.body && !(options.body instanceof FormData)) headers.set('Content-Type', 'application/json');
  const response = await fetch(path, { ...options, headers, cache: 'no-store' });
  if (!response.ok) {
    let message = `Request failed (${response.status})`;
    try { const data = await response.json(); message = data.message || data.detail || message; } catch {}
    if (response.status === 401) signOut();
    throw new Error(message);
  }
  return response.status === 204 ? null : response.json();
}
async function checkHealth() {
  try {
    await request('/health/ready');
    $('connection').textContent = 'API connected';
    $('connection').classList.remove('bad');
  } catch {
    $('connection').textContent = 'API unavailable';
    $('connection').classList.add('bad');
  }
}
function signOut() {
  state.token = null;
  state.team = null;
  state.teams = [];
  if (state.refreshTimer) clearInterval(state.refreshTimer);
  state.refreshTimer = null;
  $('password').value = '';
  $('login-panel').hidden = false;
  $('workspace').hidden = true;
  $('logout').hidden = true;
}
async function signIn(event) {
  event.preventDefault();
  const button = event.submitter;
  setBusy(button, true);
  try {
    const data = await request('/auth/token', { method: 'POST', body: JSON.stringify({ email: $('email').value.trim(), password: $('password').value }) });
    state.token = data.access_token;
    state.teams = await request('/teams');
    if (!state.teams.length) throw new Error('This account has no team membership. Ask an administrator to grant access.');
    $('team-select').replaceChildren(...state.teams.map(team => {
      const option = node('option', '', `${team.name} · ${team.role}`);
      option.value = team.id;
      return option;
    }));
    state.team = state.teams[0].id;
    $('login-panel').hidden = true;
    $('workspace').hidden = false;
    $('logout').hidden = false;
    notice('Signed in. Select a team to view its work.');
    await refreshAll();
    state.refreshTimer = setInterval(() => { if (state.team) refreshAll(true); }, 10000);
  } catch (error) { notice(error.message, true); }
  finally { setBusy(button, false); }
}
function itemHeader(title, status, meta = '') {
  const item = node('article', 'item');
  const head = node('div', 'item-head');
  head.append(node('span', 'item-title', title), node('span', `badge ${status}`, status));
  item.append(head);
  if (meta) item.append(node('div', 'item-meta', meta));
  return item;
}
function renderDocuments(documents) {
  const list = clearList('documents', documents.length ? '' : 'No documents yet.');
  if (documents.length) list.classList.remove('empty');
  documents.forEach(doc => {
    const item = itemHeader(doc.filename, doc.status, `${Math.round(doc.size_bytes / 1024)} KB · ${new Date(doc.created_at).toLocaleString()}`);
    const actions = node('div', 'document-actions');
    const download = node('button', 'subtle', 'Download original ↓');
    download.type = 'button';
    download.addEventListener('click', async () => {
      try {
        const response = await fetch(`${prefix()}/documents/${doc.id}/download`, { headers: { Authorization: `Bearer ${state.token}` }, cache: 'no-store' });
        if (!response.ok) throw new Error(`Download failed (${response.status})`);
        const url = URL.createObjectURL(await response.blob());
        const link = node('a'); link.href = url; link.download = doc.filename; link.click();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
      } catch (error) { notice(error.message, true); }
    });
    actions.append(download);
    if (doc.status === 'failed' && ['admin', 'author'].includes(state.teams.find(team => team.id === state.team)?.role)) {
      const retry = node('button', 'subtle', 'Retry processing');
      retry.type = 'button';
      retry.addEventListener('click', async () => {
        try { await request(`${prefix()}/documents/${doc.id}/retry`, { method: 'POST' }); notice('Document requeued.'); await refreshAll(); }
        catch (error) { notice(error.message, true); }
      });
      actions.append(retry);
    }
    item.append(actions);
    if (doc.error_code) item.append(node('p', '', `Processing error: ${doc.error_code}`));
    list.append(item);
  });
  $('document-count').textContent = documents.length;
  $('ready-count').textContent = documents.filter(doc => doc.status === 'ready').length;
}
function renderDrafts(drafts) {
  const list = clearList('drafts', drafts.length ? '' : 'No drafts yet.');
  if (drafts.length) list.classList.remove('empty');
  const role = state.teams.find(team => team.id === state.team)?.role;
  drafts.forEach(draft => {
    const item = itemHeader(draft.question, draft.status, `${draft.citations.length} citation${draft.citations.length === 1 ? '' : 's'} · ${new Date(draft.created_at).toLocaleString()}`);
    item.append(node('p', '', draft.reply || 'No supported answer was generated.'));
    draft.citations.forEach(citation => item.append(node('div', 'citation', `${citation.location} · ${citation.quote || citation.excerpt}`)));
    if (draft.low_confidence) item.append(node('p', '', `Low confidence: ${draft.confidence_reasons.join(', ') || 'manual review required'}`));
    if (draft.status === 'pending' && ['admin', 'reviewer'].includes(role)) {
      const controls = node('div', 'review-controls');
      const note = node('input'); note.placeholder = 'Review note (at least 3 characters)'; note.setAttribute('aria-label', 'Review note');
      const label = node('label'); const check = node('input'); check.type = 'checkbox'; label.append(check, node('span', '', 'I checked the original source and acknowledge low confidence'));
      const buttons = node('div', 'buttons');
      for (const decision of ['approved', 'rejected']) {
        const button = node('button', decision === 'approved' ? 'primary' : 'reject', decision === 'approved' ? 'Approve' : 'Reject');
        button.type = 'button';
        button.addEventListener('click', async () => {
          if (note.value.trim().length < 3) { notice('Enter a review note of at least 3 characters.', true); return; }
          if (decision === 'approved' && draft.low_confidence && !check.checked) { notice('Acknowledge low confidence after checking the source.', true); return; }
          setBusy(button, true);
          try {
            await request(`${prefix()}/drafts/${draft.id}/review`, { method: 'POST', body: JSON.stringify({ decision, note: note.value.trim(), acknowledge_low_confidence: check.checked }) });
            notice(`Draft ${decision}.`); await refreshAll();
          } catch (error) { notice(error.message, true); }
          finally { setBusy(button, false); }
        });
        buttons.append(button);
      }
      controls.append(note, label, buttons); item.append(controls);
    }
    list.append(item);
  });
  $('pending-count').textContent = drafts.filter(d => d.status === 'pending').length;
  $('approved-count').textContent = drafts.filter(d => d.status === 'approved').length;
}
function renderAudit(events) {
  const list = clearList('audit', events.length ? '' : 'No audit events yet, or your role cannot view them.');
  if (events.length) list.classList.remove('empty');
  events.slice(0, 20).forEach(event => list.append(itemHeader(event.action, String(event.outcome || 'recorded').toLowerCase(), new Date(event.created_at).toLocaleString())));
}
async function refreshAll(silent = false) {
  if (!state.team) return;
  $('team-title').textContent = state.teams.find(team => team.id === state.team)?.name || 'Your team';
  try {
    const [documents, drafts] = await Promise.all([request(`${prefix()}/documents`), request(`${prefix()}/drafts`)]);
    renderDocuments(documents); renderDrafts(drafts);
    const role = state.teams.find(team => team.id === state.team)?.role;
    $('upload-form').hidden = !['admin', 'author'].includes(role);
    $('draft-form').hidden = !['admin', 'author'].includes(role);
    if (role === 'admin') { renderAudit(await request(`${prefix()}/audit`)); }
    else { renderAudit([]); }
  } catch (error) { if (!silent) notice(error.message, true); }
}
async function upload(event) {
  event.preventDefault(); const button = event.submitter; const file = $('document-file').files[0]; if (!file) return;
  setBusy(button, true);
  try {
    const form = new FormData(); form.append('file', file);
    await request(`${prefix()}/documents`, { method: 'POST', body: form });
    $('document-file').value = ''; notice('Document queued. Processing status refreshes automatically.'); await refreshAll();
  } catch (error) { notice(error.message, true); } finally { setBusy(button, false); }
}
async function search(event) {
  event.preventDefault(); const button = event.submitter; setBusy(button, true);
  try {
    const hits = await request(`${prefix()}/search`, { method: 'POST', body: JSON.stringify({ question: $('search-question').value.trim() }) });
    const list = clearList('search-results', hits.length ? '' : 'No matching evidence found.');
    if (hits.length) list.classList.remove('empty');
    hits.forEach(hit => { const item = itemHeader(hit.location, 'source', `Score ${Number(hit.score).toFixed(2)} · Document ${hit.document_id}`); item.append(node('p', '', hit.excerpt)); list.append(item); });
    notice(`${hits.length} verified source${hits.length === 1 ? '' : 's'} found.`);
  } catch (error) { notice(error.message, true); } finally { setBusy(button, false); }
}
async function draft(event) {
  event.preventDefault(); const button = event.submitter; setBusy(button, true);
  try {
    await request(`${prefix()}/drafts`, { method: 'POST', body: JSON.stringify({ question: $('draft-question').value.trim() }) });
    notice('Draft created. Sign in as a separate reviewer to approve it.'); await refreshAll();
  } catch (error) { notice(error.message, true); } finally { setBusy(button, false); }
}
$('login-form').addEventListener('submit', signIn);
$('logout').addEventListener('click', () => { signOut(); notice('Signed out.'); });
$('team-select').addEventListener('change', async event => { state.team = event.target.value; await refreshAll(); });
$('refresh').addEventListener('click', () => refreshAll());
$('audit-refresh').addEventListener('click', () => refreshAll());
$('upload-form').addEventListener('submit', upload);
$('search-form').addEventListener('submit', search);
$('draft-form').addEventListener('submit', draft);
checkHealth();
