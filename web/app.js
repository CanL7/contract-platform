const $ = (selector) => document.querySelector(selector);
const $$ = (selector) => Array.from(document.querySelectorAll(selector));

const state = {
  view: 'documents',
  health: null,
  fields: [],
  models: [],
  documents: [],
  jobs: [],
  queueConcurrency: 1,
  rules: [],
  selectedId: null,
  currentDoc: null,
  extraction: null,
  extractions: [],
  viewingExtractionId: null,
  editingRule: null,
  historyRuleId: null,
  templates: [],
  editingTemplate: null,
  candidates: [],
  reviewThread: [],
  reviewBusy: false,
  reviewDocId: null,
  reviewParty: '甲方',
  reviewDraft: '',
  detailTab: 'extract',
  sourcePages: [],            
  sourcePage: 1,
  sourceTotal: 0,
  sourceLoading: false,
  sourceDocId: null,
  sourceError: '',
  sidebarCollapsed: false,
  reviewExpandedId: null
};

const KIND_LABEL = { pdf: 'PDF', docx: 'Word', text: '文本' };
const STATUS_LABEL = { active: '已启用', draft: '草稿', disabled: '已停用' };
const KB_KINDS = [
  { key: 'core', label: '核心法条', note: '审查底线，权重最高' },
  { key: 'template', label: '官方示范库', note: '示范基准，按业务分类加权' },
  { key: 'case', label: '实务案例库', note: '实务参考，补充对照' }
];

function esc(value) {
  return String(value ?? '').replace(/[&<>"']/g, (char) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
  }[char]));
}

async function api(path, options = {}) {
  const response = await fetch(path, options);
  const isJson = (response.headers.get('content-type') || '').includes('application/json');
  const body = isJson ? await response.json() : await response.text();
  if (!response.ok) {
    const err = new Error(body?.error?.message || body?.detail || `请求失败（HTTP ${response.status}）`);
    err.code = body?.error?.code;
    err.status = response.status;
    throw err;
  }
  return body;
}

function fmtDate(value) {
  if (!value) return '—';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  const pad = (num) => String(num).padStart(2, '0');
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

function showNotice(selector, kind, text) {
  const node = $(selector);
  if (!node) return;
  node.hidden = false;
  node.className = `notice ${kind || ''}`;
  node.textContent = text;
}

function hideNotice(selector) {
  const node = $(selector);
  if (node) node.hidden = true;
}

let toastTimer = null;
function toast(text, kind = '') {
  const node = $('#toast');
  node.textContent = text;
  node.className = `toast ${kind}`;
  node.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { node.hidden = true; }, 3600);
}

/* ---------- 启动 ---------- */

async function init() {
  bindGlobal();
  document.body.dataset.view = state.view; // 初始为卷宗视图，模型/模板选择器可见
  await Promise.all([loadHealth(), loadRules(), loadTemplates()]);
  await Promise.all([loadDocuments(true), loadJobs()]);
  const pollMs = Math.max(500, Number(state.health?.queuePollSeconds || 1) * 1000);
  setInterval(() => {
    if (!document.hidden && state.view === 'documents') loadJobs();
  }, pollMs);
  const initial = location.hash.slice(1);
  if (['documents', 'rules', 'settings'].includes(initial) && initial !== 'documents') {
    showView(initial);
  }
}

async function loadHealth() {
  try {
    const health = await api('/api/health');
    state.health = health;
    state.fields = health.fields || [];
    state.models = health.models || [];
    state.queueConcurrency = Number(health.queueConcurrency || 1);
    fillModels(health.defaultModel);
  } catch (error) {
    toast(`无法连接服务：${error.message}`, 'err');
  }
  renderKbStatus();
}

/* ---------- 本地法律知识库状态（/api/health.kbStats） ---------- */

function kbStats() {
  const stats = state.health?.kbStats;
  return stats && typeof stats === 'object' ? stats : null;
}

function kbCount(stats, key) {
  const value = Number(stats?.[key]);
  return Number.isFinite(value) && value >= 0 ? value : 0;
}

function kbItems(stats) {
  return KB_KINDS.map((kind) => ({ ...kind, count: kbCount(stats, kind.key) }));
}

// 规则页的完整卡片
function kbCardHtml() {
  const stats = kbStats();
  if (!stats) {
    return `<div class="kb-card is-off">
      <div class="kb-head">
        <h2>本地法律知识库</h2>
        <span class="kb-total">未挂载</span>
      </div>
      <p class="kb-foot">服务未返回知识库统计，风险审查将仅依据合同正文与通用法律实务作答。</p>
    </div>`;
  }
  const items = kbItems(stats);
  const total = kbCount(stats, 'chunks') || items.reduce((sum, item) => sum + item.count, 0);
  return `<div class="kb-card ${total ? '' : 'is-off'}">
    <div class="kb-head">
      <h2>本地法律知识库</h2>
      <span class="kb-total">共 <strong>${total}</strong> 个切片</span>
    </div>
    <div class="kb-items">
      ${items.map((item) => `
        <div class="kb-item">
          <span class="kb-label">${esc(item.label)}</span>
          <strong>${item.count}</strong>
          <span class="kb-sub">${esc(item.note)}</span>
        </div>`).join('')}
    </div>
    <p class="kb-foot">${total
      ? '风险审查时按条款检索并注入证据；未命中的部分仍按合同正文与通用法律实务作答。'
      : '知识库目录为空，风险审查将仅依据合同正文与通用法律实务作答。'}</p>
  </div>`;
}

// 风险审查视图顶部的紧凑状态条
function kbStripHtml() {
  const stats = kbStats();
  if (!stats) {
    return `<div class="kb-strip is-off">
      <span class="kb-strip-title">本地知识库</span>
      <span class="kb-strip-note">未挂载，本次审查仅依据合同正文与通用法律实务</span>
    </div>`;
  }
  const items = kbItems(stats);
  const total = kbCount(stats, 'chunks') || items.reduce((sum, item) => sum + item.count, 0);
  return `<div class="kb-strip ${total ? '' : 'is-off'}">
    <span class="kb-strip-title">本地知识库</span>
    <span class="kb-strip-total">${total} 切片</span>
    ${items.map((item) => `
      <span class="kb-chip">
        <span class="kb-chip-label">${esc(item.label)}</span>
        <strong>${item.count}</strong>
      </span>`).join('')}
    <span class="kb-strip-note">${total ? '按条款检索后注入本次审查' : '目录为空，仅依据合同正文作答'}</span>
  </div>`;
}

function renderKbStatus() {
  const panel = $('#kbPanel');
  if (!panel) return;
  panel.hidden = false;
  panel.innerHTML = kbCardHtml();
}

function fillModels(defaultModel) {
  const select = $('#extractModel');
  select.innerHTML = state.models.map((model) => {
    const suffix = model.available ? '' : '（未配置 Key）';
    return `<option value="${esc(model.alias)}">${esc(model.label)}${suffix}</option>`;
  }).join('');
  if (defaultModel && state.models.some((model) => model.alias === defaultModel)) {
    select.value = defaultModel;
  }
}

async function loadTemplates() {
  try {
    const data = await api('/api/templates');
    state.templates = data.templates || [];
  } catch (_error) {
    state.templates = [];
  }
  fillTemplateSelect();
}

function applyTemplateFields(templateId) {
  const tpl = state.templates.find((item) => item.id === templateId);
  if (tpl && Array.isArray(tpl.fields) && tpl.fields.length) {
    state.fields = tpl.fields;
  }
}

function fillTemplateSelect() {
  const select = $('#extractTemplate');
  if (!select) return;
  select.innerHTML = state.templates
    .map((tpl) => `<option value="${esc(tpl.id)}">${esc(tpl.name)} v${tpl.version}</option>`)
    .join('');
  let saved = null;
  try {
    saved = localStorage.getItem('extractTemplateId');
  } catch (_error) {
    saved = null;
  }
  // 仅当保存的 id 仍存在时采用，否则回落到第一个模板并写回，避免残留失效 id
  const valid = saved && state.templates.some((tpl) => tpl.id === saved);
  if (valid) select.value = saved;
  else if (state.templates.length) {
    select.value = state.templates[0].id;
    try { localStorage.setItem('extractTemplateId', select.value); } catch (_error) { /* 忽略 */ }
  }
  applyTemplateFields(select.value);
  select.onchange = () => {
    try {
      localStorage.setItem('extractTemplateId', select.value);
    } catch (_error) {
      /* 忽略隐私模式下的存储失败 */
    }
    applyTemplateFields(select.value);
    // 切换到自定义模板后，立即按新字段重渲染当前卷宗，避免沿用内置字段
    if (state.currentDoc) renderDetail(state.currentDoc, state.extraction);
  };
}

function currentTemplateId() {
  return $('#extractTemplate')?.value || null;
}

function templateLines(fields) {
  return (fields || [])
    .map((field) => [field.key, field.label, field.hint || '', field.multi ? 'y' : 'n'].join('|'))
    .join('\n');
}

function parseTemplateLines(text) {
  return String(text || '')
    .split('\n')
    .map((line) => line.trim())
    .filter(Boolean)
    .map((line, index) => {
      const [key, label, hint, multi] = line.split('|').map((part) => (part || '').trim());
      return {
        key,
        label: label || key,
        hint: hint || label || key,
        multi: /^(y|yes|是|1)$/i.test(multi || ''),
        order: index
      };
    });
}

function openTemplateModal(template) {
  state.editingTemplate = template || null;
  $('#templateModalTitle').textContent = template ? `编辑模板 · ${template.name}` : '新建模板';
  $('#templateName').value = template ? template.name : '';
  $('#templateFields').value = template ? templateLines(template.fields) : '';
  $('#templateModal').hidden = false;
}

function closeTemplateModal() {
  $('#templateModal').hidden = true;
}

async function saveTemplate() {
  const name = $('#templateName').value.trim();
  const fields = parseTemplateLines($('#templateFields').value);
  if (!name) {
    toast('模板名称不能为空', 'err');
    return;
  }
  if (!fields.length) {
    toast('至少需要一个字段', 'err');
    return;
  }
  try {
    if (state.editingTemplate) {
      await api(`/api/templates/${state.editingTemplate.id}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name, fields })
      });
    } else {
      await api('/api/templates', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name, fields })
      });
    }
    closeTemplateModal();
    await loadTemplates();
    if (state.view === 'settings') await loadSettings();
    toast('模板已保存');
  } catch (error) {
    toast(error.message, 'err');
  }
}

async function removeTemplate(templateId) {
  if (!window.confirm('删除后不能再选该模板，历史结果仍可查看。确定删除？')) return;
  try {
    await api(`/api/templates/${templateId}`, { method: 'DELETE' });
    await loadTemplates();
    if (state.view === 'settings') await loadSettings();
    toast('已删除');
  } catch (error) {
    toast(error.message, 'err');
  }
}

function bindGlobal() {
  $$('[data-view]').forEach((button) => {
    button.addEventListener('click', () => showView(button.dataset.view));
  });
  $('#fileInput').addEventListener('change', (event) => {
    const files = Array.from(event.target.files || []);
    event.target.value = '';
    if (files.length) uploadBatch(files);
  });
  $('#modalClose').addEventListener('click', closeModal);
  $('#modalCancel').addEventListener('click', closeModal);
  $('#modalSave').addEventListener('click', saveRule);
  $('#templateClose').addEventListener('click', closeTemplateModal);
  $('#templateCancel').addEventListener('click', closeTemplateModal);
  $('#templateSave').addEventListener('click', saveTemplate);
  $('#compareClose').addEventListener('click', closeCompare);
  $('#compareA').addEventListener('change', renderCompare);
  $('#compareB').addEventListener('change', renderCompare);
  $('#historyClose').addEventListener('click', closeHistoryModal);
  $('#historyCancel').addEventListener('click', closeHistoryModal);
  $('#queueToggle').addEventListener('click', () => {
    setQueueCollapsed(!$('#queuePanel').classList.contains('collapsed'), true);
  });
  $('#clearJobs').addEventListener('click', clearFinishedJobs);
  setQueueCollapsed(readStoredCollapsed());
  $('#newRuleBtn').addEventListener('click', () => openRuleModal(null));
  $('#ruleStatusFilter').addEventListener('change', loadRules);
  $('#importBtn').addEventListener('click', importRules);
  $('#docSplitBtn').addEventListener('click', splitDocument);
  $('#candidateClose').addEventListener('click', closeCandidateModal);
  $('#candidateCancel').addEventListener('click', closeCandidateModal);
  $('#candidateConfirm').addEventListener('click', confirmCandidates);
  $('#searchBtn').addEventListener('click', searchRules);
  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape') { closeModal(); closeTemplateModal(); closeHistoryModal(); closeCandidateModal(); closeCompare(); }
  });
  $('#sidebarToggle')?.addEventListener('click', () => {
  setSidebarCollapsed(!state.sidebarCollapsed);
  });
  setSidebarCollapsed(readSidebarCollapsed());
}

function showView(view) {
  state.view = view;
  $$('.view').forEach((section) => { section.hidden = section.id !== `${view}View`; });
  $$('.nav-item').forEach((item) => item.classList.toggle('active', item.dataset.view === view));
  // 模型/模板只在卷宗视图有意义，其他视图隐藏，避免顶栏拥挤
  document.body.dataset.view = view;
  if (location.hash !== `#${view}`) history.replaceState(null, '', `#${view}`);
  if (view === 'documents') { loadDocuments(false); loadJobs(); }
  if (view === 'rules') loadRules();
  if (view === 'settings') loadSettings();
}

/* ---------- 卷宗 ---------- */

async function loadDocuments(autoSelect) {
  try {
    const data = await api('/api/documents');
    state.documents = data.documents || [];
    renderRegister();
    if (autoSelect && !state.selectedId && state.documents.length) {
      openDocument(state.documents[0].id);
    }
  } catch (error) {
    toast(error.message, 'err');
  }
}

function renderRegister() {
  const list = $('#docList');
  const docs = state.documents;
  $('#docCount').textContent = `${docs.length} 份`;

  if (!docs.length) {
    list.innerHTML = '<div class="register-empty">还没有合同。上传一份 PDF、Word 或文本，右侧会生成抽取结果。</div>';
    return;
  }
  list.innerHTML = docs.map((doc) => {
    const total = state.fields.length || 12;
    const quality = doc.latest
      ? (doc.latest.missing
        ? `缺 ${doc.latest.missing} 项`
        : `${doc.latest.fields}/${total}`)
      : '未抽取';
    const qualityClass = doc.latest ? (doc.latest.missing ? 'warn' : 'ok') : 'idle';
    return `
    <button class="doc-row ${doc.id === state.selectedId ? 'selected' : ''}" data-id="${esc(doc.id)}" type="button">
      <span class="kind">${esc(KIND_LABEL[doc.kind] || doc.kind)} · <span class="quality ${qualityClass}">${esc(quality)}</span></span>
      <span class="name">${esc(doc.filename)}</span>
      <span class="meta">
        <span class="pages">${doc.pages} 页</span>
        <span>${doc.chars} 字</span>
        <span>${doc.runs} 次抽取</span>
        <span>${fmtDate(doc.createdAt)}</span>
      </span>
    </button>`;
  }).join('');

  list.querySelectorAll('.doc-row').forEach((row) => {
    row.addEventListener('click', () => openDocument(row.dataset.id));
    row.addEventListener('keydown', (event) => {
      if (event.key === 'Enter' || event.key === ' ') openDocument(row.dataset.id);
    });
  });
}

function selectRow(documentId) {
  state.selectedId = documentId;
  $$('.doc-row').forEach((row) => row.classList.toggle('selected', row.dataset.id === documentId));
}

async function openDocument(documentId) {
  try {
    const data = await api(`/api/documents/${documentId}`);
    selectRow(documentId);
    if (state.currentDoc && state.currentDoc.id !== documentId) {
      state.viewingExtractionId = null;
    }
    state.extractions = data.extractions || [];
    const extraction = state.extractions.find((item) => item.id === state.viewingExtractionId)
      || state.extractions[0] || null;
    renderDetail(data.document, extraction);
  } catch (error) {
    toast(error.message, 'err');
  }
}

async function removeDocument(documentId) {
  if (!window.confirm('删除后原始文件与抽取记录都会移除，确定继续？')) return;
  try {
    await api(`/api/documents/${documentId}`, { method: 'DELETE' });
    if (state.selectedId === documentId) {
      state.selectedId = null;
      resetReviewSession(null);
      state.reviewExpandedId = null;
      state.detailTab = 'extract';
      state.currentDoc = null;
      state.extraction = null;
      renderPaneEmpty();
    }
    await loadDocuments(false);
    toast('已删除');
  } catch (error) {
    toast(error.message, 'err');
  }
}

async function uploadBatch(files) {
  const model = $('#extractModel').value;
  const concurrency = Math.min(3, files.length);
  toast(`正在上传 ${files.length} 份合同…`);
  const results = new Array(files.length);
  let cursor = 0;
  const uploadWorker = async () => {
    while (cursor < files.length) {
      const index = cursor++;
      const file = files[index];
      const form = new FormData();
      form.append('file', file);
      try {
        results[index] = {
          status: 'fulfilled',
          value: await api('/api/documents', { method: 'POST', body: form })
        };
      } catch (reason) {
        results[index] = { status: 'rejected', reason };
      }
    }
  };
  await Promise.all(Array.from({ length: concurrency }, uploadWorker));

  const documentIds = [];
  results.forEach((result, index) => {
    if (result.status === 'fulfilled') {
      documentIds.push(result.value.document.id);
    } else {
      toast(`「${files[index].name}」上传失败：${result.reason.message}`, 'err');
    }
  });
  if (!documentIds.length) return;
  try {
    const queued = await api('/api/jobs', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ documentIds, model, templateId: currentTemplateId() })
    });
    toast(queued.skipped
      ? `已加入队列 ${queued.jobs.length} 项，${queued.skipped} 项已在队列中`
      : `已加入队列 ${queued.jobs.length} 项`);
    await loadDocuments(false);
    await loadJobs();
  } catch (error) {
    await loadDocuments(false);
    toast(`已上传 ${documentIds.length} 份，入队失败：${error.message}`, 'err');
  }
}

let jobsLoading = false;
const SETTLED_STATUS = new Set(['succeeded', 'failed', 'cancelled']);
async function loadJobs() {
  if (jobsLoading) return;
  jobsLoading = true;
  try {
    const previous = new Map(state.jobs.map((job) => [job.id, job.status]));
    const data = await api('/api/jobs');
    const jobs = data.jobs || [];
    const newlySettled = jobs.filter(
      (job) => SETTLED_STATUS.has(job.status) && previous.get(job.id) !== job.status
    );
    state.jobs = jobs;
    state.queueConcurrency = Number(data.concurrency || state.queueConcurrency || 1);
    syncRunButton();
    renderQueue();
    if (newlySettled.length) {
      await loadDocuments(false);
      if (state.selectedId && newlySettled.some((job) => job.documentId === state.selectedId)) {
        await openDocument(state.selectedId);
      }
    }
  } catch (_error) {
    // 轮询失败不打扰用户，下次再试
  } finally {
    jobsLoading = false;
  }
}

let lastJobSignature = '';
function renderQueue() {
  const list = $('#jobList');
  if (!list) return;
  const jobs = state.jobs;
  $('#queuePanel').classList.toggle('is-empty', jobs.length === 0);
  const done = jobs.filter((job) => SETTLED_STATUS.has(job.status)).length;
  const running = jobs.filter((job) => job.status === 'running').length;
  const queued = jobs.filter((job) => job.status === 'queued').length;
  const active = jobs.some((job) => job.status === 'queued' || job.status === 'running');
  const wasActive = Boolean(state.queueActive);
  state.queueActive = active;
  if (active && !wasActive) {
    state.queueManual = false;
    if ($('#queuePanel').classList.contains('collapsed')) setQueueCollapsed(false);
  } else if (!active && jobs.length && !state.queueManual
    && !$('#queuePanel').classList.contains('collapsed')) {
    setQueueCollapsed(true);
  }
  let stateText = '空闲';
  if (running) stateText = `${running} 处理中`;
  else if (queued) stateText = `${queued} 排队`;
  const summary = jobs.length
    ? `${done}/${jobs.length} 完成 · ${stateText}`
    : '空闲';
  const width = jobs.length ? `${Math.round(done / jobs.length * 100)}%` : '0%';
  const statusLabel = {
    queued: '排队', running: '处理中', succeeded: '成功', failed: '失败', cancelled: '已取消'
  };
  const html = jobs.length ? jobs.map((job) => {
    const actions = [
      job.status === 'failed' ? `<button class="job-btn" data-job-act="retry" data-id="${esc(job.id)}">重试</button>` : '',
      job.status === 'queued' ? `<button class="job-btn" data-job-act="cancel" data-id="${esc(job.id)}">取消</button>` : ''
    ].join('');
    return `<div class="job-row">
      <div class="job-main">
        <span class="job-name">${esc(job.documentName)}</span>
        <span class="job-status ${esc(job.status)}">${statusLabel[job.status] || esc(job.status)}</span>
        ${job.model ? `<span class="job-model">${esc(job.model)}</span>` : ''}
      </div>
      ${job.error ? `<div class="job-error">${esc(job.error)}</div>` : ''}
      ${actions}
    </div>`;
  }).join('') : '<div class="job-empty">暂无任务。批量上传后会出现在这里。</div>';

  const signature = JSON.stringify([summary, width, html]);
  if (signature === lastJobSignature) return;
  lastJobSignature = signature;
  $('#queueSummary').textContent = summary;
  $('#queueBar').style.width = width;
  list.innerHTML = html;
  list.querySelectorAll('[data-job-act]').forEach((button) => {
    button.addEventListener('click', () => jobAction(button.dataset.jobAct, button.dataset.id));
  });
  syncRunButton();
}

function readStoredCollapsed() {
  try {
    return localStorage.getItem('queueCollapsed') === '1';
  } catch (_error) {
    return false;
  }
}

function storeCollapsed(collapsed) {
  try {
    localStorage.setItem('queueCollapsed', collapsed ? '1' : '0');
  } catch (_error) {
    // 隐私模式下 localStorage 不可用，忽略即可
  }
}

function setQueueCollapsed(collapsed, manual = false) {
  const panel = $('#queuePanel');
  const button = $('#queueToggle');
  if (!panel || !button) return;
  panel.classList.toggle('collapsed', collapsed);
  button.textContent = collapsed ? '展开' : '收起';
  button.setAttribute('aria-expanded', String(!collapsed));
  storeCollapsed(collapsed);
  if (manual) state.queueManual = !collapsed;
}

function readSidebarCollapsed() {
  try {
    return localStorage.getItem('sidebarCollapsed') === '1';
  } catch (_error) {
    return false;
  }
}

function storeSidebarCollapsed(collapsed) {
  try {
    localStorage.setItem('sidebarCollapsed', collapsed ? '1' : '0');
  } catch (_error) { /* 忽略 */ }
}

function setSidebarCollapsed(collapsed) {
  state.sidebarCollapsed = collapsed;
  document.body.classList.toggle('sidebar-collapsed', collapsed);
  const btn = $('#sidebarToggle');
  if (btn) {
    btn.textContent = collapsed ? '展开' : '收起';
    btn.title = collapsed ? '展开侧栏' : '收起侧栏';
    btn.setAttribute('aria-expanded', String(!collapsed));
  }
  storeSidebarCollapsed(collapsed);
}

function syncRunButton() {
  const button = $('#runBtn');
  if (!button || !state.currentDoc) return;
  const run = runButtonState(state.currentDoc.id, state.extraction);
  button.disabled = Boolean(run.active);
  button.textContent = run.label;
  button.title = run.active ? '该文档已在队列中' : '';
}

function runButtonState(docId, extraction) {
  const active = state.jobs.find((job) =>
    job.documentId === docId
    && (job.status === 'queued' || job.status === 'running'));
  let label = extraction ? '重新抽取' : '开始抽取';
  if (active) label = active.status === 'running' ? '抽取中…' : '排队中…';
  return { active, label };
}

async function clearFinishedJobs() {
  if (!window.confirm('清空所有已结束的任务记录？')) return;
  try {
    const result = await api('/api/jobs', { method: 'DELETE' });
    await loadJobs();
    if (result.removed) toast(`已清空 ${result.removed} 条任务记录`);
  } catch (error) {
    toast(error.message, 'err');
  }
}

async function jobAction(action, jobId) {
  try {
    if (action === 'retry') {
      const model = $('#extractModel')?.value || null;
      await api(`/api/jobs/${jobId}/retry`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ model }),
      });
    }
    if (action === 'cancel') await api(`/api/jobs/${jobId}/cancel`, { method: 'POST' });
    toast(action === 'retry' ? '已重新排队' : '已取消');
    await loadJobs();
  } catch (error) {
    toast(error.message, 'err');
    await loadJobs();
  }
}

function renderPaneEmpty() {
  $('#detailPane').innerHTML = `
    <div class="pane-empty">
      <h2>选一份合同，或者上传新的</h2>
      <p>抽取字段与风险审查并列呈现：字段直接进入复核表单，审查在对话里给结论。</p>
      <ol>
        <li>上传 PDF、Word 或文本，平台自动分块。</li>
        <li>规则库按条款检索，命中后注入本次抽取。</li>
        <li>切换到「风险审查」，按甲方或乙方立场，结合本地法律知识库给出风险报告。</li>
      </ol>
    </div>`;
}

function fieldsForExtraction(extraction) {
  if (extraction?.templateId) {
    const tpl = state.templates.find((item) => item.id === extraction.templateId);
    if (tpl && Array.isArray(tpl.fields) && tpl.fields.length) return tpl.fields;
  }
  const existing = extraction?.fields || {};
  const missing = Array.isArray(extraction?.missing) ? extraction.missing : [];
  const keys = [...Object.keys(existing), ...missing.filter((key) => !existing[key])];
  if (keys.length) {
    return keys.map((key) => ({ key, label: existing[key]?.label || state.fields.find((field) => field.key === key)?.label || key }));
  }
  return state.fields;
}

function fieldsForCompare(a, b) {
  const merged = [];
  const seen = new Set();
  [...fieldsForExtraction(a), ...fieldsForExtraction(b)].forEach((field) => {
    if (!seen.has(field.key)) {
      seen.add(field.key);
      merged.push(field);
    }
  });
  return merged.length ? merged : state.fields;
}

function renderDetail(doc, extraction) {
  // 同一文档重渲染（队列结算、版本切换、模板切换）时整块保留审查面板，
  // 避免打断正在输入的问题、丢失焦点与对话滚动位置
  const keepReviewPanel = state.reviewDocId === doc.id ? $('#panelReview') : null;
  // 切文档时隔离审查会话：旧文档的进行中请求作废并中止，对话记录归零
  if (state.reviewDocId !== doc.id) {
    resetReviewSession(doc.id);
    state.reviewExpandedId = null;
    loadReviewHistory(doc.id);
  }
  state.currentDoc = doc;
  state.extraction = extraction;
  const pane = $('#detailPane');

  // 复用旧面板时不再重新绑定事件（监听器仍在），只同步可见性与按钮状态
  const mountReviewPanel = () => {
    const fresh = $('#panelReview');
    if (keepReviewPanel && fresh) {
      fresh.replaceWith(keepReviewPanel);
      keepReviewPanel.hidden = tab !== 'review';
      const hint = keepReviewPanel.querySelector('#reviewDocHint');
      if (hint && doc?.id) hint.textContent = `对《${doc.filename || '当前文档'}》进行审查，对话随文档保留`;
      syncReviewControls();
      return;
    }
    bindReviewPanel();
  };

  const facts = [
    `<span>${esc(KIND_LABEL[doc.kind] || doc.kind)}</span>`,
    `<span><span class="num">${doc.pages}</span> 页</span>`,
    `<span><span class="num">${doc.chars}</span> 字</span>`
  ];
  if (extraction) {
    facts.push(`<span>抽取于 <span class="num">${fmtDate(extraction.createdAt)}</span></span>`);
    if (extraction.templateName) {
      facts.push(`<span>模板 <span class="num">${esc(extraction.templateName)} v${extraction.templateVersion ?? 1}</span></span>`);
    }
    if (extraction.fallback) facts.push('<span>已回退模型</span>');
  }

  const activeFields = fieldsForExtraction(extraction);
  const metricFields = extraction?.fields || {};
  const metricMissing = extraction?.missing || [];
  const metricTotal = activeFields.length || 12;
  const metricFilled = activeFields.length
    ? activeFields.filter((field) => metricFields[field.key]).length
    : Object.keys(metricFields).length;
  const metricPercent = metricTotal ? Math.round((metricFilled / metricTotal) * 100) : 0;
  // 三列且不与 .facts 重复：完整度、抽取用时、本次模型
  const metrics = extraction
    ? `<div class="metric-strip">
        <div class="metric ${metricMissing.length ? 'warn' : 'ok'}">
          <span class="metric-label">字段完整度</span>
          <strong>${metricFilled}/${metricTotal}</strong>
          <div class="metric-bar"><i style="width:${metricPercent}%"></i></div>
        </div>
        <div class="metric">
          <span class="metric-label">抽取用时</span>
          <strong>${((extraction.latencyMs ?? 0) / 1000).toFixed(1)}s</strong>
        </div>
        <div class="metric">
          <span class="metric-label">本次模型</span>
          <strong class="metric-model">${esc(extraction.modelUsed)}</strong>
        </div>
      </div>`
    : '';

  const run = runButtonState(doc.id, extraction);
  const tab = ['extract', 'review', 'source'].includes(state.detailTab) ? state.detailTab : 'extract';
  const turnCount = state.reviewThread.length;
  const tabs = `
    <div class="detail-tabs" role="tablist" aria-label="详情视图">
      <button class="detail-tab ${tab === 'extract' ? 'active' : ''}" id="tabExtract" data-tab="extract"
        type="button" role="tab" aria-selected="${tab === 'extract'}" aria-controls="panelExtract">抽取结果</button>
      <button class="detail-tab ${tab === 'review' ? 'active' : ''}" id="tabReview" data-tab="review"
        type="button" role="tab" aria-selected="${tab === 'review'}" aria-controls="panelReview">风险审查${turnCount ? `<span class="tab-count">${turnCount}</span>` : ''}</button>
      <button class="detail-tab ${tab === 'source' ? 'active' : ''}" id="tabSource" data-tab="source"
        type="button" role="tab" aria-selected="${tab === 'source'}" aria-controls="panelSource">原文</button>
    </div>`;

  const head = `
    <div class="doc-head">
      <h2>${esc(doc.filename)}</h2>
      <div class="facts">${facts.join('')}</div>
      ${metrics}
      <div class="doc-actions">
        <button class="button primary" id="runBtn" type="button"
          ${run.active ? 'disabled' : ''} title="${run.active ? '该文档已在队列中' : ''}">${run.label}</button>
        ${extraction ? '<button class="button" id="exportXlsx" type="button">导出 Excel</button>' : ''}
        ${extraction ? '<button class="button" id="exportJson" type="button">导出 JSON</button>' : ''}
        <button class="button ghost" id="deleteBtn" type="button">删除</button>
      </div>
      ${tabs}
    </div>`;

  const bindTabs = () => {
    pane.querySelectorAll('.detail-tab').forEach((button) => {
      button.addEventListener('click', () => setDetailTab(button.dataset.tab));
    });
  };

  if (!extraction) {
    pane.innerHTML = `${head}
      <div id="panelExtract" class="tab-panel" role="tabpanel" aria-labelledby="tabExtract" ${tab === 'extract' ? '' : 'hidden'}>
        <div class="pane-empty" style="margin-top: 42px">
          <p>这份合同还没有抽取记录。选择模型后开始，云端通常 6–20 秒，本地模型约 30 秒。</p>
        </div>
      </div>
      <div id="panelReview" class="tab-panel" role="tabpanel" aria-labelledby="tabReview" ${tab === 'review' ? '' : 'hidden'}>
        ${reviewPanelHtml(doc)}
      </div>
      <div id="panelSource" class="tab-panel" role="tabpanel" aria-labelledby="tabSource" ${tab === 'source' ? '' : 'hidden'}>
        <div class="source-pane">
          <div class="source-toolbar">
            <button class="button small" id="sourcePrev" type="button" ${(state.sourcePage || 1) <= 1 ? 'disabled' : ''}>上一页</button>
            <span id="sourcePageInfo" class="source-page-info">第 ${state.sourcePage || 1} / ${state.sourceTotal || 0} 页</span>
            <button class="button small" id="sourceNext" type="button" ${!state.sourceTotal || (state.sourcePage || 1) >= state.sourceTotal ? 'disabled' : ''}>下一页</button>
          </div>
          <pre id="sourceContent" class="source-content">${esc(state.sourceError || '加载中…')}</pre>
        </div>
      </div>`;
    $('#runBtn').addEventListener('click', () => rerunExtraction(doc.id));
    $('#deleteBtn').addEventListener('click', () => removeDocument(doc.id));
    bindTabs();
    bindSourceControls();
    mountReviewPanel();
    if (tab === 'source') loadSourcePage();
    return;
  }

  const versionStrip = renderVersionStrip(extraction);
  const fields = extraction.fields || {};
  const rows = activeFields.map((field, index) => {
    const item = fields[field.key];
    const delay = Math.min(index * 24, 240);
    if (!item) {
      return `<div class="proof-row" style="animation-delay:${delay}ms">
        <div class="field-label">${esc(field.label)}</div>
        <div class="field-value missing">未在合同中找到</div>
      </div>`;
    }
    return `<div class="proof-row" style="animation-delay:${delay}ms">
      <div class="field-label">${esc(item.label || field.label)}</div>
      <div>
        <div class="field-value">${esc(item.value)}</div>
      </div>
    </div>`;
  }).join('');

  // 边注只放指标条没说的信息；完整性数值已在指标条展示，这里只补缺失字段名单
  const notes = [];
  const missing = extraction.missing || [];
  const missingLabels = missing.map((key) => activeFields.find((field) => field.key === key)?.label || key);
  if (missing.length) {
    notes.push(`<div class="note-item warn"><span class="note-title">缺失字段</span>
      ${esc(missingLabels.join('、'))}</div>`);
  }
  if (extraction.fallback) {
    notes.push(`<div class="note-item warn"><span class="note-title">模型</span>
      请求的 ${esc(extraction.modelRequested)} 不可用，已回退到 ${esc(extraction.modelUsed)}。</div>`);
  }
  (extraction.warnings || []).forEach((warning) => {
    notes.push(`<div class="note-item warn"><span class="note-title">提示</span>${esc(warning)}</div>`);
  });
  if (extraction.rules?.length) {
    notes.push(`<div class="note-item"><span class="note-title">规则</span>
      ${esc(extraction.rules.map((rule) => rule.title).join('、'))}</div>`);
  }

  const reviewInputs = activeFields.map((field) => `
    <label>${esc(field.label)}
      <input data-field="${esc(field.key)}" value="${esc(fields[field.key]?.value || '')}" placeholder="留空表示合同中不存在" />
    </label>`).join('');
  const reviewedCount = activeFields.filter((field) => fields[field.key]?.reviewed).length;
  const reviewOpen = state.reviewExpandedId === extraction.id;
  const reviewBlock = `
    <div class="review-block ${reviewOpen ? 'is-open' : ''}">
      <div class="review-block-head">
        <div class="section-label">人工复核</div>
        <span class="review-block-meta">${reviewedCount
          ? `已复核 ${reviewedCount}/${activeFields.length} 项`
          : `共 ${activeFields.length} 个字段，未复核`}</span>
        <button class="button small" id="toggleReview" type="button" aria-expanded="${reviewOpen}"
          aria-controls="reviewEditor">${reviewOpen ? '收起' : '编辑 / 复核'}</button>
      </div>
      <div id="reviewEditor" class="review-editor" ${reviewOpen ? '' : 'hidden'}>
        <div class="review-grid">${reviewInputs}</div>
        <textarea id="reviewNote" rows="2" placeholder="复核说明（可选）"></textarea>
        <div class="review-actions">
          <span class="hint">只有改动过的字段会被保存；留空表示合同中不存在。</span>
          <button class="button ghost" id="resetReview" type="button">还原</button>
          <button class="button primary" id="saveReview" type="button">保存复核</button>
        </div>
      </div>
    </div>`;

  pane.innerHTML = `${head}
    ${versionStrip}
    <div id="panelExtract" class="tab-panel" role="tabpanel" aria-labelledby="tabExtract" ${tab === 'extract' ? '' : 'hidden'}>
      <div class="result-layout">
        <div class="result-main">
          <div class="section-label">抽取字段</div>
          <div class="proof-list">${rows}</div>
        </div>
        <aside class="margin-notes">
          <div class="section-label">边注</div>
          ${notes.join('')}
        </aside>
      </div>
      ${reviewBlock}
    </div>
    <div id="panelReview" class="tab-panel" role="tabpanel" aria-labelledby="tabReview" ${tab === 'review' ? '' : 'hidden'}>
      ${reviewPanelHtml(doc)}
    </div>
    <div id="panelSource" class="tab-panel" role="tabpanel" aria-labelledby="tabSource" ${tab === 'source' ? '' : 'hidden'}>
      <div class="source-pane">
        <div class="source-toolbar">
          <button class="button small" id="sourcePrev" type="button" ${(state.sourcePage || 1) <= 1 ? 'disabled' : ''}>上一页</button>
          <span id="sourcePageInfo" class="source-page-info">第 ${state.sourcePage || 1} / ${state.sourceTotal || 0} 页</span>
          <button class="button small" id="sourceNext" type="button" ${!state.sourceTotal || (state.sourcePage || 1) >= state.sourceTotal ? 'disabled' : ''}>下一页</button>
        </div>
        <pre id="sourceContent" class="source-content">${esc(state.sourceError || '加载中…')}</pre>
      </div>
    </div>`;

  $('#runBtn').addEventListener('click', () => rerunExtraction(doc.id));
  $('#deleteBtn').addEventListener('click', () => removeDocument(doc.id));
  $('#exportXlsx').addEventListener('click', () => { window.location = `/api/extractions/${extraction.id}/export?format=xlsx`; });
  $('#exportJson').addEventListener('click', () => { window.location = `/api/extractions/${extraction.id}/export?format=json`; });
  $('#resetReview').addEventListener('click', () => renderDetail(doc, extraction));
  $('#saveReview').addEventListener('click', saveReview);
  $('#toggleReview').addEventListener('click', () => {
    state.reviewExpandedId = reviewOpen ? null : extraction.id;
    const block = $('.review-block');
    const editor = $('#reviewEditor');
    const button = $('#toggleReview');
    const open = state.reviewExpandedId === extraction.id;
    block.classList.toggle('is-open', open);
    editor.hidden = !open;
    button.setAttribute('aria-expanded', String(open));
    button.textContent = open ? '收起' : '编辑 / 复核';
    if (open) editor.querySelector('input')?.focus();
  });
  bindTabs();
  bindSourceControls();
  mountReviewPanel();
  if (tab === 'source') loadSourcePage();
  pane.querySelectorAll('.version-chip').forEach((chip) => {
    chip.addEventListener('click', () => openVersion(chip.dataset.versionId));
  });
  const compareBtn = $('#compareBtn');
  if (compareBtn) compareBtn.addEventListener('click', openCompare);
}

/* ---------- 抽取版本历史 ---------- */

function renderVersionStrip(activeExtraction) {
  const versions = state.extractions || [];
  if (versions.length < 2) return '';
  const chips = versions.map((ext) => {
    const active = ext.id === activeExtraction.id ? 'active' : '';
    const tag = ext.latest ? '最新' : '';
    return `<button class="version-chip ${active}" data-version-id="${esc(ext.id)}" type="button">
      V${ext.version}${tag ? ` · ${tag}` : ''}
      <span class="v-meta">${fmtDate(ext.createdAt)} · ${esc(ext.modelUsed)}</span>
    </button>`;
  }).join('');
  return `<div class="version-strip">
    <span class="version-label">抽取历史</span>
    <div class="version-list">${chips}</div>
    <button class="button small" id="compareBtn" type="button">对比版本</button>
  </div>`;
}

function openVersion(versionId) {
  const ext = state.extractions.find((item) => item.id === versionId);
  if (!ext) return;
  state.viewingExtractionId = versionId;
  renderDetail(state.currentDoc, ext);
}

function setDetailTab(tab) {
  const next = ['extract', 'review', 'source'].includes(tab) ? tab : 'extract';
  if (state.detailTab === next) return;
  state.detailTab = next;
  // 切 Tab 不重建整页：只切换面板可见性，保留当前文档的审查对话与未发送的输入
  const extractPanel = $('#panelExtract');
  const reviewPanel = $('#panelReview');
  const sourcePanel = $('#panelSource');
  if (extractPanel && reviewPanel && sourcePanel) {
    extractPanel.hidden = next !== 'extract';
    reviewPanel.hidden = next !== 'review';
    sourcePanel.hidden = next !== 'source';
    $$('.detail-tab').forEach((button) => {
      const active = button.dataset.tab === next;
      button.classList.toggle('active', active);
      button.setAttribute('aria-selected', String(active));
    });
    if (next === 'review') {
      const thread = $('#reviewThread');
      if (thread) thread.scrollTop = thread.scrollHeight;
      $('#reviewQuestion')?.focus();
    }
    if (next === 'source') loadSourcePage();
    return;
  }
  if (state.currentDoc) renderDetail(state.currentDoc, state.extraction);
}

function openCompare() {
  const versions = state.extractions || [];
  if (versions.length < 2) return;
  const fill = (select) => {
    select.innerHTML = versions.map((ext) =>
      `<option value="${esc(ext.id)}">V${ext.version} · ${fmtDate(ext.createdAt)} · ${esc(ext.modelUsed)}</option>`
    ).join('');
  };
  fill($('#compareA'));
  fill($('#compareB'));
  $('#compareA').value = versions[0].id;
  $('#compareB').value = versions[1] ? versions[1].id : versions[0].id;
  renderCompare();
  $('#compareModal').hidden = false;
}

function renderCompare() {
  const a = state.extractions.find((item) => item.id === $('#compareA').value);
  const b = state.extractions.find((item) => item.id === $('#compareB').value);
  if (!a || !b) return;
  const compareFields = fieldsForCompare(a, b);
  let changed = 0;
  const rows = compareFields.map((field) => {
    const fa = a.fields?.[field.key];
    const fb = b.fields?.[field.key];
    const av = fa?.value ?? '';
    const bv = fb?.value ?? '';
    const ap = fa?.page ?? '';
    const bp = fb?.page ?? '';
    const isDiff = av !== bv || ap !== bp;
    if (isDiff) changed += 1;
    const cell = (value, page) =>
      `${esc(value)}${page ? `<span class="pagemark">第 ${page} 页</span>` : ''}`;
    return `<div class="compare-row ${isDiff ? 'diff' : ''}">
      <span class="c-field">${esc(field.label)}${isDiff ? ' <i>变更</i>' : ''}</span>
      <span class="c-val">${cell(av, ap)}</span>
      <span class="c-val">${cell(bv, bp)}</span>
    </div>`;
  }).join('');
  $('#compareSummary').textContent = `共 ${changed} 个字段有差异`;
  $('#compareTable').innerHTML = `
    <div class="compare-row compare-head"><span>字段</span><span>A</span><span>B</span></div>
    ${rows}`;
}

function closeCompare() {
  $('#compareModal').hidden = true;
}

/* ---------- 原文定位 ---------- */

let sourceToken = 0;

async function loadSourcePage(page) {
  const doc = state.currentDoc;
  if (!doc?.id) return;
  const targetPage = Math.max(1, Number(page || state.sourcePage || 1));
  const token = ++sourceToken;
  state.sourceDocId = doc.id;
  state.sourceLoading = true;
  state.sourceError = '';
  const info = $('#sourcePageInfo');
  const content = $('#sourceContent');
  const prev = $('#sourcePrev');
  const next = $('#sourceNext');
  if (info) info.textContent = '加载中…';
  if (content) content.textContent = '加载中…';
  if (prev) prev.disabled = true;
  if (next) next.disabled = true;
  try {
    const data = await api(`/api/documents/${doc.id}/text?page=${targetPage}`);
    if (token !== sourceToken || state.sourceDocId !== doc.id) return; // 防止切文档或连点翻页后旧响应覆盖
    state.sourcePage = data.page;
    state.sourceTotal = data.total;
    state.sourceLoading = false;
    if (info) info.textContent = `第 ${data.page} / ${data.total} 页`;
    if (content) content.textContent = data.text || '（本页无文字）';
    if (prev) prev.disabled = data.page <= 1;
    if (next) next.disabled = data.page >= data.total;
  } catch (error) {
    if (token !== sourceToken || state.sourceDocId !== doc.id) return;
    state.sourceLoading = false;
    state.sourceError = error.message;
    if (info) info.textContent = '';
    if (content) content.textContent = error.message;
    if (prev) prev.disabled = (state.sourcePage || 1) <= 1;
    if (next) next.disabled = !state.sourceTotal || (state.sourcePage || 1) >= state.sourceTotal;
  }
}

function bindSourceControls() {
  $('#sourcePrev')?.addEventListener('click', () => loadSourcePage((state.sourcePage || 1) - 1));
  $('#sourceNext')?.addEventListener('click', () => loadSourcePage((state.sourcePage || 1) + 1));
}

/* ---------- 风险审查 / 对话 ---------- */

let reviewToken = 0;
let reviewAbort = null;
const REVIEW_ERR_LABEL = {
  invalid_party: '审查立场无效，请选择甲方或乙方',
  invalid_text: '合同文本无效',
  invalid_history: '对话上下文格式有误，请重新打开审查',
  document_not_found: '文档不存在，可能已被删除',
  empty_document: '文档内容为空，无法审查',
  review_failed: '审查失败，请稍后重试'
};

function renderReviewMarkdown(text) {
  const lines = String(text || '').split(/\r?\n/);
  const out = [];
  let inList = false;
  const closeList = () => { if (inList) { out.push('</ul>'); inList = false; } };
  lines.forEach((raw) => {
    const line = raw.trimEnd();
    if (!line.trim()) { closeList(); out.push('<div class="rv-space"></div>'); return; }
    let html = esc(line);
    html = html.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
    const heading = html.match(/^(#{1,4})\s+(.*)$/);
    if (heading) { closeList(); out.push(`<div class="rv-h rv-h${heading[1].length}">${heading[2]}</div>`); return; }
    const bullet = html.match(/^\s*[-*]\s+(.*)$/);
    const numbered = html.match(/^\s*\d+[.、]\s*(.*)$/);
    if (bullet || numbered) {
      if (!inList) { out.push('<ul class="rv-list">'); inList = true; }
      out.push(`<li>${bullet ? bullet[1] : numbered[1]}</li>`);
      return;
    }
    closeList();
    out.push(`<div class="rv-p">${html}</div>`);
  });
  closeList();
  return out.join('');
}

function renderReviewThread() {
  const node = $('#reviewThread');
  if (!node) return;
  if (!state.reviewThread.length) {
    node.innerHTML = '<div class="review-empty">先确认立场，然后提问；缺省问题将进行整体风险审查。</div>';
    return;
  }
  node.innerHTML = state.reviewThread.map((turn, index) => {
    const q = `<div class="rv-msg rv-user">
      <div class="rv-role">提问 · ${esc(turn.party || '甲方')}立场</div>
      <div class="rv-bubble">${esc(turn.question || '整体风险审查')}</div>
    </div>`;
    let a = `<div class="rv-msg rv-loading">
      <div class="rv-role">审查助手</div>
      <div class="rv-bubble">审查中…</div>
    </div>`;
    if (turn.answer !== undefined && turn.answer !== null) {
      const meta = [
        turn.party ? `${esc(turn.party)}立场` : '',
        turn.modelUsed ? esc(turn.modelUsed) : '',
        turn.latencyMs ? `${(turn.latencyMs / 1000).toFixed(1)} 秒` : ''
      ].filter(Boolean).join(' · ');
      a = `<div class="rv-msg rv-ai">
        <div class="rv-role">审查报告 · ${meta || '风险审查'}</div>
        <div class="rv-bubble">
          <div class="rv-report">${renderReviewMarkdown(turn.answer)}</div>
          ${turn.truncated ? '<div class="rv-truncated">正文已截断，建议分段发送以获得完整审查。</div>' : ''}
        </div>
      </div>`;
    } else if (turn.error) {
      a = `<div class="rv-msg rv-err">
        <div class="rv-role">审查助手</div>
        <div class="rv-bubble">${esc(turn.error)}</div>
      </div>`;
    }
    return `<div class="rv-turn" data-turn="${index}">${q}${a}</div>`;
  }).join('');
  node.scrollTop = node.scrollHeight;
}

// 审查面板骨架：知识库状态条 + 立场/问题输入 + 对话区，渲染进 #panelReview
function reviewPanelHtml(doc) {
  const busy = Boolean(state.reviewBusy);
  return `
    <div class="review-pane">
      ${kbStripHtml()}
      <div class="review-setup">
        <label class="review-party">审查立场
          <select id="reviewParty">
            <option value="甲方"${state.reviewParty === '甲方' ? ' selected' : ''}>甲方</option>
            <option value="乙方"${state.reviewParty === '乙方' ? ' selected' : ''}>乙方</option>
          </select>
        </label>
        <span class="hint" id="reviewDocHint">${doc?.id
          ? `对《${esc(doc.filename || '当前文档')}》进行审查，对话随文档保留`
          : '请先选择一份文档再进行风险审查'}</span>
        ${state.reviewThread.length
          ? '<button class="button small ghost" id="reviewClear" type="button">清空对话</button>'
          : ''}
      </div>
      <div id="reviewThread" class="review-thread" aria-live="polite"></div>
      <div class="review-input-row">
        <input id="reviewQuestion" class="text" value="${esc(state.reviewDraft)}"
          placeholder="例如：帮我审查付款和验收条款的风险（留空则做整体风险审查）" />
        <button class="button primary" id="reviewSend" type="button" ${busy ? 'disabled' : ''}>${busy ? '审查中' : '发送'}</button>
        <button class="button ghost" id="reviewStop" type="button" ${busy ? '' : 'hidden'}>中止</button>
      </div>
      <div id="reviewNotice" class="notice" hidden></div>
    </div>`;
}

function bindReviewPanel() {
  const party = $('#reviewParty');
  const question = $('#reviewQuestion');
  const send = $('#reviewSend');
  if (!party || !question || !send) return;
  party.addEventListener('change', () => { state.reviewParty = party.value; });
  question.addEventListener('input', () => { state.reviewDraft = question.value; });
  question.addEventListener('keydown', (event) => {
    if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      sendReviewRequest();
    }
  });
  send.addEventListener('click', sendReviewRequest);
  $('#reviewStop')?.addEventListener('click', stopReviewRequest);
  $('#reviewClear')?.addEventListener('click', clearReviewThread);
  renderReviewThread();
  syncReviewControls();
}

async function clearReviewThread() {
  if (state.reviewBusy) return;
  if (!window.confirm('确定清空当前文档的全部审查对话？')) return;
  const docId = state.currentDoc?.id;
  const token = ++reviewToken;
  if (docId) {
    try {
      await api(`/api/documents/${docId}/reviews`, { method: 'DELETE' });
    } catch (error) {
      toast(error.message, 'err');
      return;
    }
    if (token !== reviewToken || state.reviewDocId !== docId) return;
  }
  state.reviewThread = [];
  hideNotice('#reviewNotice');
  renderReviewThread();
  syncReviewTabCount();
  syncReviewClear();
}

function syncReviewTabCount() {
  const tab = $('#tabReview');
  if (!tab) return;
  const count = state.reviewThread.length;
  const badge = tab.querySelector('.tab-count');
  if (count) {
    if (badge) badge.textContent = String(count);
    else tab.insertAdjacentHTML('beforeend', `<span class="tab-count">${count}</span>`);
  } else if (badge) {
    badge.remove();
  }
}

function syncReviewControls() {
  const send = $('#reviewSend');
  const stop = $('#reviewStop');
  if (send) {
    send.disabled = Boolean(state.reviewBusy);
    send.textContent = state.reviewBusy ? '审查中' : '发送';
  }
  if (stop) stop.hidden = !state.reviewBusy;
  syncReviewClear();
}

// 「清空对话」只在有对话时出现；不重建整个面板，避免打断输入
function syncReviewClear() {
  const setup = document.querySelector('.review-setup');
  if (!setup) return;
  const existing = $('#reviewClear');
  const want = state.reviewThread.length > 0;
  if (want && !existing) {
    const button = document.createElement('button');
    button.className = 'button small ghost';
    button.id = 'reviewClear';
    button.type = 'button';
    button.textContent = '清空对话';
    button.addEventListener('click', clearReviewThread);
    setup.appendChild(button);
  } else if (!want && existing) {
    existing.remove();
  }
}

// 切换文档：作废并中止在途请求，对话记录按文档隔离重置
function resetReviewSession(documentId) {
  reviewToken += 1;
  if (reviewAbort) {
    reviewAbort.abort();
    reviewAbort = null;
  }
  state.reviewBusy = false;
  state.reviewThread = [];
  state.reviewDraft = '';
  state.reviewParty = '甲方';
  state.reviewDocId = documentId || null;
  hideNotice('#reviewNotice');
  state.sourcePages = [];
  state.sourcePage = 1;
  state.sourceTotal = 0;
  state.sourceDocId = documentId || null;
  state.sourceLoading = false;
  state.sourceError = '';
  sourceToken += 1;
}
async function loadReviewHistory(documentId) {
  if (!documentId) return;
  const token = reviewToken;
  try {
    const data = await api(`/api/documents/${documentId}/reviews`);
    if (token !== reviewToken || state.reviewDocId !== documentId) return;

    const records = data.messages || [];
    state.reviewThread = records.map((r) => ({
      question: r.question === '整体风险审查' ? '' : r.question,
      party: r.party || '甲方',
      answer: r.answer || '',
      modelUsed: r.modelUsed || undefined,
      truncated: Boolean(r.truncated),
    }));
    renderReviewThread();
    syncReviewTabCount();
    syncReviewClear();
  } catch (_error) {
    // 拉取历史失败不打断主流程
  }
}

function stopReviewRequest() {
  if (!state.reviewBusy) return;
  reviewToken += 1; // 作废在途响应
  if (reviewAbort) {
    reviewAbort.abort();
    reviewAbort = null;
  }
  const turn = state.reviewThread[state.reviewThread.length - 1];
  if (turn && turn.answer === undefined && !turn.error) {
    turn.error = '已中止本次审查';
  }
  state.reviewBusy = false;
  syncReviewControls();
  renderReviewThread();
}

async function sendReviewRequest() {
  if (state.reviewBusy) return;
  const input = $('#reviewQuestion');
  const question = (input?.value || '').trim();
  const party = $('#reviewParty')?.value || state.reviewParty || '甲方';
  state.reviewParty = party;
  const doc = state.currentDoc;
  if (!doc?.id) {
    showNotice('#reviewNotice', 'err', '请先选择一份文档再进行风险审查');
    return;
  }

  const turn = { question, party, answer: undefined };
  state.reviewThread.push(turn);
  renderReviewThread();
  syncReviewTabCount();
  syncReviewClear();
  if (input) input.value = '';
  state.reviewDraft = '';
  hideNotice('#reviewNotice');

  const history = state.reviewThread
    .slice(0, -1)
    .filter((item) => item.answer !== undefined && item.answer !== null)
    .flatMap((item) => [
      { role: 'user', content: item.question || '整体风险审查' },
      { role: 'assistant', content: String(item.answer).replace(/<[^>]+>/g, '').slice(0, 4000) }
    ]);

  const body = { documentId: doc.id, party };
  if (question) body.question = question;
  if (history.length) body.history = history;
  const model = $('#extractModel')?.value;
  if (model) body.model = model;

  const token = ++reviewToken;
  const controller = new AbortController();
  reviewAbort = controller;
  state.reviewBusy = true;
  syncReviewControls();

  try {
    const data = await api('/api/review', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
      signal: controller.signal
    });
    if (token !== reviewToken) return;
    turn.answer = data.answer ?? '';
    turn.party = data.party ?? party;
    turn.truncated = Boolean(data.truncated);
    turn.modelUsed = data.modelUsed;
    turn.latencyMs = data.latencyMs;
  } catch (error) {
    if (token !== reviewToken) return;
    if (error?.name === 'AbortError') {
      if (turn.answer === undefined && !turn.error) turn.error = '已中止本次审查';
    } else {
      const code = error?.code;
      turn.error = REVIEW_ERR_LABEL[code] || error.message;
    }
  } finally {
    if (token === reviewToken) {
      reviewAbort = null;
      state.reviewBusy = false;
      syncReviewControls();
      renderReviewThread();
    }
  }
}

async function rerunExtraction(documentId) {
  const model = $('#extractModel').value;
  try {
    await api(`/api/documents/${documentId}/extract`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ model, templateId: currentTemplateId() })
    });
    toast('已重新排队抽取');
    await loadJobs();
  } catch (error) {
    toast(error.message, 'err');
  }
}

async function saveReview() {
  const extraction = state.extraction;
  if (!extraction) return;
  const corrections = {};
  $$('#detailPane [data-field]').forEach((input) => {
    const key = input.dataset.field;
    const original = extraction.fields?.[key]?.value || '';
    const value = input.value.trim();
    if (value !== original.trim()) corrections[key] = value;
  });
  if (!Object.keys(corrections).length) {
    toast('没有修改需要保存');
    return;
  }
  try {
    const result = await api(`/api/extractions/${extraction.id}/review`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ corrections, note: $('#reviewNote')?.value.trim() || '' })
    });
    state.extractions = state.extractions.map((item) =>
      item.id === result.extraction.id ? { ...item, ...result.extraction } : item
    );
    renderDetail(state.currentDoc, result.extraction);
    toast(`已保存 ${Object.keys(corrections).length} 项修改`);
  } catch (error) {
    toast(error.message, 'err');
  }
}

/* ---------- 规则 ---------- */

async function loadRules() {
  try {
    const status = $('#ruleStatusFilter')?.value || '';
    const data = await api(`/api/rules${status ? `?status=${status}` : ''}`);
    state.rules = data.rules || [];
    renderRules();
    const activeCount = state.rules.filter((rule) => rule.status === 'active').length;
    if ($('#ruleCount')) $('#ruleCount').textContent = activeCount;
  } catch (error) {
    toast(error.message, 'err');
  }
}

function renderRules() {
  const list = $('#ruleList');
  $('#ruleSummary').textContent = `${state.rules.length} 条`;
  if (!state.rules.length) {
    list.innerHTML = '<div class="register-empty">没有规则。新建或导入后，抽取时会按条款检索并注入。</div>';
    return;
  }
  list.innerHTML = state.rules.map((rule) => `
    <div class="rule-row">
      <div>
        <div class="title">${esc(rule.title)} <span class="version">v${esc(rule.version || 1)}</span></div>
        <div class="content">${esc(rule.content)}</div>
        <div class="tags">
          <span>${esc(rule.scope || 'general')}</span>
          ${(rule.fields || []).map((field) => `<span>${esc(field)}</span>`).join('')}
          ${rule.source?.note ? `<span>${esc(rule.source.note)}</span>` : ''}
        </div>
      </div>
      <div><span class="state ${esc(rule.status)}">${esc(STATUS_LABEL[rule.status] || rule.status)}</span></div>
      <div class="priority">${rule.priority}</div>
      <div class="rule-actions">
        <button data-act="toggle" data-id="${esc(rule.id)}" type="button">${rule.status === 'active' ? '停用' : '启用'}</button>
        <button data-act="history" data-id="${esc(rule.id)}" type="button">历史</button>
        <button data-act="edit" data-id="${esc(rule.id)}" type="button">编辑</button>
        <button data-act="delete" data-id="${esc(rule.id)}" type="button">删除</button>
      </div>
    </div>`).join('');

  list.querySelectorAll('[data-act]').forEach((button) => {
    button.addEventListener('click', () => {
      const rule = state.rules.find((item) => item.id === button.dataset.id);
      if (!rule) return;
      if (button.dataset.act === 'edit') openRuleModal(rule);
      if (button.dataset.act === 'history') openHistoryModal(rule);
      if (button.dataset.act === 'delete') deleteRule(rule.id);
      if (button.dataset.act === 'toggle') toggleRule(rule);
    });
  });
}

async function toggleRule(rule) {
  try {
    await api(`/api/rules/${rule.id}`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ status: rule.status === 'active' ? 'disabled' : 'active' })
    });
    await loadRules();
  } catch (error) {
    showNotice('#ruleNotice', 'err', error.message);
  }
}

async function deleteRule(ruleId) {
  if (!window.confirm('确定删除这条规则？')) return;
  try {
    await api(`/api/rules/${ruleId}`, { method: 'DELETE' });
    await loadRules();
  } catch (error) {
    showNotice('#ruleNotice', 'err', error.message);
  }
}

function openRuleModal(rule) {
  state.editingRule = rule;
  $('#modalTitle').textContent = rule ? '编辑规则' : '新建规则';
  $('#ruleTitle').value = rule?.title || '';
  $('#ruleContent').value = rule?.content || '';
  $('#ruleScope').value = rule?.scope || 'general';
  $('#ruleStatus').value = rule?.status || 'draft';
  $('#rulePriority').value = rule?.priority ?? 50;
  $('#ruleSource').value = rule?.source?.url || rule?.source?.note || '';
  $('#ruleFields').innerHTML = state.fields.map((field) => `
    <label><input type="checkbox" value="${esc(field.key)}" ${(rule?.fields || []).includes(field.key) ? 'checked' : ''} />${esc(field.label)}</label>
  `).join('');
  $('#modal').hidden = false;
}

function closeModal() {
  $('#modal').hidden = true;
  state.editingRule = null;
}

async function openHistoryModal(rule) {
  // 记录当前弹窗对应的规则；关闭或切换到别的规则后，旧请求结果直接丢弃，避免竞态覆盖。
  state.historyRuleId = rule.id;
  $('#historyTitle').textContent = `规则历史 · ${rule.title}`;
  const list = $('#historyList');
  list.innerHTML = '<div class="history-empty">加载中…</div>';
  $('#historyModal').hidden = false;
  try {
    const data = await api(`/api/rules/${encodeURIComponent(rule.id)}/versions`);
    if (state.historyRuleId !== rule.id) return; // 规则已切换/弹窗已关，丢弃过期响应
    if (!data.versions || !data.versions.length) {
      list.innerHTML = '<div class="history-empty">这条规则还没有变更历史，当前是 v1。</div>';
      return;
    }
    list.innerHTML = data.versions.map((version) => {
      const snapshot = version.snapshot || {};
      const source = snapshot.source || {};
      const sourceText = source.note || source.url || '—';
      return `
        <div class="history-item">
          <div class="history-head">
            <strong>v${esc(version.version)}</strong>
            <span>${esc(fmtDate(version.changedAt))}</span>
          </div>
          <div class="history-note">${esc(version.changeNote || '—')}</div>
          <div class="history-snapshot">
            <div>标题：${esc(snapshot.title || '—')}</div>
            <div>内容：${esc(snapshot.content || '—')}</div>
            <div>状态：${esc(STATUS_LABEL[snapshot.status] || snapshot.status || '—')} · 优先级：${esc(snapshot.priority ?? 50)} · 范围：${esc(snapshot.scope || 'general')}</div>
            <div>来源：${esc(sourceText)}</div>
          </div>
        </div>`;
    }).join('');
  } catch (error) {
    if (state.historyRuleId !== rule.id) return; // 过期请求的错误也不覆盖当前弹窗
    list.innerHTML = `<div class="history-empty">加载失败：${esc(error.message)}</div>`;
  }
}

function closeHistoryModal() {
  $('#historyModal').hidden = true;
  state.historyRuleId = null; // 关闭即作废旧请求，重开时不会拿到上一规则的残留结果
}

async function saveRule() {
  const fields = $$('#ruleFields input:checked').map((input) => input.value);
  const sourceText = $('#ruleSource').value.trim();
  const payload = {
    title: $('#ruleTitle').value.trim(),
    content: $('#ruleContent').value.trim(),
    scope: $('#ruleScope').value,
    status: $('#ruleStatus').value,
    priority: Number($('#rulePriority').value) || 50,
    fields,
    source: sourceText ? { type: 'manual', note: sourceText } : { type: 'manual' }
  };
  if (!payload.content) {
    showNotice('#ruleNotice', 'err', '规则内容不能为空');
    return;
  }
  try {
    if (state.editingRule) {
      await api(`/api/rules/${state.editingRule.id}`, {
        method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload)
      });
    } else {
      await api('/api/rules', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload)
      });
    }
    closeModal();
    hideNotice('#ruleNotice');
    await loadRules();
  } catch (error) {
    showNotice('#ruleNotice', 'err', error.message);
  }
}

async function importRules() {
  const text = $('#importText').value.trim();
  if (!text) {
    showNotice('#ruleNotice', 'err', '请先粘贴规则文本');
    return;
  }
  const source = $('#importSource').value.trim();
  try {
    const result = await api('/api/rules/import', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        text,
        scope: 'general',
        fields: [],
        source: source ? { type: 'manual', note: source } : { type: 'manual' }
      })
    });
    $('#importText').value = '';
    const skipped = result.skipped?.length || 0;
    const conflicts = result.conflicts?.length || 0;
    let message = `已导入 ${result.count} 条草稿，确认后启用`;
    if (skipped) message += `；跳过重复 ${skipped} 条`;
    if (conflicts) message += `；疑似冲突 ${conflicts} 条`;
    showNotice('#ruleNotice', '', message);
    await loadRules();
  } catch (error) {
    showNotice('#ruleNotice', 'err', error.message);
  }
}

// ---- #21 文档导入：拆条 → 候选确认 → 入库 ----
async function splitDocument() {
  const text = $('#docImportText').value.trim();
  if (!text) {
    showNotice('#ruleNotice', 'err', '请先粘贴要导入的规范文档');
    return;
  }
  const note = $('#docImportSource').value.trim();
  const source = note ? { type: 'import', note } : { type: 'import', note: '文档导入' };
  $('#docSplitBtn').disabled = true;
  $('#docSplitBtn').textContent = '拆条中…';
  try {
    const result = await api('/api/rules/split', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text, source })
    });
    state.candidates = result.candidates || [];
    if (!state.candidates.length) {
      showNotice('#ruleNotice', 'err', '没有拆出可用规则，请检查文档内容');
      return;
    }
    $('#candidateTitle').textContent = `拆条候选 · ${state.candidates.length} 条`;
    const hint = result.method === 'fallback'
      ? `模型拆条不可用，已按段落切分。${result.warning || ''}`
      : '勾选要入库的规则，内容可直接修改。';
    $('#candidateHint').textContent = hint;
    renderCandidates();
    $('#candidateModal').hidden = false;
  } catch (error) {
    showNotice('#ruleNotice', 'err', error.message);
  } finally {
    $('#docSplitBtn').disabled = false;
    $('#docSplitBtn').textContent = '拆成候选';
  }
}

function renderCandidates() {
  const list = $('#candidateList');
  list.innerHTML = state.candidates.map((c, i) => `
    <div class="candidate-item" data-index="${i}">
      <label class="candidate-check">
        <input type="checkbox" class="candidate-pick" data-index="${i}" checked />
        <span class="candidate-no">#${i + 1}</span>
      </label>
      <div class="candidate-body">
        <input class="text candidate-title" data-index="${i}" value="${esc(c.title || '')}" placeholder="标题" />
        <textarea class="candidate-content" data-index="${i}" rows="2" placeholder="规则内容"></textarea>
        <div class="candidate-meta">
          <span>范围：${esc(c.scope || 'general')}</span>
          <span>字段：${esc((c.fields || []).join('、') || '—')}</span>
          <span>置信度：${esc(c.confidence ?? '—')}</span>
          <span>来源：${esc(c.source?.note || c.source?.url || '—')}</span>
        </div>
      </div>
    </div>`).join('');
  // textarea 用 DOM value 赋值：保留 & < > 等原文，又不会被内容里的 </textarea> 破坏结构
  state.candidates.forEach((c, i) => {
    const node = $(`.candidate-content[data-index="${i}"]`);
    if (node) node.value = c.content || '';
  });
}

function closeCandidateModal() {
  $('#candidateModal').hidden = true;
}

async function confirmCandidates() {
  const picked = $$('.candidate-pick').filter((box) => box.checked);
  if (!picked.length) {
    showNotice('#ruleNotice', 'err', '请至少勾选一条候选');
    return;
  }
  // 用 DOM 里的当前值（允许用户在弹窗里改过内容），并带上候选的 scope/fields
  const chosen = picked.map((box) => {
    const i = Number(box.dataset.index);
    const candidate = state.candidates[i] || {};
    const title = $(`.candidate-title[data-index="${i}"]`).value.trim();
    const content = $(`.candidate-content[data-index="${i}"]`).value.trim();
    return {
      index: i,  // 保留原始索引，便于按成功/失败定位候选
      title,
      content,
      scope: candidate.scope || 'general',
      fields: candidate.fields || [],
      source: candidate.source || {}
    };
  }).filter((c) => c.content.length >= 6);  // 与后端 import/create 的 >= 6 阈值对齐
  if (!chosen.length) {
    showNotice('#ruleNotice', 'err', '勾选的规则内容太短（至少 6 个字）');
    return;
  }
  const sourceNote = $('#docImportSource').value.trim() || '文档导入';
  $('#candidateConfirm').disabled = true;
  $('#candidateConfirm').textContent = '入库中…';
  try {
    // 逐条 create，保留用户编辑的标题与 LLM 给出的 scope/fields/source。
    // 并发提交 + allSettled：某条失败不影响已入库的其余条，按实际成功数提示并刷新。
    const settle = await Promise.allSettled(chosen.map((c) => api('/api/rules', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        title: c.title,
        content: c.content,
        scope: c.scope,
        fields: c.fields,
        source: { ...c.source, type: c.source.type || 'import', note: c.source.note || sourceNote },
        status: 'draft'
      })
    })));
    const created = settle.filter((r) => r.status === 'fulfilled').length;
    const failed = settle.length - created;
    if (failed) {
      // 保留弹窗与原文输入：把已成功入库的候选从 state 中移除，仅在弹窗里留下失败项，
      // 用户手改过的内容不丢失，可直接改完重试失败项（全成功后才关弹窗、清空原文）。
      const failedCandidates = [];
      settle.forEach((r, i) => {
        if (r.status === 'fulfilled') return;
        const original = state.candidates[chosen[i].index] || {};
        failedCandidates.push({
          ...original,
          title: chosen[i].title,
          content: chosen[i].content,
          scope: chosen[i].scope,
          fields: chosen[i].fields,
          source: chosen[i].source
        });
      });
      state.candidates = failedCandidates;
      renderCandidates();
      $('#candidateTitle').textContent = `待重试候选 · ${state.candidates.length} 条`;
      showNotice('#ruleNotice', 'err', `已入库 ${created} 条，${failed} 条失败；失败候选已保留，请修改后重试失败项`);
    } else {
      showNotice('#ruleNotice', '', `已从文档导入 ${created} 条草稿`);
      closeCandidateModal();
      $('#docImportText').value = '';
    }
    await loadRules();
  } catch (error) {
    showNotice('#ruleNotice', 'err', error.message);
  } finally {
    $('#candidateConfirm').disabled = false;
    $('#candidateConfirm').textContent = '确认入库';
  }
}

async function searchRules() {
  const text = $('#searchText').value.trim();
  if (!text) {
    showNotice('#ruleNotice', 'err', '请先输入要测试的条款');
    return;
  }
  try {
    const result = await api('/api/rules/search', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text, limit: 5 })
    });
    const box = $('#searchResult');
    if (!result.rules.length) {
      box.innerHTML = '<div class="search-hit">没有命中启用中的规则。</div>';
      return;
    }
    box.innerHTML = result.rules.map((rule) => `
      <div class="search-hit">
        <strong>${esc(rule.title)}</strong>
        <span>相关度 ${rule.score}</span>
      </div>`).join('');
  } catch (error) {
    showNotice('#ruleNotice', 'err', error.message);
  }
}

/* ---------- 设置 ---------- */

async function loadSettings() {
  try {
    const data = await api('/api/settings');
    await loadTemplates();
    const providerBlocks = Object.entries(data.providers).map(([name, provider]) => `
      <section class="settings-block">
        <h2>${esc(name)}</h2>
        <div class="base">${esc(provider.baseUrl)}</div>
        <div class="settings-row">
          <span>状态</span>
          <span class="state-line ${provider.configured ? 'ok' : 'warn'}">
            ${provider.requiresKey
              ? (provider.configured ? `已配置（${esc(provider.source)}）` : '未配置 Key')
              : '本地渠道，无需 Key'}
          </span>
        </div>
        ${provider.requiresKey ? `
          <div class="row">
            <input class="text" type="password" data-key-input="${esc(name)}" placeholder="粘贴 API Key" autocomplete="off" />
            <button class="button small" data-key-save="${esc(name)}" type="button">保存</button>
          </div>` : ''}
      </section>`).join('');

    const modelRows = data.models.map((model) => `
      <div class="settings-row model">
        <span>${esc(model.label)}</span>
        <span class="value state-line ${model.available ? 'ok' : 'warn'}">
          ${esc(model.alias)}${model.available ? '' : ' · 缺少 Key'}${model.recommended ? ' · 推荐' : ''}
        </span>
      </div>`).join('');

    const installed = data.ollamaModels || [];
    const currentLocal = data.localModel || '';
    const localOptions = installed.length
      ? installed.map((name) => `<option value="${esc(name)}"${name === currentLocal ? ' selected' : ''}>${esc(name)}</option>`).join('')
      : '';
    const localModelBlock = `
      <section class="settings-block wide">
        <h2>本地模型</h2>
        <div class="base">已安装的 Ollama 模型${installed.length ? '' : '（未检测到，请先启动 Ollama 或手动填写模型名）'}。</div>
        <div class="row">
          <input class="text" id="localModelInput" list="ollamaModelList"
                 placeholder="如 qwen3:8b 或 qwen3.5:4b" value="${esc(currentLocal)}" />
          <datalist id="ollamaModelList">${localOptions}</datalist>
          <button class="button small" id="localModelSave" type="button">保存</button>
        </div>
      </section>`;

    const templateRows = state.templates.map((tpl) => `
      <div class="settings-row">
        <span>${esc(tpl.name)}
          <span class="value">v${tpl.version} · ${Array.isArray(tpl.fields) ? tpl.fields.length : 0} 字段${tpl.builtin ? ' · 内置' : ''}</span>
        </span>
        <span class="row-actions">
          <button class="button small" data-template-edit="${esc(tpl.id)}" type="button">编辑</button>
          ${tpl.builtin ? '' : `<button class="button small ghost" data-template-del="${esc(tpl.id)}" type="button">删除</button>`}
        </span>
      </div>`).join('');

    $('#settingsGrid').innerHTML = `${providerBlocks}
      <section class="settings-block wide">
        <h2>模型</h2>
        <div class="base">默认 ${esc(data.defaultModel)}，不可用时回退 ${esc(data.fallbackModel || '无')}</div>
        ${modelRows}
      </section>
      ${localModelBlock}
      <section class="settings-block wide">
        <h2>字段模板</h2>
        <div class="base">上传与抽取时按所选模板生成字段，当前 ${state.templates.length} 个模板</div>
        ${templateRows || '<div class="base">暂无模板</div>'}
        <div class="row">
          <button class="button small" id="newTemplateBtn" type="button">新建模板</button>
        </div>
      </section>`;

    $('#localModelSave')?.addEventListener('click', async () => {
      const value = $('#localModelInput').value.trim();
      if (!value) { showNotice('#settingsNotice', 'err', '本地模型名不能为空'); return; }
      try {
        await api('/api/settings/local-model', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ model: value })
        });
        showNotice('#settingsNotice', '', '本地模型已保存，重新抽取时生效');
        await loadSettings();
        await loadHealth();
      } catch (error) {
        showNotice('#settingsNotice', 'err', error.message);
      }
    });

    $('#newTemplateBtn')?.addEventListener('click', () => openTemplateModal(null));
    $('#settingsGrid').querySelectorAll('[data-template-edit]').forEach((button) => {
      button.addEventListener('click', () => {
        const tpl = state.templates.find((item) => item.id === button.dataset.templateEdit);
        if (tpl) openTemplateModal(tpl);
      });
    });
    $('#settingsGrid').querySelectorAll('[data-template-del]').forEach((button) => {
      button.addEventListener('click', () => removeTemplate(button.dataset.templateDel));
    });

    $('#settingsGrid').querySelectorAll('[data-key-save]').forEach((button) => {
      button.addEventListener('click', async () => {
        const name = button.dataset.keySave;
        const input = $('#settingsGrid').querySelector(`[data-key-input="${name}"]`);
        try {
          await api('/api/settings/provider', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ provider: name, apiKey: input.value.trim() })
          });
          input.value = '';
          showNotice('#settingsNotice', '', '已保存，立即生效');
          await loadSettings();
          await loadHealth();
        } catch (error) {
          showNotice('#settingsNotice', 'err', error.message);
        }
      });
    });
  } catch (error) {
    showNotice('#settingsNotice', 'err', error.message);
  }
}

init();
