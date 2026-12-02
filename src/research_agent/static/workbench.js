'use strict';

const workbench = document.querySelector('[data-workbench]');
if (workbench) {
  const mode = workbench.dataset.mode;
  const find = selector => workbench.querySelector(selector);
  const modeParam = new URLSearchParams({mode});
  const idPattern = /^[a-zA-Z0-9_-]{1,80}$/;

  async function request(path, options = {}) {
    const response = await fetch(path, {...options, cache: 'no-store'});
    const data = await response.json();
    if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : '请求失败，请重试。');
    return data;
  }

  function element(tag, text, className) {
    const node = document.createElement(tag);
    if (text) node.textContent = text;
    if (className) node.className = className;
    return node;
  }

  function message(node, text) {
    node.textContent = text;
    node.hidden = !text;
  }

  function referenceLink(ref, text, className = '') {
    const node = element('a', text, className);
    if (ref.kind === 'evidence' && idPattern.test(ref.document_id)) {
      node.href = '/sources/' + ref.document_id + '?' + modeParam;
    } else if (idPattern.test(ref.run_id)) {
      node.href = '/runs/' + ref.run_id + '?' + modeParam;
    }
    return node;
  }

  const form = find('[data-question]');
  const options = [...workbench.querySelectorAll('[data-report-option]')];
  const selected = () => options.filter(option => option.checked).map(option => option.value);
  const scopeCount = find('[data-scope-count]');
  if (form) {
    const input = form.elements.question;
    const send = form.querySelector('[type=submit]');
    const thread = find('[data-thread]');
    const storageKey = 'research-workbench-v1-' + mode;
    const clear = find('[data-clear]');
    const error = find('[data-ask-error]');
    const meta = find('[data-ask-meta]');
    const originalMeta = meta.textContent;
    let busy = false;
    let threads = {};
    try { threads = JSON.parse(sessionStorage.getItem(storageKey) || '{}') || {}; }
    catch { /* The workbench still functions without browser session storage. */ }
    const threadKey = () => selected().sort().join('|');

    function persist(key, turns) {
      delete threads[key];
      if (turns.length) threads[key] = turns.slice(-10);
      threads = Object.fromEntries(Object.entries(threads).slice(-5));
      try { sessionStorage.setItem(storageKey, JSON.stringify(threads)); }
      catch { /* Keep this session usable when browser storage is unavailable. */ }
    }

    function renderTurn({question, result}) {
      const turn = element('article', '', 'wb-turn');
      turn.append(element('p', question, 'wb-user'));
      const answer = element('div', '', 'wb-answer');
      const refs = result.references;
      for (const paragraph of result.paragraphs) {
        const line = element('p', paragraph.text);
        for (const key of paragraph.refs) {
          if (refs[key]) line.append(referenceLink(refs[key], key, 'wb-ref'));
        }
        answer.append(line);
      }
      if (result.gaps.length) {
        const gaps = element('ul', '', 'wb-gaps');
        for (const gap of result.gaps) gaps.append(element('li', gap));
        answer.append(gaps);
      }
      const ids = Object.keys(refs);
      if (ids.length) {
        const details = element('details');
        details.append(element('summary', '查看引用摘录（' + ids.length + '）'));
        for (const key of ids) {
          const ref = refs[key];
          const item = element('div', '', 'wb-reference');
          const title = ref.source_title || ref.title || '研究记录';
          const date = ref.report_day || ref.day;
          item.append(referenceLink(ref, key + ' · ' + date + ' · ' + title));
          if (ref.quote) item.append(element('blockquote', ref.quote));
          details.append(item);
        }
        answer.append(details);
      }
      if (typeof result.estimated_usd === 'number') {
        answer.append(element('small', '本次模型估算费用 $' + result.estimated_usd.toFixed(4), 'wb-answer-footer'));
      }
      turn.append(answer);
      return turn;
    }

    function sync() {
      const count = selected().length;
      const turns = threads[threadKey()] || [];
      for (const option of options) option.disabled = busy || (!option.checked && count >= 3);
      scopeCount.textContent = count + ' 份已选';
      input.disabled = !count || busy;
      send.disabled = !count || busy;
      clear.hidden = !turns.length || busy;
      find('[data-empty]').hidden = !!turns.length;
      thread.hidden = !turns.length;
      thread.replaceChildren(...turns.map(renderTurn));
      thread.scrollTop = thread.scrollHeight;
    }

    for (const option of options) option.addEventListener('change', () => { message(error, ''); sync(); });
    for (const preset of workbench.querySelectorAll('[data-prompt]')) {
      preset.addEventListener('click', () => {
        if (busy) return;
        if (preset.hasAttribute('data-compare')) {
          while (selected().length < 2) options.find(option => !option.checked).checked = true;
        } else if (!selected().length && options.length) {
          options[0].checked = true;
        }
        sync();
        input.value = preset.dataset.prompt;
        input.focus();
      });
    }
    clear.addEventListener('click', () => {
      persist(threadKey(), []);
      message(error, '');
      sync();
      input.focus();
    });
    form.addEventListener('submit', async event => {
      event.preventDefault();
      const question = input.value.trim();
      const run_ids = selected();
      if (busy || !run_ids.length || question.length < 2) return;
      const key = threadKey();
      const turns = threads[key] || [];
      const previous = turns.slice(-3).map(turn => ({
        question: turn.question,
        answer: turn.result.paragraphs.map(paragraph => paragraph.text).join(' ').slice(0, 350),
      }));
      busy = true;
      message(error, '');
      meta.textContent = '正在核对所选报告的证据…';
      sync();
      try {
        const result = await request('/api/workbench/answer?' + modeParam, {
          method: 'POST', headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({question, run_ids, previous}),
        });
        persist(key, [...turns, {question, result}]);
        input.value = '';
      } catch (failure) {
        message(error, failure.message || '回答失败，请重试。');
      } finally {
        busy = false;
        meta.textContent = originalMeta;
        sync();
        input.focus();
      }
    });
    sync();
  }

  const start = find('[data-run-start]');
  const runLink = find('[data-run-link]');
  const reportLink = find('[data-run-report]');
  const runError = find('[data-run-error]');
  const runStatus = find('[data-run-status]');
  const runNote = find('[data-run-note]');
  const eventList = find('[data-run-events]');
  let cursor = 0;
  let runId = workbench.dataset.runId;

  async function progress() {
    if (!idPattern.test(runId)) return;
    const query = new URLSearchParams({mode, after: cursor});
    try {
      const data = await request('/api/workbench/daily/' + runId + '?' + query);
      message(runError, data.diagnostic || '');
      runStatus.textContent = data.status_label;
      runNote.textContent = data.phase + ' · ' + data.steps + ' 步 · ' + data.candidate_count + ' 条线索 · ' + data.claim_count + ' 条核验';
      for (const event of data.events) {
        cursor = event.seq;
        if (event.label === '模型用量' || event.label === '上下文整理') continue;
        eventList.append(element('li', event.label + (event.detail ? ' · ' + event.detail : '')));
        if (eventList.children.length > 5) eventList.firstElementChild.remove();
      }
      eventList.hidden = !eventList.children.length;
      if (data.has_more || data.status === 'running') {
        setTimeout(progress, data.has_more ? 0 : 2500);
      } else if (['complete', 'partial'].includes(data.status)) {
        reportLink.href = '/runs/' + runId + '?' + modeParam;
        reportLink.hidden = false;
        if (!options.some(option => option.value === runId)) {
          runNote.textContent += '。打开报告后可直接追问。';
        }
      }
    } catch {
      message(runError, '暂时无法读取进度，稍后自动重连。');
      setTimeout(progress, 6000);
    }
  }

  start?.addEventListener('click', async () => {
    start.disabled = true;
    message(runError, '');
    runStatus.textContent = '正在启动…';
    try {
      const data = await request('/api/workbench/daily?' + modeParam, {method: 'POST'});
      runId = data.run_id;
      if (!idPattern.test(runId)) throw new Error('无法识别运行记录。');
      start.hidden = true;
      runLink.href = '/runs/' + runId + '?' + new URLSearchParams({mode, tab: 'trace'});
      runLink.hidden = false;
      progress();
    } catch (failure) {
      runStatus.textContent = '等待启动';
      message(runError, failure.message);
      start.disabled = false;
    }
  });
  if (runId) progress();
}
