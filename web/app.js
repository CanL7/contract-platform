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
  editingRule: null
};

const KIND_LABEL = { pdf: 'PDF', docx: 'Word', text: '文本' };
const STATUS_LABEL = { active: '已启用', draft: '草稿', disabled: '已停用' };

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
    throw new Error(body?.error?.message || body?.detail || `请求失败（HTTP ${response.status}）`);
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
  await Promise.all([loadHealth(), loadRules()]);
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
  $('#compareClose').addEventListener('click', closeCompare);
  $('#compareA').addEventListener('change', renderCompare);
  $('#compareB').addEventListener('change', renderCompare);
  $('#newRuleBtn').addEventListener('click', () => openRuleModal(null));
  $('#ruleStatusFilter').addEventListener('change', loadRules);
  $('#importBtn').addEventListener('click', importRules);
  $('#searchBtn').addEventListener('click', searchRules);
  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape') { closeModal(); closeCompare(); }
  });
}

function showView(view) {
  state.view = view;
  $$('.view').forEach((section) => { section.hidden = section.id !== `${view}View`; });
  $$('.nav-item').forEach((item) => item.classList.toggle('active', item.dataset.view === view));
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
    await api('/api/jobs', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ documentIds, model })
    });
    toast(`已加入队列 ${documentIds.length} 项`);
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
  const done = jobs.filter((job) => SETTLED_STATUS.has(job.status)).length;
  const running = jobs.filter((job) => job.status === 'running').length;
  const summary = jobs.length
    ? `${done}/${jobs.length} 完成 · ${running}/${state.queueConcurrency} 处理中`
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
}

async function jobAction(action, jobId) {
  try {
    if (action === 'retry') await api(`/api/jobs/${jobId}/retry`, { method: 'POST' });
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
      <p>抽取结果会把每个字段和原文摆在一起，复核时不用在文档和表单之间来回切。</p>
      <ol>
        <li>上传 PDF、Word 或文本，平台自动分块。</li>
        <li>规则库按条款检索，命中后注入本次抽取。</li>
        <li>每个字段带原文引用，引用会回查，查不到就丢弃。</li>
      </ol>
    </div>`;
}

function renderDetail(doc, extraction) {
  state.currentDoc = doc;
  state.extraction = extraction;
  const pane = $('#detailPane');

  const facts = [
    `<span>${esc(KIND_LABEL[doc.kind] || doc.kind)}</span>`,
    `<span><span class="num">${doc.pages}</span> 页</span>`,
    `<span><span class="num">${doc.chars}</span> 字</span>`
  ];
  if (extraction) {
    facts.push(`<span>抽取于 <span class="num">${fmtDate(extraction.createdAt)}</span></span>`);
    facts.push(`<span>模型 <span class="num">${esc(extraction.modelUsed)}</span></span>`);
    facts.push(`<span><span class="num">${(extraction.latencyMs / 1000).toFixed(1)}</span> 秒</span>`);
    if (extraction.fallback) facts.push('<span>已回退模型</span>');
  }

  const head = `
    <div class="doc-head">
      <h2>${esc(doc.filename)}</h2>
      <div class="facts">${facts.join('')}</div>
      <div class="doc-actions">
        <button class="button primary" id="runBtn" type="button">${extraction ? '重新抽取' : '开始抽取'}</button>
        ${extraction ? '<button class="button" id="exportXlsx" type="button">导出 Excel</button>' : ''}
        ${extraction ? '<button class="button" id="exportJson" type="button">导出 JSON</button>' : ''}
        <button class="button ghost" id="deleteBtn" type="button">删除</button>
      </div>
    </div>`;

  if (!extraction) {
    pane.innerHTML = `${head}
      <div class="pane-empty" style="margin-top: 42px">
        <p>这份合同还没有抽取记录。选择模型后开始，云端通常 6–20 秒，本地模型约 30 秒。</p>
      </div>`;
    $('#runBtn').addEventListener('click', () => rerunExtraction(doc.id));
    $('#deleteBtn').addEventListener('click', () => removeDocument(doc.id));
    return;
  }

  const versionStrip = renderVersionStrip(extraction);
  const fields = extraction.fields || {};
  const rows = state.fields.map((field, index) => {
    const item = fields[field.key];
    const delay = Math.min(index * 24, 240);
    if (!item) {
      return `<div class="proof-row" style="animation-delay:${delay}ms">
        <div class="field-label">${esc(field.label)}</div>
        <div class="field-value missing">未在合同中找到</div>
      </div>`;
    }
    const page = item.page ? `<span class="pagemark">第 ${item.page} 页</span>` : '';
    const quote = item.quote
      ? `<details><summary>原文</summary><div class="quote">${esc(item.quote)}</div></details>`
      : '';
    return `<div class="proof-row" style="animation-delay:${delay}ms">
      <div class="field-label">${esc(item.label || field.label)}</div>
      <div>
        <div class="field-value">${esc(item.value)}${page}</div>
        ${quote}
      </div>
    </div>`;
  }).join('');

  const notes = [];
  const stats = extraction.stats || {};
  const missing = extraction.missing || [];
  const total = state.fields.length || 12;
  const missingLabels = missing.map((key) => state.fields.find((field) => field.key === key)?.label || key);
  notes.push(`<div class="note-item ${missing.length ? 'warn' : 'ok'}"><span class="note-title">完整性</span>
    ${missing.length
      ? `字段 ${total - missing.length}/${total}，缺失：${esc(missingLabels.join('、'))}`
      : `字段 ${total}/${total}，全部找到`}</div>`);
  notes.push(`<div class="note-item ${stats.verified === stats.hits ? 'ok' : ''}"><span class="note-title">回查</span>
    命中 ${stats.hits ?? 0} 条候选，${stats.verified ?? 0} 条通过原文核对。</div>`);
  if (extraction.fallback) {
    notes.push(`<div class="note-item warn"><span class="note-title">模型</span>
      请求的 ${esc(extraction.modelRequested)} 不可用，已回退到 ${esc(extraction.modelUsed)}。</div>`);
  }
  (extraction.warnings || []).forEach((warning) => {
    notes.push(`<div class="note-item warn"><span class="note-title">提示</span>${esc(warning)}</div>`);
  });
  if (extraction.rejected?.length) {
    notes.push(`<div class="note-item warn"><span class="note-title">丢弃</span>
      ${extraction.rejected.length} 条引用在原文中核对不到：${esc(extraction.rejected.map((item) => item.key).join('、'))}</div>`);
  }
  if (extraction.rules?.length) {
    notes.push(`<div class="note-item"><span class="note-title">规则</span>
      ${esc(extraction.rules.map((rule) => rule.title).join('、'))}</div>`);
  }

  const reviewInputs = state.fields.map((field) => `
    <label>${esc(field.label)}
      <input data-field="${esc(field.key)}" value="${esc(fields[field.key]?.value || '')}" placeholder="留空表示合同中不存在" />
    </label>`).join('');

  pane.innerHTML = `${head}
    ${versionStrip}
    <div class="result-layout">
      <div>
        <div class="section-label">字段与原文</div>
        <div class="proof-list">${rows}</div>
      </div>
      <aside class="margin-notes">
        <div class="section-label">边注</div>
        ${notes.join('')}
      </aside>
    </div>
    <div class="review-block">
      <div class="section-label">人工复核</div>
      <div class="review-grid">${reviewInputs}</div>
      <textarea id="reviewNote" rows="2" placeholder="复核说明（可选）"></textarea>
      <div class="review-actions">
        <span class="hint">只有改动过的字段会被保存；留空表示合同中不存在。</span>
        <button class="button ghost" id="resetReview" type="button">还原</button>
        <button class="button primary" id="saveReview" type="button">保存复核</button>
      </div>
    </div>`;

  $('#runBtn').addEventListener('click', () => rerunExtraction(doc.id));
  $('#deleteBtn').addEventListener('click', () => removeDocument(doc.id));
  $('#exportXlsx').addEventListener('click', () => { window.location = `/api/extractions/${extraction.id}/export?format=xlsx`; });
  $('#exportJson').addEventListener('click', () => { window.location = `/api/extractions/${extraction.id}/export?format=json`; });
  $('#resetReview').addEventListener('click', () => renderDetail(doc, extraction));
  $('#saveReview').addEventListener('click', saveReview);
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
  let changed = 0;
  const rows = state.fields.map((field) => {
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

async function rerunExtraction(documentId) {
  const model = $('#extractModel').value;
  try {
    await api(`/api/documents/${documentId}/extract`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ model })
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
        <div class="title">${esc(rule.title)}</div>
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
        <button data-act="edit" data-id="${esc(rule.id)}" type="button">编辑</button>
        <button data-act="delete" data-id="${esc(rule.id)}" type="button">删除</button>
      </div>
    </div>`).join('');

  list.querySelectorAll('[data-act]').forEach((button) => {
    button.addEventListener('click', () => {
      const rule = state.rules.find((item) => item.id === button.dataset.id);
      if (!rule) return;
      if (button.dataset.act === 'edit') openRuleModal(rule);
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
    showNotice('#ruleNotice', '', `已导入 ${result.count} 条草稿，确认后启用`);
    await loadRules();
  } catch (error) {
    showNotice('#ruleNotice', 'err', error.message);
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

    $('#settingsGrid').innerHTML = `${providerBlocks}
      <section class="settings-block wide">
        <h2>模型</h2>
        <div class="base">默认 ${esc(data.defaultModel)}，不可用时回退 ${esc(data.fallbackModel || '无')}</div>
        ${modelRows}
      </section>`;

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
