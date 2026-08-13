// AI先知情报助手 - 前端API封装与应用逻辑（零CDN依赖）
const API_BASE = '/api';
let currentUser = null;
let currentPage = '';
let dashboardRefreshTimer = null;
let dashboardRefreshBusy = false;

// ====== API封装 ======
async function api(url, options = {}) {
  const opts = { credentials: 'include', headers: {}, ...options };
  if (opts.body && typeof opts.body === 'object' && !(opts.body instanceof FormData)) {
    opts.headers['Content-Type'] = 'application/json';
    opts.body = JSON.stringify(opts.body);
  }
  const resp = await fetch(API_BASE + url, opts);
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) throw new Error(data.detail || `HTTP ${resp.status}`);
  return data;
}

// ====== 认证 ======
async function checkAuth() {
  try {
    const data = await api('/auth/me');
    currentUser = data.user;
    document.getElementById('userDisplayName').textContent = currentUser.username;
    document.getElementById('userRoleBadge').textContent = getRoleName(currentUser.role);
    showAppropriateMenu();
    let initialPage = ['admin', 'super_admin'].includes(currentUser.role) ? 'dashboard' :
      (currentUser.role === 'reviewer' ? 'review' : 'paper');
    const requestedPage = new URLSearchParams(window.location.search).get('page');
    if (requestedPage === 'review' && ['reviewer', 'admin', 'super_admin'].includes(currentUser.role)) {
      initialPage = 'review';
    }
    navigateTo(initialPage);
    return true;
  } catch (e) {
    const next = `${window.location.pathname}${window.location.search}`;
    window.location.href = `/login.html?next=${encodeURIComponent(next)}`;
    return false;
  }
}

async function logout() {
  try { await api('/auth/logout', { method: 'POST' }); } catch(e) {}
  window.location.href = '/login.html';
}

function getRoleName(role) {
  const map = { individual: '普通用户', reviewer: '审核员', admin: '管理员', super_admin: '超级管理员' };
  return map[role] || role;
}

function showAppropriateMenu() {
  const role = currentUser.role;
  const isAdmin = ['admin', 'super_admin'].includes(role);
  document.getElementById('menu-dashboard').style.display = isAdmin ? 'flex' : 'none';
  document.getElementById('menu-paper').style.display = 'flex';
  document.getElementById('menu-reports').style.display = 'flex';
  document.getElementById('menu-review').style.display = (['reviewer', 'admin', 'super_admin'].includes(role)) ? 'flex' : 'none';
  document.getElementById('menu-words').style.display = isAdmin ? 'flex' : 'none';
  document.getElementById('menu-sources').style.display = isAdmin ? 'flex' : 'none';
  document.getElementById('menu-users').style.display = role === 'super_admin' ? 'flex' : 'none';
  document.getElementById('menu-profile').style.display = 'flex';
}

// ====== 页面导航 ======
function navigateTo(page) {
  if (page === 'dashboard' && currentUser && !['admin', 'super_admin'].includes(currentUser.role)) {
    page = currentUser.role === 'reviewer' ? 'review' : 'paper';
  }
  currentPage = page;
  document.querySelectorAll('.page').forEach(p => p.style.display = 'none');
  document.querySelectorAll('.menu-item').forEach(m => m.classList.remove('active'));
  
  const target = document.getElementById('page-' + page);
  const menuItem = document.getElementById('menu-' + page);
  if (target) target.style.display = 'block';
  if (menuItem) menuItem.classList.add('active');
  
  // 加载页面数据
  loadPageData(page);
}

function loadPageData(page) {
  switch(page) {
    case 'dashboard': loadDashboard(); break;
    case 'review': loadReviews(); loadReviewHistory(); break;
    case 'words': loadSensitiveWords(); break;
    case 'sources': loadNewsSources(); break;
    case 'users': loadUsers(); break;
    case 'reports': loadReportDates(); break;
    case 'paper': loadPaperTasks(); break;
  }
}

// ====== 工具函数 ======
function formatDate(d) {
  if (!d) return '';
  const date = new Date(d);
  return date.toLocaleString('zh-CN', { year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' });
}
function showToast(msg, type = 'info') {
  const toast = document.getElementById('toast');
  toast.textContent = msg;
  toast.className = 'toast show ' + type;
  setTimeout(() => toast.className = 'toast', 3000);
}
function escapeHtml(text) {
  const div = document.createElement('div');
  div.textContent = text;
  return div.innerHTML;
}

// ====== 看板 ======
async function loadDashboard() {
  try {
    const stats = await api('/dashboard/stats');
    const reviewStats = await api('/reviews/stats');
    document.getElementById('stat-total-news').textContent = stats.total_news || 0;
    document.getElementById('stat-today-news').textContent = stats.today_news || 0;
    document.getElementById('stat-pending').textContent = reviewStats.pending || 0;
    document.getElementById('stat-users').textContent = stats.total_users || 0;
    document.getElementById('stat-sources').textContent = stats.total_sources || 0;

    // 管理员操作区显示（admin / super_admin 才显示）
    const role = currentUser && currentUser.role;
    const adminBox = document.getElementById('admin-actions');
    if (adminBox && (role === 'admin' || role === 'super_admin')) {
      adminBox.style.display = 'block';
      loadTaskRuns();
      loadSourceCollectionStats();
    }
  } catch (e) {
    showToast('加载统计失败: ' + e.message, 'error');
  }
}

// ====== 执行记录（管理员） ======
async function loadTaskRuns() {
  const box = document.getElementById('task-runs');
  if (!box) return;
  try {
    const data = await api('/admin/task-runs?limit=15');
    const rate = data.today_success_rate === null ? '-' : Math.round(data.today_success_rate * 100) + '%';
    const items = data.items || [];
    const statusMap = { running: '⏳ 运行中', success: '✅ 成功', partial: '⚠️ 部分成功', failed: '❌ 失败' };
    box.innerHTML = `
      <div class="upload-hint" style="margin-bottom:8px">今日执行 ${data.today_total} 次，成功率 ${rate}</div>
      ${items.length === 0 ? '<div class="empty-state"><p>暂无执行记录</p></div>' : items.map(r => `
        <div class="review-header" style="padding:6px 0;border-bottom:1px solid rgba(255,255,255,0.06)">
          <span class="source-tag">${escapeHtml(r.task_type)}</span>
          <span>${statusMap[r.status] || escapeHtml(r.status)}</span>
          <span class="time">采集${r.items_collected}条 → 入选${r.items_filtered}条</span>
          <span class="time">${formatDate(r.started_at)}</span>
          ${r.error_msg ? `<span class="time" style="color:#f87171">${escapeHtml(r.error_msg.slice(0, 40))}</span>` : ''}
        </div>`).join('')}
    `;
    return items;
  } catch (e) {
    box.innerHTML = `<p style="color:#f87171">${escapeHtml(e.message)}</p>`;
    return [];
  }
}

function stopDashboardAutoRefresh() {
  if (dashboardRefreshTimer) clearInterval(dashboardRefreshTimer);
  dashboardRefreshTimer = null;
  dashboardRefreshBusy = false;
}

function startDashboardAutoRefresh() {
  stopDashboardAutoRefresh();
  const startedAt = Date.now();
  const refresh = async () => {
    if (dashboardRefreshBusy) return;
    dashboardRefreshBusy = true;
    try {
      const items = await loadTaskRuns();
      await loadSourceCollectionStats();
      const elapsed = Date.now() - startedAt;
      const recentItems = (items || []).filter(item => {
        const time = new Date(item.started_at).getTime();
        return Number.isFinite(time) && time >= startedAt - 5000;
      });
      if ((elapsed > 10000 && recentItems.length && !recentItems.some(item => item.status === 'running')) || elapsed > 300000) {
        stopDashboardAutoRefresh();
      }
    } finally { dashboardRefreshBusy = false; }
  };
  refresh();
  dashboardRefreshTimer = setInterval(refresh, 2500);
}

// ====== 管理员手动触发 ======
function _setTriggerStatus(text, isError) {
  const el = document.getElementById('trigger-status');
  if (!el) return;
  el.textContent = text;
  el.style.color = isError ? '#f87171' : 'var(--text-muted)';
}

async function triggerDailyNews() {
  const btn = document.getElementById('btn-trigger-daily');
  if (!confirm('确认立即触发一次早报推送？\n\n会执行：采集→去重→筛选→翻译→审核→生成 PDF→推送企业微信')) return;
  const originalContent = btn.innerHTML;
  btn.disabled = true;
  btn.querySelector('.action-copy strong').textContent = '正在提交早报任务…';
  btn.querySelector('.action-copy small').textContent = '任务将在后台继续执行';
  _setTriggerStatus('已加入后台队列，请稍后到「历史早报」查看结果（约 1-3 分钟）', false);
  try {
    const r = await api('/admin/trigger/daily-news', { method: 'POST' });
    showToast(r.message || '已触发', 'success');
    startDashboardAutoRefresh();
  } catch (e) {
    _setTriggerStatus('触发失败: ' + e.message, true);
    showToast(e.message, 'error');
  } finally {
    btn.disabled = false;
    btn.innerHTML = originalContent;
  }
}

async function loadSourceCollectionStats() {
  const box = document.getElementById('source-collection-stats');
  if (!box) return;
  try {
    const data = await api('/dashboard/source-collections?limit=200');
    const items = data.items || [];
    box.innerHTML = items.length ? items.map(s => `
      <div class="review-header" style="padding:8px 0;border-bottom:1px solid rgba(255,255,255,.06)">
        <strong style="min-width:150px">${escapeHtml(s.source_name)}</strong>
        <span class="source-tag">本次 ${Number(s.item_count || 0)} 条</span>
        <span class="time">窗口累计 ${Number(s.total_count || 0)} 条 / ${Number(s.run_count || 0)} 次</span>
        <span class="time" style="color:${s.status === 'success' ? '#4ade80' : '#f87171'}">${s.status === 'success' ? '成功' : '失败'}</span>
        ${s.failure_reason ? `<span class="time" style="color:#f87171">${escapeHtml(s.failure_reason)}</span>` : ''}
        <span class="time">${formatDate(s.started_at)}</span>
      </div>`).join('') : '<div class="empty-state"><p>尚无来源采集记录，执行一次采集后显示</p></div>';
  } catch (e) { box.innerHTML = `<p style="color:#f87171">${escapeHtml(e.message)}</p>`; }
}

async function triggerIncrementalCollect() {
  const btn = document.getElementById('btn-trigger-incremental');
  const originalContent = btn.innerHTML;
  btn.disabled = true;
  btn.querySelector('.action-copy strong').textContent = '正在提交采集任务…';
  btn.querySelector('.action-copy small').textContent = '完成后会自动更新执行记录';
  _setTriggerStatus('已加入后台队列，增量采集完成后会自动推送到审核群', false);
  try {
    const r = await api('/admin/trigger/incremental-collect', { method: 'POST' });
    showToast(r.message || '已触发', 'success');
    startDashboardAutoRefresh();
  } catch (e) {
    _setTriggerStatus('触发失败: ' + e.message, true);
    showToast(e.message, 'error');
  } finally {
    btn.disabled = false;
    btn.innerHTML = originalContent;
  }
}

// ====== 审核 ======
function auditEvidenceHtml(item) {
  const level = item.audit_level || '存疑';
  const levelColor = level === '有害' ? '#f87171' : '#fbbf24';
  const words = Array.isArray(item.matched_words) ? item.matched_words : [];
  const matches = Array.isArray(item.matches) ? item.matches : [];
  const positions = matches.map(m =>
    `${escapeHtml(m.word || '')}[${Number(m.start)}:${Number(m.end)}] · ${escapeHtml(m.category || 'general')}`
  ).join('；');
  const rawReason = String(item.audit_summary || item.audit_reason || '内容需要人工核实').trim();
  const reasonMatch = rawReason.match(/^.*?[。！？!?](?:\s|$)/);
  const shortReason = (reasonMatch ? reasonMatch[0] : rawReason).slice(0, 100);
  const analysisParts = [item.summary, item.audit_analysis]
    .map(value => String(value || '').trim())
    .filter((value, index, values) =>
      value && value !== shortReason && value !== rawReason && values.indexOf(value) === index
    );
  const factReason = String(item.fact_reason || '').trim();
  const showFactReason = factReason && factReason !== shortReason && factReason !== rawReason
    && !analysisParts.includes(factReason);
  const hasDetails = analysisParts.length || showFactReason || words.length || positions;
  return `
    <div style="margin:10px 0 0;padding:10px 12px;border-left:3px solid ${levelColor};background:rgba(251,191,36,.08)">
      <div><strong style="color:${levelColor}">${escapeHtml(level)}</strong><span style="margin-left:8px;color:${levelColor}">${escapeHtml(shortReason)}</span></div>
    </div>
    ${hasDetails ? `
      <div style="padding:10px 12px 4px;font-size:12px;line-height:1.75;color:var(--text-muted)">
        ${analysisParts.length ? `<div><strong style="color:var(--text-secondary)">详细分析</strong></div>${analysisParts.map(value => `<div style="margin-top:4px">${escapeHtml(value)}</div>`).join('')}` : ''}
        ${showFactReason ? `<div style="margin-top:7px"><strong style="color:var(--text-secondary)">核查建议</strong></div><div style="margin-top:4px">${escapeHtml(factReason)}</div>` : ''}
        ${words.length ? `<div style="margin-top:7px"><strong style="color:var(--text-secondary)">规则依据</strong>：命中词 ${words.map(escapeHtml).join('、')}</div>` : ''}
        ${positions ? `<div style="margin-top:3px">命中位置：${positions}</div>` : ''}
      </div>` : ''}`;
}

async function loadReviews() {
  const container = document.getElementById('review-list');
  container.innerHTML = '<div class="loading"><div class="spinner"></div>加载中...</div>';
  try {
    const data = await api('/reviews');
    const items = data.items || [];
    if (items.length === 0) {
      container.innerHTML = '<div class="empty-state"><div class="icon">✅</div><p>暂无待审核内容</p></div>';
      return;
    }
    container.innerHTML = items.map(item => `
      <div class="review-card" data-id="${item.id}">
        <div class="review-header">
          <span class="source-tag">${escapeHtml(item.source || '未知来源')}</span>
          <span class="time">${formatDate(item.created_at)}</span>
        </div>
        <h4>${escapeHtml(item.translated_title || item.title)}</h4>
        ${auditEvidenceHtml(item)}
        <div class="review-actions">
          <button class="btn-approve" onclick="handleReview(${item.id}, 'approve')">✅ 通过</button>
          <button class="btn-reject" onclick="handleReview(${item.id}, 'reject')">❌ 拒绝</button>
          <a href="${escapeHtml(item.url)}" target="_blank" class="btn-view">查看原文</a>
        </div>
        <div class="review-comment">
          <input type="text" id="comment-${item.id}" placeholder="审核备注（可选）" />
        </div>
      </div>
    `).join('');
  } catch (e) {
    container.innerHTML = `<div class="empty-state"><p style="color:#f87171">加载失败: ${escapeHtml(e.message)}</p></div>`;
  }
}

async function handleReview(id, action) {
  const comment = document.getElementById('comment-' + id)?.value || '';
  if (action === 'reject' && comment.trim().length < 10) {
    showToast('驳回时必须填写原因（不少于10个字）', 'error');
    document.getElementById('comment-' + id)?.focus();
    return;
  }
  try {
    await api(`/reviews/${id}/action`, { method: 'POST', body: { action, comment } });
    showToast(action === 'approve' ? '已通过' : '已拒绝', 'success');
    const refreshes = [loadReviews(), loadReviewHistory()];
    if (currentUser && ['admin', 'super_admin'].includes(currentUser.role)) {
      refreshes.push(loadDashboard());
    }
    await Promise.all(refreshes);
  } catch (e) {
    showToast('操作失败: ' + e.message, 'error');
  }
}

// ====== 审核历史 ======
async function loadReviewHistory() {
  const container = document.getElementById('review-history-list');
  if (!container) return;
  const status = document.getElementById('history-status')?.value || '';
  const kw = document.getElementById('history-keyword')?.value || '';
  container.innerHTML = '<div class="loading"><div class="spinner"></div>加载中...</div>';
  try {
    const params = new URLSearchParams();
    if (status) params.set('status', status);
    if (kw) params.set('keyword', kw);
    const data = await api('/reviews/history?' + params.toString());
    const items = data.items || [];
    if (items.length === 0) {
      container.innerHTML = '<div class="empty-state"><p>暂无审核记录</p></div>';
      return;
    }
    container.innerHTML = items.map(item => `
      <div class="review-card">
        <div class="review-header">
          <span class="source-tag">${item.status === 'approved' ? '✅ 已通过' : '❌ 已驳回'}</span>
          <span class="source-tag">${escapeHtml(item.source || '未知来源')}</span>
          <span class="time">审核人: ${escapeHtml(item.reviewer || '-')} · ${formatDate(item.reviewed_at)}</span>
        </div>
        <h4>${escapeHtml(item.title)}</h4>
        ${auditEvidenceHtml(item)}
        ${item.review_comment ? `<p class="summary">备注: ${escapeHtml(item.review_comment)}</p>` : ''}
        <a href="${escapeHtml(item.url)}" target="_blank" class="btn-view">查看原文</a>
      </div>
    `).join('');
  } catch (e) {
    container.innerHTML = `<div class="empty-state"><p style="color:#f87171">加载失败: ${escapeHtml(e.message)}</p></div>`;
  }
}

// ====== 敏感词 ======
async function loadSensitiveWords() {
  const container = document.getElementById('words-list');
  container.innerHTML = '<div class="loading"><div class="spinner"></div>加载中...</div>';
  try {
    const data = await api('/sensitive-words');
    const items = data.items || [];
    if (items.length === 0) {
      container.innerHTML = '<div class="empty-state"><p>暂无敏感词</p></div>';
      return;
    }
    container.innerHTML = items.map(w => `
      <div class="word-item">
        <span class="word-text">${escapeHtml(w.word)}</span>
        <span class="word-cat">${escapeHtml(w.category)}</span>
        <button class="btn-view" onclick="editWord(${w.id}, this)">编辑</button>
        <button class="btn-del" onclick="deleteWord(${w.id})">删除</button>
      </div>
    `).join('');
  } catch (e) {
    container.innerHTML = `<p style="color:#f87171">${escapeHtml(e.message)}</p>`;
  }
}

async function editWord(id, btn) {
  const item = btn.closest('.word-item');
  const oldWord = item.querySelector('.word-text').textContent;
  const oldCat = item.querySelector('.word-cat').textContent;
  const word = prompt('修改敏感词：', oldWord);
  if (word === null) return;
  if (!word.trim()) return showToast('敏感词不能为空', 'error');
  const category = prompt('修改分类（general/political/violence/porn/ad等）：', oldCat) || oldCat;
  try {
    await api(`/sensitive-words/${id}`, { method: 'PUT', body: { word: word.trim(), category } });
    showToast('修改成功', 'success');
    loadSensitiveWords();
  } catch (e) { showToast(e.message, 'error'); }
}

async function importWords() {
  const input = document.getElementById('words-import-file');
  const file = input?.files[0];
  if (!file) return showToast('请先选择 TXT/CSV 文件', 'error');
  const fd = new FormData();
  fd.append('file', file);
  try {
    const r = await api('/sensitive-words/import', { method: 'POST', body: fd });
    let msg = `导入完成：新增 ${r.added} 个，跳过重复 ${r.skipped_duplicates} 个`;
    if (r.errors && r.errors.length) msg += `，错误 ${r.errors.length} 行：` + r.errors.slice(0, 3).join('；');
    showToast(msg, r.errors && r.errors.length ? 'error' : 'success');
    input.value = '';
    loadSensitiveWords();
  } catch (e) { showToast('导入失败: ' + e.message, 'error'); }
}

async function addWord() {
  const word = document.getElementById('new-word').value.trim();
  const cat = document.getElementById('new-word-cat').value;
  if (!word) return showToast('请输入敏感词', 'error');
  try {
    await api('/sensitive-words', { method: 'POST', body: { word, category: cat } });
    document.getElementById('new-word').value = '';
    showToast('添加成功', 'success');
    loadSensitiveWords();
  } catch (e) { showToast(e.message, 'error'); }
}

async function deleteWord(id) {
  if (!confirm('确定删除？')) return;
  try { await api(`/sensitive-words/${id}`, { method: 'DELETE' }); loadSensitiveWords(); } 
  catch (e) { showToast(e.message, 'error'); }
}

// ====== 资讯源 ======
let newsSourcesCache = [];

async function loadNewsSources() {
  const container = document.getElementById('sources-list');
  container.innerHTML = '<div class="loading"><div class="spinner"></div>加载中...</div>';
  try {
    const data = await api('/news-sources');
    loadContentTags();
    loadReportSchedule();
    loadCollectionSchedule();
    const items = data.items || [];
    newsSourcesCache = items;
    if (items.length === 0) {
      container.innerHTML = '<div class="empty-state"><p>暂无资讯源</p></div>';
      return;
    }
    container.innerHTML = items.map((s, index) => `
      <div class="source-item" data-source-id="${s.id}">
        <div>
          <strong>${index + 1}. ${escapeHtml(s.name)}</strong>
          <span class="source-type">${escapeHtml(s.source_type)}</span>
          <div class="source-url">${escapeHtml(s.url)}</div>
          <div class="source-url">上次成功采集：${s.last_fetched ? formatDate(s.last_fetched) : '尚未成功采集'}</div>
          <div class="source-test-result" id="source-test-result-${s.id}"></div>
        </div>
        <div class="source-actions">
          <button class="btn-view" onclick="moveSource(${s.id}, -1)" ${index === 0 ? 'disabled' : ''} title="提高优先级">↑</button>
          <button class="btn-view" onclick="moveSource(${s.id}, 1)" ${index === items.length - 1 ? 'disabled' : ''} title="降低优先级">↓</button>
          <button class="btn-view" onclick="testSourceById(${s.id}, this)">测试</button>
          <button class="btn-view" onclick="openSourceEditor(${s.id})">编辑</button>
          <button class="${s.is_active ? 'btn-reject' : 'btn-approve'}" onclick="toggleSource(${s.id})">${s.is_active ? '禁用' : '启用'}</button>
          <button class="btn-del" onclick="deleteSource(${s.id})">删除</button>
        </div>
      </div>
    `).join('');
  } catch (e) { container.innerHTML = `<p style="color:#f87171">${escapeHtml(e.message)}</p>`; }
}

async function testSource(url, sourceType) {
  return api('/news-sources/test', { method: 'POST', body: { name: 'test', url, source_type: sourceType || 'rss' } });
}

function setSourceTestResult(element, result, isSuccess) {
  if (!element) return;
  element.textContent = result;
  element.className = 'source-test-result ' + (isSuccess ? 'success' : 'error');
}

async function moveSource(sourceId, direction) {
  const index = newsSourcesCache.findIndex(item => Number(item.id) === Number(sourceId));
  const target = index + Number(direction);
  if (index < 0 || target < 0 || target >= newsSourcesCache.length) return;
  const reordered = newsSourcesCache.slice();
  [reordered[index], reordered[target]] = [reordered[target], reordered[index]];
  try {
    await api('/news-sources/reorder', {
      method: 'POST', body: { source_ids: reordered.map(item => Number(item.id)) }
    });
    newsSourcesCache = reordered;
    loadNewsSources();
    showToast('采集优先级已更新', 'success');
  } catch (e) { showToast(e.message, 'error'); }
}

function updateCollectionScheduleFields() {
  const mode = document.getElementById('collect-schedule-mode').value;
  document.getElementById('schedule-field-interval').style.display = mode === 'interval' ? '' : 'none';
  document.getElementById('schedule-field-time').style.display = ['daily', 'weekly'].includes(mode) ? '' : 'none';
  document.getElementById('schedule-field-weekday').style.display = mode === 'weekly' ? '' : 'none';
  document.getElementById('schedule-field-once').style.display = mode === 'once' ? '' : 'none';
}

function updateReportScheduleFields() {
  const mode = document.getElementById('report-schedule-mode').value;
  document.getElementById('report-schedule-field-time').style.display = ['daily', 'weekdays', 'weekly'].includes(mode) ? '' : 'none';
  document.getElementById('report-schedule-field-weekday').style.display = mode === 'weekly' ? '' : 'none';
  document.getElementById('report-schedule-field-once').style.display = mode === 'once' ? '' : 'none';
}

function reportScheduleDescription(schedule) {
  if (!schedule.enabled) return '自动早报已停用';
  const weekdayNames = ['星期一','星期二','星期三','星期四','星期五','星期六','星期日'];
  const modeText = schedule.mode === 'daily' ? `每日 ${schedule.time}` :
    schedule.mode === 'weekdays' ? `工作日 ${schedule.time}` :
    schedule.mode === 'weekly' ? `每周${weekdayNames[Number(schedule.weekday)]} ${schedule.time}` :
    `指定时间 ${formatDate(schedule.run_at)}`;
  return `${modeText}自动生成并推送；下次运行：${schedule.next_run_time ? formatDate(schedule.next_run_time) : '暂无'}`;
}

async function loadReportSchedule() {
  const status = document.getElementById('report-schedule-status');
  if (!status) return;
  try {
    const data = await api('/admin/report-schedule');
    const schedule = data.schedule || {};
    document.getElementById('report-schedule-enabled').checked = Boolean(schedule.enabled);
    document.getElementById('report-schedule-mode').value = schedule.mode || 'weekdays';
    document.getElementById('report-time').value = schedule.time || '09:00';
    document.getElementById('report-weekday').value = Number(schedule.weekday || 0);
    document.getElementById('report-run-at').value = (schedule.run_at || '').slice(0, 16);
    updateReportScheduleFields();
    status.textContent = reportScheduleDescription(schedule);
  } catch (e) { status.textContent = '早报计划加载失败：' + e.message; }
}

async function saveReportSchedule() {
  const payload = {
    enabled: document.getElementById('report-schedule-enabled').checked,
    mode: document.getElementById('report-schedule-mode').value,
    time: document.getElementById('report-time').value || '09:00',
    weekday: Number(document.getElementById('report-weekday').value || 0),
    run_at: document.getElementById('report-run-at').value || ''
  };
  try {
    const data = await api('/admin/report-schedule', {method:'PUT', body:payload});
    document.getElementById('report-schedule-status').textContent = reportScheduleDescription(data.schedule || payload);
    showToast('自动早报计划已立即生效', 'success');
  } catch (e) { showToast(e.message, 'error'); }
}

function collectionScheduleDescription(schedule) {
  if (!schedule.enabled) return '自动采集已停用';
  const weekdayNames = ['星期一','星期二','星期三','星期四','星期五','星期六','星期日'];
  const modeText = schedule.mode === 'interval' ? `每 ${schedule.interval_minutes} 分钟` :
    schedule.mode === 'daily' ? `每日 ${schedule.time}` :
    schedule.mode === 'weekly' ? `每周${weekdayNames[Number(schedule.weekday)]} ${schedule.time}` :
    `指定时间 ${formatDate(schedule.run_at)}`;
  return `${modeText}执行；下次运行：${schedule.next_run_time ? formatDate(schedule.next_run_time) : '暂无'}`;
}

async function loadCollectionSchedule() {
  const status = document.getElementById('collection-schedule-status');
  if (!status) return;
  try {
    const data = await api('/admin/collection-schedule');
    const schedule = data.schedule || {};
    document.getElementById('collect-schedule-enabled').checked = Boolean(schedule.enabled);
    document.getElementById('collect-schedule-mode').value = schedule.mode || 'interval';
    document.getElementById('collect-interval').value = schedule.interval_minutes || 60;
    document.getElementById('collect-time').value = schedule.time || '09:00';
    document.getElementById('collect-weekday').value = Number(schedule.weekday || 0);
    document.getElementById('collect-run-at').value = (schedule.run_at || '').slice(0, 16);
    updateCollectionScheduleFields();
    status.textContent = collectionScheduleDescription(schedule);
  } catch (e) { status.textContent = '采集计划加载失败：' + e.message; }
}

async function saveCollectionSchedule() {
  const payload = {
    enabled: document.getElementById('collect-schedule-enabled').checked,
    mode: document.getElementById('collect-schedule-mode').value,
    interval_minutes: Number(document.getElementById('collect-interval').value || 60),
    time: document.getElementById('collect-time').value || '09:00',
    weekday: Number(document.getElementById('collect-weekday').value || 0),
    run_at: document.getElementById('collect-run-at').value || ''
  };
  try {
    const data = await api('/admin/collection-schedule', {method:'PUT', body:payload});
    document.getElementById('collection-schedule-status').textContent = collectionScheduleDescription(data.schedule || payload);
    showToast('自动采集计划已立即生效', 'success');
  } catch (e) { showToast(e.message, 'error'); }
}

async function testSourceById(sourceId, btn) {
  const source = newsSourcesCache.find(item => Number(item.id) === Number(sourceId));
  if (!source) return showToast('资讯源数据已刷新，请重试', 'error');
  const resultBox = document.getElementById(`source-test-result-${sourceId}`);
  const orig = btn.textContent;
  btn.disabled = true; btn.textContent = '测试中...';
  setSourceTestResult(resultBox, '正在连接并校验返回格式…', true);
  try {
    const r = await testSource(source.url, source.source_type);
    setSourceTestResult(resultBox, r.message, r.success);
  } catch (e) {
    setSourceTestResult(resultBox, '测试失败：' + e.message, false);
  }
  finally { btn.disabled = false; btn.textContent = orig; }
}

function openSourceEditor(id) {
  const source = newsSourcesCache.find(item => Number(item.id) === Number(id));
  if (!source) return showToast('资讯源数据已刷新，请重试', 'error');
  document.getElementById('edit-source-id').value = source.id;
  document.getElementById('edit-source-name').value = source.name || '';
  document.getElementById('edit-source-url').value = source.url || '';
  document.getElementById('edit-source-type').value = source.source_type || 'rss';
  const resultBox = document.getElementById('edit-source-test-result');
  resultBox.textContent = '修改后可先测试连通性，再保存。';
  resultBox.className = 'source-test-result';
  const editor = document.getElementById('source-editor');
  editor.classList.remove('hidden');
  editor.scrollIntoView({ behavior: 'smooth', block: 'center' });
}

function cancelSourceEdit() {
  document.getElementById('source-editor').classList.add('hidden');
}

function getSourceEditorValue() {
  return {
    id: Number(document.getElementById('edit-source-id').value),
    name: document.getElementById('edit-source-name').value.trim(),
    url: document.getElementById('edit-source-url').value.trim(),
    source_type: document.getElementById('edit-source-type').value,
    category: 'general'
  };
}

function splitTagKeywords(value) {
  return value.split(/[,，]/).map(v => v.trim()).filter(Boolean);
}

let contentTagsCache = [];

async function loadContentTags() {
  const box = document.getElementById('content-tags-list');
  if (!box) return;
  try {
    const data = await api('/content-tags');
    const items = data.items || [];
    contentTagsCache = items;
    box.innerHTML = items.map(t => `
      <div class="source-item">
        <div><strong>${escapeHtml(t.name)}</strong><span class="source-type">${escapeHtml(t.dimension)}</span>
          <div class="source-url">匹配词：${escapeHtml((t.keywords || []).join('、') || '未配置')}</div></div>
        <div class="source-actions">
          <button class="btn-view" onclick="editContentTag(${Number(t.id)})">编辑</button>
          <button class="${t.is_active ? 'btn-reject' : 'btn-approve'}" onclick="toggleContentTag(${t.id})">${t.is_active ? '禁用' : '启用'}</button>
          <button class="btn-del" onclick="deleteContentTag(${t.id})">删除</button>
        </div>
      </div>`).join('');
  } catch (e) { box.innerHTML = `<p style="color:#f87171">${escapeHtml(e.message)}</p>`; }
}

async function addContentTag() {
  const name = document.getElementById('new-tag-name').value.trim();
  const dimension = document.getElementById('new-tag-dimension').value.trim();
  const keywords = splitTagKeywords(document.getElementById('new-tag-keywords').value);
  if (!name || !dimension) return showToast('标签名称和维度不能为空', 'error');
  try {
    await api('/content-tags', { method:'POST', body:{ name, dimension, keywords } });
    ['new-tag-name','new-tag-dimension','new-tag-keywords'].forEach(id => document.getElementById(id).value = '');
    loadContentTags(); showToast('标签已添加', 'success');
  } catch (e) { showToast(e.message, 'error'); }
}

async function editContentTag(id) {
  const tag = contentTagsCache.find(item => Number(item.id) === Number(id));
  if (!tag) return showToast('标签数据已刷新，请重试', 'error');
  const name = prompt('标签名称', tag.name); if (name === null) return;
  const dimension = prompt('标签维度', tag.dimension); if (dimension === null) return;
  const keywordText = prompt('匹配关键词（逗号分隔）', (tag.keywords || []).join(',')); if (keywordText === null) return;
  try {
    await api(`/content-tags/${tag.id}`, { method:'PUT', body:{ name:name.trim(), dimension:dimension.trim(), keywords:splitTagKeywords(keywordText) } });
    loadContentTags(); showToast('标签已更新', 'success');
  } catch (e) { showToast(e.message, 'error'); }
}

async function toggleContentTag(id) {
  try { await api(`/content-tags/${id}/toggle`, {method:'POST'}); loadContentTags(); }
  catch (e) { showToast(e.message, 'error'); }
}

async function deleteContentTag(id) {
  if (!confirm('确定删除这个标签？已入库资讯中的历史标签会保留。')) return;
  try { await api(`/content-tags/${id}`, {method:'DELETE'}); loadContentTags(); }
  catch (e) { showToast(e.message, 'error'); }
}

async function testEditingSource(btn) {
  const source = getSourceEditorValue();
  if (!source.url) return showToast('请填写URL', 'error');
  const resultBox = document.getElementById('edit-source-test-result');
  const original = btn.textContent;
  btn.disabled = true;
  btn.textContent = '测试中...';
  setSourceTestResult(resultBox, '正在连接并校验返回格式…', true);
  try {
    const result = await testSource(source.url, source.source_type);
    setSourceTestResult(resultBox, result.message, result.success);
  } catch (e) {
    setSourceTestResult(resultBox, '测试失败：' + e.message, false);
  } finally {
    btn.disabled = false;
    btn.textContent = original;
  }
}

async function saveSourceEdit() {
  const source = getSourceEditorValue();
  const { id, name, url, source_type, category } = source;
  if (!name.trim() || !url.trim()) return showToast('名称和URL不能为空', 'error');
  const resultBox = document.getElementById('edit-source-test-result');
  setSourceTestResult(resultBox, '保存前正在自动测试连通性…', true);
  try {
    await api(`/news-sources/${id}`, { method: 'PUT', body: { name, url, source_type, category } });
    setSourceTestResult(resultBox, '连通性测试通过，修改已保存', true);
    showToast('修改成功', 'success');
    cancelSourceEdit();
    loadNewsSources();
  } catch (e) {
    setSourceTestResult(resultBox, e.message, false);
    showToast(e.message, 'error');
  }
}

async function addSource() {
  const name = document.getElementById('new-source-name').value.trim();
  const url = document.getElementById('new-source-url').value.trim();
  const sourceType = document.getElementById('new-source-type').value;
  if (!name || !url) return showToast('请填写名称和URL', 'error');
  try {
    showToast('正在测试连通性，通过后自动保存…', 'success');
    await api('/news-sources', { method: 'POST', body: { name, url, source_type: sourceType } });
    document.getElementById('new-source-name').value = '';
    document.getElementById('new-source-url').value = '';
    showToast('添加成功', 'success');
    loadNewsSources();
  } catch (e) { showToast(e.message, 'error'); }
}

async function toggleSource(id) {
  try { await api(`/news-sources/${id}/toggle`, { method: 'POST' }); loadNewsSources(); } 
  catch (e) { showToast(e.message, 'error'); }
}

async function deleteSource(id) {
  if (!confirm('确定删除？')) return;
  try { await api(`/news-sources/${id}`, { method: 'DELETE' }); loadNewsSources(); } 
  catch (e) { showToast(e.message, 'error'); }
}

// ====== 用户管理（超管） ======
async function loadUsers() {
  const container = document.getElementById('users-list');
  container.innerHTML = '<div class="loading"><div class="spinner"></div>加载中...</div>';
  try {
    const data = await api('/users');
    const items = data.items || [];
    container.innerHTML = items.map(u => `
      <div class="user-item">
        <div>
          <strong>${escapeHtml(u.username)}</strong>
          <span class="role-badge role-${u.role}">${getRoleName(u.role)}</span>
          ${!u.is_active ? '<span class="disabled">已禁用</span>' : ''}
          <div class="user-time">注册: ${formatDate(u.created_at)}</div>
        </div>
        ${u.role === 'super_admin' ? `
          <span class="role-locked" title="超级管理员是系统唯一角色，不可修改">
            <svg><use href="#i-lock"/></svg><span>角色已锁定</span>
          </span>
        ` : `
          <select onchange="changeUserRole(${u.id}, this)" class="role-select" data-current-role="${u.role}">
            <option value="individual" ${u.role==='individual'?'selected':''}>普通用户</option>
            <option value="reviewer" ${u.role==='reviewer'?'selected':''}>审核员</option>
            <option value="admin" ${u.role==='admin'?'selected':''}>管理员</option>
          </select>
        `}
      </div>
    `).join('');
  } catch (e) { container.innerHTML = `<p style="color:#f87171">${escapeHtml(e.message)}</p>`; }
}

async function changeUserRole(userId, select) {
  const newRole = select.value;
  const previousRole = select.dataset.currentRole;
  select.disabled = true;
  try {
    await api('/users/role', { method: 'POST', body: { user_id: userId, role: newRole } });
    const badge = select.closest('.user-item')?.querySelector('.role-badge');
    if (badge) {
      badge.textContent = getRoleName(newRole);
      badge.className = `role-badge role-${newRole}`;
    }
    select.dataset.currentRole = newRole;
    showToast('角色已更新', 'success');
  } catch (e) {
    select.value = previousRole;
    showToast(e.message, 'error');
  } finally {
    select.disabled = false;
  }
}

// ====== 个人安全设置 ======
function togglePasswordVisibility(inputId, button) {
  const input = document.getElementById(inputId);
  if (!input) return;
  const showing = input.type === 'text';
  input.type = showing ? 'password' : 'text';
  button.setAttribute('aria-label', showing ? '显示密码' : '隐藏密码');
  button.style.color = showing ? '' : 'var(--accent)';
}

function setCurrentPasswordFeedback(message) {
  const input = document.getElementById('current-password');
  const feedback = document.getElementById('current-password-feedback');
  if (!input || !feedback) return;
  input.classList.toggle('input-error', Boolean(message));
  input.setAttribute('aria-invalid', message ? 'true' : 'false');
  feedback.className = 'password-feedback' + (message ? ' invalid' : '');
  feedback.textContent = message || '';
}

function clearCurrentPasswordFeedback() {
  setCurrentPasswordFeedback('');
}

function updatePasswordFeedback() {
  const newPassword = document.getElementById('new-password').value;
  const confirmPassword = document.getElementById('confirm-password').value;
  const lengthFeedback = document.getElementById('password-length-feedback');
  const matchFeedback = document.getElementById('password-match-feedback');

  lengthFeedback.className = 'password-feedback' + (newPassword.length >= 8 ? ' valid' : (newPassword ? ' invalid' : ''));
  lengthFeedback.textContent = newPassword.length >= 8 ? '✓ 密码长度符合要求' : '请使用至少 8 位字符';

  if (!confirmPassword) {
    matchFeedback.className = 'password-feedback';
    matchFeedback.textContent = '';
  } else if (newPassword === confirmPassword) {
    matchFeedback.className = 'password-feedback valid';
    matchFeedback.textContent = '✓ 两次输入一致';
  } else {
    matchFeedback.className = 'password-feedback invalid';
    matchFeedback.textContent = '两次输入的新密码不一致';
  }
}

async function changePassword() {
  const currentPassword = document.getElementById('current-password').value;
  const newPassword = document.getElementById('new-password').value;
  const confirmPassword = document.getElementById('confirm-password').value;
  const btn = document.getElementById('btn-change-password');
  clearCurrentPasswordFeedback();
  if (!currentPassword) {
    setCurrentPasswordFeedback('请输入当前密码');
    document.getElementById('current-password').focus();
    return showToast('请输入当前密码', 'error');
  }
  if (newPassword.length < 8) return showToast('新密码至少8位', 'error');
  if (newPassword !== confirmPassword) return showToast('两次输入的新密码不一致', 'error');
  const originalContent = btn.innerHTML;
  btn.disabled = true;
  btn.innerHTML = '<span class="spinner" style="width:16px;height:16px;margin-right:0"></span><span>正在修改…</span>';
  try {
    await api('/auth/change-password', {
      method: 'POST',
      body: { current_password: currentPassword, new_password: newPassword }
    });
    btn.innerHTML = '<span>修改成功</span>';
    showToast('密码已修改，请重新登录', 'success');
    setTimeout(() => { window.location.href = '/login.html'; }, 800);
  } catch (e) {
    const message = e.message || '密码修改失败，请稍后重试';
    if (message.includes('当前密码') || message.includes('原密码')) {
      const input = document.getElementById('current-password');
      setCurrentPasswordFeedback(message);
      input.focus();
      input.select();
    }
    showToast(message, 'error');
    btn.disabled = false;
    btn.innerHTML = originalContent;
  }
}

// ====== 历史早报 ======
async function loadReportDates() {
  const select = document.getElementById('report-date');
  const container = document.getElementById('report-list');
  select.innerHTML = '<option value="">加载中...</option>';
  container.innerHTML = '<div class="loading"><div class="spinner"></div>加载中...</div>';
  try {
    const data = await api('/reports/dates');
    const dates = data.dates || [];
    if (dates.length === 0) {
      select.innerHTML = '<option value="">暂无历史早报</option>';
      select.disabled = true;
      container.innerHTML = '<div class="empty-state"><div class="icon">📰</div><p>暂无历史早报</p><small>第一份早报成功推送到企业微信后，可在这里下载副本。</small></div>';
      return;
    }
    select.disabled = false;
    select.innerHTML = dates.map(d => `<option value="${d}">${d}</option>`).join('');
    if (dates.length > 0) loadReportsByDate(dates[0]);
  } catch (e) {
    select.innerHTML = '<option value="">加载失败</option>';
    select.disabled = true;
    container.innerHTML = `<div class="empty-state"><p style="color:#f87171">历史早报加载失败：${escapeHtml(e.message)}</p></div>`;
    showToast(e.message, 'error');
  }
}

async function loadReportsByDate(date) {
  if (!date) return;
  const container = document.getElementById('report-list');
  container.innerHTML = '<div class="loading"><div class="spinner"></div>加载中...</div>';
  try {
    const data = await api('/reports?date=' + encodeURIComponent(date));
    const items = data.items || [];
    if (items.length === 0) { container.innerHTML = '<div class="empty-state"><p>该日期没有已推送早报</p></div>'; return; }
    container.innerHTML = items.map(report => `
      <div class="news-item">
        <div class="news-header">
          <span class="source-tag">PDF 早报</span>
          <span class="time">推送时间：${formatDate(report.pushed_at)}</span>
        </div>
        <h4>${escapeHtml(report.title || report.filename)}</h4>
        <p class="news-summary">本期资讯 ${Number(report.news_count || 0)} 条 · 文件大小 ${(Number(report.file_size || 0) / 1024).toFixed(1)} KB</p>
        <a href="${escapeHtml(report.report_path)}" class="btn-download" download="${escapeHtml(report.filename)}">下载 PDF 副本</a>
      </div>
    `).join('');
  } catch (e) { container.innerHTML = `<p style="color:#f87171">${escapeHtml(e.message)}</p>`; }
}

// ====== 论文精析 ======
let paperPollTimer = null;
let paperTaskPage = 1;
const PAPER_TASK_PAGE_SIZE = 10;

async function submitPaper() {
  const fileInput = document.getElementById('paper-file');
  const titleInput = document.getElementById('paper-title');
  const file = fileInput.files[0];
  
  if (!file) return showToast('请选择PDF文件', 'error');
  if (!file.name.toLowerCase().endsWith('.pdf')) return showToast('请上传PDF文件', 'error');
  if (file.size > 50 * 1024 * 1024) return showToast('文件不能超过50MB', 'error');

  const formData = new FormData();
  formData.append('file', file);
  formData.append('title', titleInput.value.trim());

  const btn = document.getElementById('btn-submit-paper');
  btn.disabled = true;
  btn.innerHTML = '<span class="spinner"></span>上传中...';

  try {
    const result = await api('/papers/upload', { method: 'POST', body: formData });
    showToast(
      result.review_required ? result.message : '论文已提交，开始分析！',
      result.review_required ? 'warning' : 'success'
    );
    fileInput.value = '';
    titleInput.value = '';
    const hint = document.getElementById('file-hint');
    if (hint) { hint.textContent = '仅支持 PDF，文件最大 50MB'; hint.style.color = ''; }
    loadPaperTasks(1);
    startPolling();
  } catch (e) {
    showToast('上传失败: ' + e.message, 'error');
  } finally {
    btn.disabled = false;
    btn.textContent = '提交分析';
  }
}

function canViewAllPaperTasks() {
  return !!currentUser && ['admin', 'super_admin'].includes(currentUser.role);
}

function isValidIsoDate(value) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value)) return false;
  const [year, month, day] = value.split('-').map(Number);
  const date = new Date(Date.UTC(year, month - 1, day));
  return date.getUTCFullYear() === year
    && date.getUTCMonth() === month - 1
    && date.getUTCDate() === day;
}

function updatePaperDateDisplay(input, displayId) {
  const display = document.getElementById(displayId);
  if (!display || !input) return;
  display.textContent = input.value || '请选择';
  display.classList.toggle('has-value', Boolean(input.value));
}

function validatePaperDateFilters() {
  const dateFrom = document.getElementById('paper-filter-date-from').value.trim();
  const dateTo = document.getElementById('paper-filter-date-to').value.trim();
  if (dateFrom && !isValidIsoDate(dateFrom)) {
    showToast('开始日期格式应为 YYYY-MM-DD', 'error');
    return false;
  }
  if (dateTo && !isValidIsoDate(dateTo)) {
    showToast('结束日期格式应为 YYYY-MM-DD', 'error');
    return false;
  }
  if (dateFrom && dateTo && dateFrom > dateTo) {
    showToast('开始日期不能晚于结束日期', 'error');
    return false;
  }
  return true;
}

function paperTaskQuery(page) {
  const params = new URLSearchParams({
    page: String(page),
    page_size: String(PAPER_TASK_PAGE_SIZE),
  });
  const filters = {
    username: document.getElementById('paper-filter-username').value.trim(),
    title: document.getElementById('paper-filter-title').value.trim(),
    date_from: document.getElementById('paper-filter-date-from').value.trim(),
    date_to: document.getElementById('paper-filter-date-to').value.trim(),
    status: document.getElementById('paper-filter-status').value,
  };
  if (!canViewAllPaperTasks()) filters.username = '';
  if (filters.date_from && !isValidIsoDate(filters.date_from)) filters.date_from = '';
  if (filters.date_to && !isValidIsoDate(filters.date_to)) filters.date_to = '';
  Object.entries(filters).forEach(([key, value]) => { if (value) params.set(key, value); });
  return params;
}

function configurePaperTaskView() {
  const canViewAll = canViewAllPaperTasks();
  const usernameFilter = document.getElementById('paper-filter-username');
  usernameFilter.style.display = canViewAll ? 'block' : 'none';
  if (!canViewAll) usernameFilter.value = '';
  document.getElementById('paper-list-title').textContent = canViewAll ? '全部分析任务' : '我的分析任务';
  updatePaperDateDisplay(document.getElementById('paper-filter-date-from'), 'paper-date-from-display');
  updatePaperDateDisplay(document.getElementById('paper-filter-date-to'), 'paper-date-to-display');
}

function applyPaperFilters() {
  if (!validatePaperDateFilters()) return;
  loadPaperTasks(1);
}

function resetPaperFilters() {
  ['paper-filter-username', 'paper-filter-title', 'paper-filter-date-from', 'paper-filter-date-to', 'paper-filter-status']
    .forEach(id => { document.getElementById(id).value = ''; });
  updatePaperDateDisplay(document.getElementById('paper-filter-date-from'), 'paper-date-from-display');
  updatePaperDateDisplay(document.getElementById('paper-filter-date-to'), 'paper-date-to-display');
  loadPaperTasks(1);
}

function changePaperTaskPage(page) {
  if (page < 1) return;
  loadPaperTasks(page);
}

function renderPaperPagination(data) {
  const pagination = document.getElementById('paper-pagination');
  const page = Number(data.page || 1);
  const pages = Number(data.pages || 1);
  if (!data.total) {
    pagination.innerHTML = '';
    return;
  }
  pagination.innerHTML = `
    <span class="pagination-copy">第 ${page} / ${pages} 页</span>
    <button class="btn-view" onclick="changePaperTaskPage(${page - 1})" ${page <= 1 ? 'disabled' : ''}>上一页</button>
    <button class="btn-view" onclick="changePaperTaskPage(${page + 1})" ${page >= pages ? 'disabled' : ''}>下一页</button>
  `;
}

async function deletePaperTask(taskId, button) {
  const card = button.closest('.paper-task');
  const title = card?.querySelector('.task-title')?.textContent || '该论文';
  if (!confirm(`确认删除“${title}”？\n\n原始论文、精析报告和任务记录将一并删除，此操作不可恢复。`)) return;
  const original = button.innerHTML;
  button.disabled = true;
  button.textContent = '正在删除…';
  try {
    const result = await api(`/papers/tasks/${taskId}`, { method: 'DELETE' });
    const warning = (result.cleanup_warnings || []).join('；');
    showToast(warning ? `任务已删除，${warning}` : '论文任务及相关文件已删除', warning ? 'error' : 'success');
    loadPaperTasks(paperTaskPage);
  } catch (e) {
    button.disabled = false;
    button.innerHTML = original;
    showToast('删除失败: ' + e.message, 'error');
  }
}

async function loadPaperTasks(page = paperTaskPage) {
  const container = document.getElementById('paper-tasks');
  configurePaperTaskView();
  try {
    const data = await api('/papers/tasks?' + paperTaskQuery(page).toString());
    if (Number(data.page) > Number(data.pages)) {
      return loadPaperTasks(Number(data.pages) || 1);
    }
    paperTaskPage = Number(data.page || 1);
    const tasks = data.items || [];
    document.getElementById('paper-result-count').textContent = `共 ${Number(data.total || 0)} 条`;
    renderPaperPagination(data);
    if (tasks.length === 0) {
      container.innerHTML = '<div class="empty-state"><p>没有符合条件的分析任务</p></div>';
      stopPolling();
      return;
    }
    container.innerHTML = tasks.map(t => {
      const isRunning = ['pending', 'parsing', 'analyzing', 'generating'].includes(t.status);
      const isDone = t.status === 'completed';
      const isFailed = t.status === 'failed';
      const canDelete = isDone || isFailed;
      const reportEndpoint = `/api/papers/tasks/${Number(t.id)}/report`;
      const owner = canViewAllPaperTasks() && t.username
        ? `<span class="task-owner">${escapeHtml(t.username)}</span>` : '';
      const actions = [];
      if (t.report_url) {
        actions.push(`<a href="${reportEndpoint}?disposition=inline" target="_blank" rel="noopener" class="btn-preview"><svg width="16" height="16"><use href="#i-eye"/></svg>在线预览</a>`);
        actions.push(`<a href="${reportEndpoint}?disposition=attachment" class="btn-download"><svg width="16" height="16"><use href="#i-download"/></svg>下载 PDF</a>`);
      }
      if (canDelete) {
        actions.push(`<button class="btn-del" onclick="deletePaperTask(${Number(t.id)}, this)"><svg width="16" height="16"><use href="#i-trash"/></svg>删除</button>`);
      }
      return `
        <div class="paper-task ${isDone ? 'done' : ''} ${isFailed ? 'failed' : ''}">
          <div class="task-header">
            <div><strong class="task-title">${escapeHtml(t.title || '未命名论文')}</strong>${owner}</div>
            <span class="task-status status-${t.status}">${getStatusText(t.status)}</span>
          </div>
          <div class="task-filename">${escapeHtml(t.original_filename || '')}</div>
          <div class="progress-bar"><div class="progress-fill" style="width:${Math.max(0, Math.min(100, Number(t.progress || 0)))}%"></div></div>
          <div class="progress-text">${escapeHtml(t.progress_msg || '')}</div>
          ${t.analysis_result ? `<div class="task-result"><pre>${escapeHtml(t.analysis_result.substring(0, 2000))}</pre></div>` : ''}
          ${actions.length ? `<div class="task-actions">${actions.join('')}</div>` : ''}
          ${t.error_msg ? `<div class="error-msg">错误: ${escapeHtml(t.error_msg)}</div>` : ''}
          <div class="task-time">提交时间: ${formatDate(t.created_at)}</div>
        </div>
      `;
    }).join('');
    
    // 如果有运行中的任务，继续轮询
    const hasRunning = tasks.some(t => ['pending', 'parsing', 'analyzing', 'generating'].includes(t.status));
    if (hasRunning) {
      if (!paperPollTimer) startPolling();
    } else {
      stopPolling();
    }
  } catch (e) {
    container.innerHTML = `<p style="color:#f87171">${escapeHtml(e.message)}</p>`;
  }
}

function getStatusText(status) {
  const map = { pending_review: '待人工审核', pending: '等待中', parsing: '解析中', analyzing: 'AI分析中', generating: '生成报告中', completed: '已完成', failed: '失败' };
  return map[status] || status;
}

function startPolling() {
  stopPolling();
  paperPollTimer = setInterval(loadPaperTasks, 5000);
}

function stopPolling() {
  if (paperPollTimer) { clearInterval(paperPollTimer); paperPollTimer = null; }
}

// ====== 初始化 ======
document.addEventListener('DOMContentLoaded', () => {
  checkAuth();

  // 论文PDF选择反馈：选中后显示文件名和大小，避免"选了没反应"
  const paperFileInput = document.getElementById('paper-file');
  if (paperFileInput) {
    paperFileInput.addEventListener('change', () => {
      const hint = document.getElementById('file-hint');
      const file = paperFileInput.files[0];
      if (!hint) return;
      if (file) {
        const sizeMb = (file.size / 1024 / 1024).toFixed(2);
        hint.textContent = `已选择：${file.name}（${sizeMb} MB），点击"提交分析"开始`;
        hint.style.color = '#4ade80';
      } else {
        hint.textContent = '仅支持 PDF，文件最大 50MB';
        hint.style.color = '';
      }
    });
  }
  document.querySelectorAll('.paper-filters input, .paper-filters select').forEach(control => {
    control.addEventListener('keydown', event => {
      if (event.key === 'Enter') applyPaperFilters();
    });
  });
});
