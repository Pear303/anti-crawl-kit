"""``ack-ui`` 的前端页面（内嵌字符串，不引入构建步骤）。

三个页面，共用同一套配色与排版：

- ``INDEX_HTML``：配方列表 → 填参数 → 运行 → 看日志与历史报告；
- ``WIZARD_HTML``：四步点选建配方（探测、点列表项、点字段、预览保存）；
- ``TASKS_HTML``：任务列表、状态灯、四道门详情与数据出口。

没有构建步骤，也没有前端框架依赖：改完刷新即可。
"""

INDEX_HTML = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>ack-ui · 本地控制台</title>
<style>
:root {
  --bg: #f5f6f8; --panel: #fff; --text: #1f2328; --muted: #656d76;
  --line: #e3e6ea; --ok: #1a7f37; --warn: #9a6700; --fail: #cf222e;
  --info: #0969da; --radius: 10px;
}
@media (prefers-color-scheme: dark) {
  :root {
    --bg: #0f1216; --panel: #171b21; --text: #e6edf3; --muted: #9aa4b2;
    --line: #2a313a; --ok: #4ac26b; --warn: #d29922; --fail: #ff7b72;
    --info: #6cb6ff;
  }
}
* { box-sizing: border-box; }
body {
  margin: 0; background: var(--bg); color: var(--text);
  font: 14px/1.6 -apple-system, BlinkMacSystemFont, "Segoe UI", "Noto Sans SC",
        "PingFang SC", "Microsoft YaHei", sans-serif;
}
.top {
  display: flex; align-items: center; justify-content: space-between;
  padding: 14px 22px; border-bottom: 1px solid var(--line); background: var(--panel);
}
.brand { font-weight: 650; letter-spacing: 0.01em; }
.headlink { margin-left: 12px; font-size: 12px; color: var(--info); text-decoration: none; }
.tag {
  font-family: ui-monospace, Consolas, monospace; font-size: 11px;
  color: var(--muted); border: 1px solid var(--line); border-radius: 999px;
  padding: 1px 8px; margin-left: 6px;
}
.status { font-size: 12px; color: var(--muted); }
.status.busy { color: var(--warn); }
.status.ok { color: var(--ok); }
.status.bad { color: var(--fail); }
.layout { display: grid; grid-template-columns: 260px 1fr; min-height: calc(100vh - 53px); }
.side { border-right: 1px solid var(--line); padding: 18px 14px; background: var(--panel); }
.side h2 { font-size: 12px; color: var(--muted); text-transform: uppercase; letter-spacing: 0.08em; margin: 18px 0 8px; }
.side h2:first-child { margin-top: 0; }
.side ul { list-style: none; margin: 0; padding: 0; }
.side li { margin-bottom: 2px; }
.side button, .side a {
  display: flex; justify-content: space-between; gap: 8px; width: 100%;
  text-align: left; padding: 7px 9px; border: 0; border-radius: 7px;
  background: transparent; color: var(--text); font: inherit; font-size: 13px;
  cursor: pointer; text-decoration: none;
}
.side button:hover, .side a:hover { background: var(--bg); }
.side button.active { background: var(--bg); font-weight: 600; }
.side .meta { color: var(--muted); font-size: 11px; white-space: nowrap; }
.main { padding: 26px 30px 60px; max-width: 980px; }
.empty { color: var(--muted); padding: 60px 0; text-align: center; }
h1 { font-size: 22px; margin: 0 0 6px; font-weight: 650; }
.desc { color: var(--muted); margin: 0 0 18px; white-space: pre-wrap; }
.card { background: var(--panel); border: 1px solid var(--line); border-radius: var(--radius); padding: 16px 18px; margin-bottom: 14px; }
.card h3 { font-size: 13px; margin: 0 0 10px; color: var(--muted); font-weight: 500; }
.fields { display: grid; grid-template-columns: repeat(auto-fill, minmax(220px, 1fr)); gap: 10px; }
.field { display: flex; flex-direction: column; gap: 4px; font-size: 12px; color: var(--muted); }
.field input {
  padding: 7px 9px; border: 1px solid var(--line); border-radius: 7px;
  background: var(--bg); color: var(--text); font: inherit; font-size: 13px;
}
.field input:focus { outline: 2px solid var(--info); outline-offset: -1px; }
.row { display: flex; align-items: center; gap: 14px; margin-top: 14px; flex-wrap: wrap; }
.check { display: flex; align-items: center; gap: 6px; font-size: 13px; color: var(--muted); }
.btn {
  padding: 8px 16px; border-radius: 8px; border: 1px solid var(--text);
  background: var(--text); color: var(--bg); font: inherit; font-weight: 600;
  cursor: pointer; text-decoration: none; display: inline-block;
}
.btn:disabled { opacity: 0.5; cursor: default; }
.btn.ghost { background: transparent; color: var(--text); border-color: var(--line); font-weight: 500; }
.log {
  font-family: ui-monospace, SFMono-Regular, Consolas, monospace; font-size: 12px;
  background: #10141a; color: #d6dee8; border-radius: 8px; padding: 12px;
  min-height: 160px; max-height: 420px; overflow: auto; white-space: pre-wrap;
  line-height: 1.7;
}
.log:empty::before { content: "运行后这里会显示步骤日志"; color: #6b7684; }
.log .t { color: #7d8794; }
.log .ok { color: #4ac26b; }
.log .fail { color: #ff7b72; }
.log .warn { color: #d29922; }
.log .info { color: #6cb6ff; }
.handoff { border: 1px solid var(--warn); border-radius: 8px; padding: 12px; margin-top: 12px; background: var(--panel); }
.handoff h3 { color: var(--warn); margin: 0 0 6px; font-size: 13px; }
.handoff textarea {
  width: 100%; margin: 8px 0; padding: 8px; border: 1px solid var(--line);
  border-radius: 7px; background: var(--bg); color: var(--text); font: inherit;
}
.steps { margin: 0; padding-left: 18px; color: var(--muted); font-size: 12px; }
.steps li { margin: 3px 0; }
.steps code { color: var(--text); }
/* 历史对比 */
.side li.run-item { display: flex; align-items: center; gap: 2px; }
.side li.run-item button { flex: 1; min-width: 0; }
.side li.run-item a.open {
  width: auto; flex: none; padding: 7px 6px; color: var(--muted); font-size: 12px;
}
.delta {
  display: inline-block; padding: 1px 9px; border-radius: 999px;
  font-size: 11px; border: 1px solid var(--line); color: var(--muted);
}
.delta.regressed, .delta.removed { color: var(--fail); border-color: var(--fail); }
.delta.improved { color: var(--ok); border-color: var(--ok); }
.delta.added, .delta.changed { color: var(--info); border-color: var(--info); }
table.diff { width: 100%; border-collapse: collapse; font-size: 12px; }
table.diff th, table.diff td {
  text-align: left; padding: 6px 8px; border-bottom: 1px solid var(--line);
}
table.diff th { color: var(--muted); font-weight: 500; }
table.diff tr.regressed td { background: rgba(207, 34, 46, 0.06); }
table.diff tr.improved td { background: rgba(26, 127, 55, 0.06); }
.mono { font-family: ui-monospace, SFMono-Regular, Consolas, monospace; }
ul.history { list-style: none; margin: 0; padding: 0; }
ul.history li {
  display: flex; justify-content: space-between; gap: 10px;
  padding: 5px 0; border-bottom: 1px solid var(--line); font-size: 12px;
}
ul.history li:last-child { border-bottom: 0; }
a.link { color: var(--info); }
footer { color: var(--muted); font-size: 11px; margin-top: 30px; }
@media (max-width: 720px) {
  .layout { grid-template-columns: 1fr; }
  .side { border-right: 0; border-bottom: 1px solid var(--line); }
  .main { padding: 20px 16px 40px; }
}
</style>
</head>
<body>
<header class="top">
  <div class="brand">anti-crawl-kit <span class="tag">ack-ui</span>
    <a class="headlink" href="/tasks">任务</a>
    <a class="headlink" href="/wizard">建任务</a>
  </div>
  <div class="status" id="status">就绪</div>
</header>
<main class="layout">
  <aside class="side">
    <h2>配方</h2>
    <ul id="recipes"><li class="meta">加载中…</li></ul>
    <h2>历史报告</h2>
    <ul id="runs"><li class="meta">加载中…</li></ul>
  </aside>
  <section class="main" id="panel">
    <div class="empty">从左侧选一个配方，填参数，点运行。</div>
  </section>
</main>
<script>
const recipesEl = document.getElementById('recipes');
const runsEl = document.getElementById('runs');
const panel = document.getElementById('panel');
const statusEl = document.getElementById('status');

let current = null;
let jobId = null;
let source = null;

function esc(value) {
  return String(value == null ? '' : value)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

function setStatus(text, cls) {
  statusEl.textContent = text;
  statusEl.className = 'status' + (cls ? ' ' + cls : '');
}

async function api(path, options) {
  const res = await fetch(path, options);
  const text = await res.text();
  if (!res.ok) throw new Error(text || res.statusText);
  return text ? JSON.parse(text) : {};
}

async function loadRecipes() {
  try {
    const rows = await api('/api/recipes');
    if (!rows.length) {
      recipesEl.innerHTML = '<li class="meta">examples/recipes 下没有配方</li>';
      return;
    }
    recipesEl.innerHTML = rows.map(function (row) {
      const label = row.title || row.id || row.path;
      const meta = row.valid ? (row.steps + ' 步') : '无效';
      return '<li><button data-path="' + esc(row.path) + '"' +
        (row.valid ? '' : ' title="' + esc(row.error) + '"') + '>' +
        '<span>' + esc(label) + '</span><span class="meta">' + esc(meta) + '</span></button></li>';
    }).join('');
    recipesEl.querySelectorAll('button').forEach(function (btn) {
      btn.addEventListener('click', function () { selectRecipe(btn.dataset.path, btn); });
    });
  } catch (err) {
    recipesEl.innerHTML = '<li class="meta">' + esc(err.message) + '</li>';
  }
}

async function loadRuns() {
  try {
    const rows = await api('/api/runs');
    if (!rows.length) {
      runsEl.innerHTML = '<li class="meta">还没有 HTML 报告</li>';
      return;
    }
    runsEl.innerHTML = rows.slice(0, 30).map(function (row) {
      const meta = row.count ? row.count + ' 份' : row.kind;
      return '<li class="run-item">' +
        '<button data-folder="' + esc(row.folder || '') + '" data-name="' + esc(row.name) + '">' +
        '<span>' + esc(row.name) + '</span><span class="meta">' + esc(meta) + '</span></button>' +
        '<a class="open" href="' + esc(row.url) + '" target="_blank" rel="noopener" ' +
        'title="打开最新报告">↗</a></li>';
    }).join('');
    runsEl.querySelectorAll('button').forEach(function (btn) {
      btn.addEventListener('click', function () {
        runsEl.querySelectorAll('button').forEach(function (b) { b.classList.remove('active'); });
        btn.classList.add('active');
        showHistory(btn.dataset.folder, btn.dataset.name);
      });
    });
  } catch (err) {
    runsEl.innerHTML = '<li class="meta">' + esc(err.message) + '</li>';
  }
}

const CHANGE_LABELS = {
  same: '不变', regressed: '退化', improved: '改善',
  added: '新增', removed: '移除', changed: '变化'
};

async function showHistory(folder, name) {
  setStatus('读取历史…', 'busy');
  try {
    const data = await api('/api/runs/history?dir=' + encodeURIComponent(folder));
    const diff = data.diff;
    let body = '';

    if (!diff) {
      const why = data.history.length < 2
        ? '只有一份报告，攒够两份才会出现对比。'
        : '两份报告类型不同，无法对比。';
      body = '<div class="card"><h3>与上一次对比</h3>' +
        '<p class="desc">' + esc(why) + '</p></div>';
    } else {
      const rows = [].concat(diff.items || [], diff.metrics || [])
        .filter(function (item) { return item.change !== 'same'; })
        .map(function (item) {
          return '<tr class="' + esc(item.change) + '">' +
            '<td>' + esc(item.label) + '</td>' +
            '<td class="mono">' + esc(item.before) + '</td>' +
            '<td class="mono">' + esc(item.after) + '</td>' +
            '<td><span class="delta ' + esc(item.change) + '">' +
            esc(CHANGE_LABELS[item.change] || item.change) + '</span></td></tr>';
        }).join('');

      body = '<div class="card"><h3>与上一次对比</h3>' +
        '<div class="row" style="margin-top:0">' +
        '<span class="delta regressed">退化 ' + (diff.regressions || 0) + '</span>' +
        '<span class="delta improved">改善 ' + (diff.improvements || 0) + '</span>' +
        '<span class="delta added">新增 ' + (diff.added || 0) + '</span>' +
        '<span class="delta removed">移除 ' + (diff.removed || 0) + '</span>' +
        '</div>' +
        (rows
          ? '<table class="diff"><thead><tr><th>项目</th><th>上一次</th><th>本次</th><th>变化</th></tr></thead>' +
            '<tbody>' + rows + '</tbody></table>'
          : '<p class="desc" style="margin:12px 0 0">与上一次一致，没有变化。</p>') +
        '</div>';
    }

    const historyRows = data.history.map(function (item) {
      const open = item.url
        ? '<a class="link" href="' + esc(item.url) + '" target="_blank" rel="noopener">打开</a>'
        : '<span class="meta">仅 JSON</span>';
      return '<li><span class="mono">' + esc(item.stem) + '</span>' +
        '<span class="meta">' + esc(item.status) + ' · ' + esc(item.finished_at) +
        ' · ' + open + '</span></li>';
    }).join('');

    panel.innerHTML =
      '<h1>' + esc(name || folder) + '</h1>' +
      '<p class="desc">共 ' + data.history.length + ' 份报告' +
      (data.current ? ' · 最新 ' + esc(data.current.finished_at) : '') + '</p>' +
      body +
      '<div class="card"><h3>历史</h3><ul class="history">' +
      (historyRows || '<li class="meta">没有报告</li>') + '</ul></div>' +
      '<footer>对比口径与 <code>ack-report --baseline auto</code> 一致。' +
      '报告落盘在 runs/ 下，验证墙不会重试。</footer>';
    setStatus('就绪');
  } catch (err) {
    panel.innerHTML = '<div class="empty">' + esc(err.message) + '</div>';
    setStatus('读取失败', 'bad');
  }
}

async function selectRecipe(path, btn) {
  recipesEl.querySelectorAll('button').forEach(function (b) { b.classList.remove('active'); });
  if (btn) btn.classList.add('active');
  try {
    current = await api('/api/recipes/detail?path=' + encodeURIComponent(path));
    renderRecipe();
  } catch (err) {
    panel.innerHTML = '<div class="empty">' + esc(err.message) + '</div>';
  }
}

function renderRecipe() {
  const inputs = Object.entries(current.inputs || {}).map(function (entry) {
    const key = entry[0];
    const raw = entry[1];
    const spec = (raw && typeof raw === 'object') ? raw : { default: raw };
    const type = spec.type === 'number' ? 'number' : 'text';
    const required = spec.required ? ' required' : '';
    const value = spec.default == null ? '' : spec.default;
    return '<label class="field"><span>' + esc(key) +
      (spec.required ? ' *' : '') + '</span><input name="' + esc(key) +
      '" type="' + type + '" value="' + esc(value) + '"' + required + '></label>';
  }).join('');

  const steps = (current.steps || []).map(function (step) {
    const kind = step.kind === 'agent' ? ' <span class="meta">(agent)</span>' : '';
    return '<li><code>' + esc(step.id) + '</code> · ' + esc(step.uses || 'agent') + kind + '</li>';
  }).join('');

  const needsBrowser = (current.steps || []).some(function (step) {
    return String(step.uses || '').indexOf('browser_') === 0;
  });

  panel.innerHTML =
    '<h1>' + esc(current.title || current.id) + '</h1>' +
    '<p class="desc">' + esc(current.description || '') + '</p>' +
    '<div class="card"><h3>参数</h3>' +
    '<form id="run-form"><div class="fields">' + inputs + '</div>' +
    '<div class="row">' +
    '<label class="check"><input type="checkbox" id="with-browser"' +
    (needsBrowser ? ' checked' : '') + '> 启动浏览器</label>' +
    '<button class="btn" type="submit" id="run-btn">运行</button>' +
    '</div></form></div>' +
    '<div class="card"><h3>步骤</h3><ol class="steps">' + steps + '</ol></div>' +
    '<div class="card"><h3>日志</h3><div class="log" id="log"></div>' +
    '<div id="result"></div></div>' +
    '<footer>只监听本机；cookie 请用环境变量，不要贴进页面。</footer>';

  document.getElementById('run-form').addEventListener('submit', function (event) {
    event.preventDefault();
    runRecipe();
  });
}

async function runRecipe() {
  const form = document.getElementById('run-form');
  const inputs = {};
  new FormData(form).forEach(function (value, key) { inputs[key] = value; });
  const withBrowser = document.getElementById('with-browser').checked;
  const logEl = document.getElementById('log');
  logEl.textContent = '';
  document.getElementById('run-btn').disabled = true;
  setStatus('运行中…', 'busy');

  try {
    const data = await api('/api/run', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ recipe: current.path, inputs: inputs, with_browser: withBrowser })
    });
    jobId = data.job_id;
    watch(jobId);
  } catch (err) {
    logEl.innerHTML = '<span class="fail">' + esc(err.message) + '</span>';
    setStatus('启动失败', 'bad');
    document.getElementById('run-btn').disabled = false;
  }
}

function appendEvent(event) {
  const logEl = document.getElementById('log');
  if (!logEl) return;
  const time = (event.at || '').slice(11);
  let cls = 'info';
  let text = '';
  if (event.type === 'step_start') {
    text = '→ ' + event.step_id + '  (' + event.uses + ')';
  } else if (event.type === 'step_ok') {
    cls = 'ok';
    text = '✓ ' + event.step_id + '  ' + (event.elapsed_ms || 0) + 'ms';
  } else if (event.type === 'step_failed') {
    cls = 'fail';
    text = '✗ ' + event.step_id + '  ' + (event.error || '');
  } else if (event.type === 'step_skipped') {
    cls = 'warn';
    text = '- ' + event.step_id + '  跳过';
  } else if (event.type === 'needs_agent') {
    cls = 'warn';
    text = '? ' + event.step_id + '  需要人工判断';
  } else if (event.type === 'done') {
    cls = event.status === 'done' ? 'ok' : 'fail';
    text = '■ 结束：' + event.status + (event.error ? '  ' + event.error : '');
  } else {
    text = event.type;
  }
  const line = document.createElement('div');
  line.innerHTML = '<span class="t">' + esc(time) + '</span> ' +
    '<span class="' + cls + '">' + esc(text) + '</span>';
  logEl.appendChild(line);
  logEl.scrollTop = logEl.scrollHeight;
}

function watch(id) {
  if (source) source.close();
  source = new EventSource('/api/jobs/' + id + '/events');
  source.onmessage = function (message) {
    const event = JSON.parse(message.data);
    appendEvent(event);
    if (event.type === 'needs_agent') showHandoff(event);
    if (event.type === 'done') {
      source.close();
      source = null;
      finish(id);
    }
  };
  source.onerror = function () {
    // 服务端关闭或网络抖动：EventSource 会自己重连，这里不重复建连。
  };
}

async function finish(id) {
  const btn = document.getElementById('run-btn');
  if (btn) btn.disabled = false;
  try {
    const snapshot = await api('/api/jobs/' + id);
    const result = document.getElementById('result');
    if (!result) return;
    if (snapshot.status === 'needs_agent') {
      setStatus('等待判断', 'busy');
      return;
    }
    const cls = snapshot.status === 'done' ? 'ok' : 'bad';
    setStatus(snapshot.status === 'done' ? '完成' : '失败', cls);
    result.innerHTML = '<div class="row">' +
      '<a class="btn ghost" href="/api/jobs/' + id + '/report" target="_blank">打开 HTML 报告</a>' +
      '<span class="meta">' + esc(snapshot.error || '') + '</span></div>';
  } catch (err) {
    setStatus('读取结果失败', 'bad');
  }
}

function showHandoff(event) {
  const logEl = document.getElementById('log');
  const handoff = event.handoff || {};
  const box = document.createElement('div');
  box.className = 'handoff';
  box.innerHTML = '<h3>需要判断 · ' + esc(handoff.step_id || event.step_id) + '</h3>' +
    '<div>' + esc(handoff.prompt || '') + '</div>' +
    '<textarea id="handoff-value" rows="4" placeholder="按 schema 填 JSON，或写一句结论"></textarea>' +
    '<button class="btn" id="resume-btn">继续</button>';
  logEl.appendChild(box);
  document.getElementById('resume-btn').addEventListener('click', async function () {
    const raw = document.getElementById('handoff-value').value;
    let value = raw;
    try { value = JSON.parse(raw); } catch (err) { /* 不是 JSON 就按字符串传 */ }
    try {
      await api('/api/jobs/' + jobId + '/resume', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ value: value })
      });
      box.remove();
      setStatus('运行中…', 'busy');
      watch(jobId);
    } catch (err) {
      setStatus('继续失败：' + err.message, 'bad');
    }
  });
}

loadRecipes();
loadRuns();
</script>
</body>
</html>
"""

# ack-report 单文件 HTML 的样式（与 ack-ui 的样式分开维护）
REPORT_CSS = """
:root {
  --bg: #f5f6f8;
  --panel: #ffffff;
  --text: #1f2328;
  --muted: #656d76;
  --line: #e3e6ea;
  --ok: #1a7f37;
  --ok-bg: #e9f6ec;
  --warn: #9a6700;
  --warn-bg: #fff7e0;
  --fail: #cf222e;
  --fail-bg: #ffecec;
  --info: #0969da;
  --info-bg: #eaf2fd;
  --muted-bg: #f0f2f4;
  --radius: 10px;
  --shadow: 0 1px 2px rgba(31, 35, 40, 0.06);
}
@media (prefers-color-scheme: dark) {
  :root {
    --bg: #0f1216;
    --panel: #171b21;
    --text: #e6edf3;
    --muted: #9aa4b2;
    --line: #2a313a;
    --ok: #4ac26b;
    --ok-bg: #12261a;
    --warn: #d29922;
    --warn-bg: #2a2110;
    --fail: #ff7b72;
    --fail-bg: #2d1517;
    --info: #6cb6ff;
    --info-bg: #10233a;
    --muted-bg: #1c222a;
    --shadow: none;
  }
}
* { box-sizing: border-box; }
body {
  margin: 0;
  background: var(--bg);
  color: var(--text);
  font: 14px/1.65 -apple-system, BlinkMacSystemFont, "Segoe UI", "Noto Sans SC",
        "PingFang SC", "Microsoft YaHei", sans-serif;
}
.page { max-width: 1120px; margin: 0 auto; padding: 40px 24px 64px; }
.head { margin-bottom: 24px; }
.kicker {
  font-size: 12px; letter-spacing: 0.12em; text-transform: uppercase;
  color: var(--muted); margin-bottom: 8px;
}
h1 { font-size: 28px; line-height: 1.25; margin: 0 0 8px; font-weight: 650; }
h2 { font-size: 15px; margin: 0; font-weight: 600; }
.sub { color: var(--muted); margin: 0 0 14px; word-break: break-all; }
.meta { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; color: var(--muted); font-size: 12px; }
.badge { padding: 4px 12px; font-size: 12px; letter-spacing: 0.02em; }
.stats { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 12px; margin-bottom: 28px; }
.stat { background: var(--panel); border: 1px solid var(--line); border-radius: var(--radius); padding: 14px 16px; box-shadow: var(--shadow); }
.stat-label { font-size: 12px; color: var(--muted); margin-bottom: 4px; }
.stat-value { font-size: 22px; font-weight: 650; font-variant-numeric: tabular-nums; }
.section { background: var(--panel); border: 1px solid var(--line); border-radius: var(--radius); padding: 18px 20px; margin-bottom: 16px; box-shadow: var(--shadow); }
.section-head { display: flex; align-items: center; justify-content: space-between; gap: 12px; margin-bottom: 12px; flex-wrap: wrap; }
.hint { color: var(--muted); font-size: 12px; margin: -4px 0 12px; }
.filters { display: flex; gap: 6px; flex-wrap: wrap; }
.filter, .ghost {
  border: 1px solid var(--line); background: transparent; color: var(--muted);
  border-radius: 999px; padding: 3px 10px; font-size: 12px; cursor: pointer;
  font-family: inherit;
}
.filter:hover, .ghost:hover { color: var(--text); border-color: var(--muted); }
.filter.active { background: var(--text); border-color: var(--text); color: var(--bg); }
.matrix { display: grid; grid-template-columns: repeat(auto-fill, minmax(230px, 1fr)); gap: 10px; }
.cell { border: 1px solid var(--line); border-left-width: 3px; border-radius: 8px; padding: 10px 12px; background: var(--bg); }
.cell-top { display: flex; align-items: center; gap: 7px; }
.dot { width: 7px; height: 7px; border-radius: 50%; background: var(--muted); flex: none; }
.cell-name { font-weight: 600; font-size: 13px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.cell-score { margin-left: auto; font-size: 11px; color: var(--muted); font-variant-numeric: tabular-nums; }
.cell-sub { font-family: ui-monospace, SFMono-Regular, Consolas, monospace; font-size: 11px; color: var(--muted); margin-top: 4px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.cell-detail { font-size: 12px; margin-top: 4px; }
.cell-note { font-size: 11px; color: var(--muted); margin-top: 4px; }
.tone-ok { border-left-color: var(--ok); }
.tone-ok .dot { background: var(--ok); }
.tone-warn { border-left-color: var(--warn); }
.tone-warn .dot { background: var(--warn); }
.tone-fail { border-left-color: var(--fail); }
.tone-fail .dot { background: var(--fail); }
.tone-muted { border-left-color: var(--line); }
.tone-muted .dot { background: var(--muted); }
.stat.tone-ok .stat-value { color: var(--ok); }
.stat.tone-warn .stat-value { color: var(--warn); }
.stat.tone-fail .stat-value { color: var(--fail); }
.pill { display: inline-block; padding: 1px 8px; border-radius: 999px; font-size: 11px; font-weight: 600; background: var(--muted-bg); color: var(--muted); }
.pill.tone-ok { background: var(--ok-bg); color: var(--ok); }
.pill.tone-warn { background: var(--warn-bg); color: var(--warn); }
.pill.tone-fail { background: var(--fail-bg); color: var(--fail); }
.table-wrap { overflow-x: auto; }
table { width: 100%; border-collapse: collapse; font-size: 13px; }
th, td { text-align: left; padding: 8px 10px; border-bottom: 1px solid var(--line); vertical-align: top; }
th { color: var(--muted); font-weight: 500; font-size: 12px; white-space: nowrap; }
tr:last-child td { border-bottom: none; }
td.mono, .mono { font-family: ui-monospace, SFMono-Regular, Consolas, monospace; font-size: 12px; }
.gates { display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 10px; }
.gate { border: 1px solid var(--line); border-top-width: 3px; border-radius: 8px; padding: 12px; background: var(--bg); }
.gate-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
.gate-id { font-family: ui-monospace, SFMono-Regular, Consolas, monospace; font-size: 12px; color: var(--muted); }
.gate-name { font-weight: 600; margin-top: 6px; }
.gate-sum { font-size: 12px; color: var(--muted); margin-top: 4px; }
.gate-time { font-size: 11px; color: var(--muted); margin-top: 6px; font-variant-numeric: tabular-nums; }
.gate-gaps { margin: 8px 0 0; padding-left: 18px; font-size: 12px; color: var(--warn); }
.tone-ok.gate { border-top-color: var(--ok); }
.tone-warn.gate { border-top-color: var(--warn); }
.tone-fail.gate { border-top-color: var(--fail); }
.cards { display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 10px; }
.card { border: 1px solid var(--line); border-radius: 8px; padding: 12px; background: var(--bg); }
.card-title { font-size: 12px; color: var(--muted); }
.card-value { font-size: 18px; font-weight: 650; margin-top: 4px; word-break: break-all; }
.card-detail { font-size: 12px; color: var(--muted); margin-top: 4px; }
.list { margin: 0; padding-left: 20px; }
.list li { margin: 4px 0; }
details { margin-top: 4px; }
summary { cursor: pointer; color: var(--muted); font-size: 12px; }
pre.raw {
  background: var(--bg); border: 1px solid var(--line); border-radius: 8px;
  padding: 12px; overflow: auto; max-height: 520px;
  font-family: ui-monospace, SFMono-Regular, Consolas, monospace;
  font-size: 12px; line-height: 1.5;
}
footer { color: var(--muted); font-size: 12px; margin-top: 28px; text-align: center; }
[hidden] { display: none !important; }
@media print {
  body { background: #fff; }
  .page { max-width: none; padding: 0; }
  .section, .stat { box-shadow: none; break-inside: avoid; }
  .filters, .ghost { display: none; }
}
"""


# 新建任务向导：独立页面，和主控制台共用配色但互不干扰。
# 之所以不做成主页面里的一个面板，是因为向导有独立的四步状态机，
# 混进主页面会把那里已经很长的渲染逻辑搅乱。
WIZARD_HTML = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>ack-ui · 新建任务</title>
<style>
:root {
  --bg:#f5f6f8; --panel:#fff; --text:#1f2328; --muted:#656d76;
  --line:#e3e6ea; --ok:#1a7f37; --warn:#9a6700; --fail:#cf222e;
  --info:#0969da; --radius:10px;
}
@media (prefers-color-scheme: dark) {
  :root { --bg:#0f1216; --panel:#171b21; --text:#e6edf3; --muted:#9aa4b2;
          --line:#2a313a; --ok:#4ac26b; --warn:#d29922; --fail:#ff7b72; --info:#6cb6ff; }
}
* { box-sizing: border-box; }
body { margin:0; background:var(--bg); color:var(--text);
  font:14px/1.6 -apple-system, BlinkMacSystemFont, "Segoe UI", "Noto Sans SC",
       "PingFang SC", "Microsoft YaHei", sans-serif; }
.top { display:flex; align-items:center; justify-content:space-between;
  padding:14px 22px; border-bottom:1px solid var(--line); background:var(--panel); }
.brand { font-weight:650; }
.headlink { margin-left: 12px; font-size: 12px; color: var(--info); text-decoration: none; }
.tag { font-family:ui-monospace,Consolas,monospace; font-size:11px; color:var(--muted);
  border:1px solid var(--line); border-radius:999px; padding:1px 8px; margin-left:6px; }
.status { font-size:12px; color:var(--muted); }
.status.busy { color:var(--warn); }
.status.ok { color:var(--ok); }
.status.bad { color:var(--fail); }
.steps { display:flex; gap:6px; padding:14px 22px; flex-wrap:wrap;
  border-bottom:1px solid var(--line); background:var(--panel); }
.step { font-size:12px; color:var(--muted); padding:4px 12px; border-radius:999px;
  border:1px solid var(--line); }
.step.active { background:var(--text); border-color:var(--text); color:var(--bg); font-weight:600; }
.wrap { max-width:900px; margin:0 auto; padding:26px 22px 70px; }
.panel h1 { font-size:19px; margin:0 0 6px; font-weight:650; }
.desc { color:var(--muted); margin:0 0 18px; }
.row { display:flex; gap:10px; align-items:center; flex-wrap:wrap; margin-top:14px; }
input, select { padding:8px 10px; border:1px solid var(--line); border-radius:8px;
  background:var(--panel); color:var(--text); font:inherit; font-size:13px; }
input:focus, select:focus { outline:2px solid var(--info); outline-offset:-1px; }
#url { flex:1; min-width:280px; }
button { padding:8px 15px; border-radius:8px; border:1px solid var(--text);
  background:var(--text); color:var(--bg); font:inherit; font-weight:600; cursor:pointer; }
button:disabled { opacity:.5; cursor:default; }
button.ghost { background:transparent; color:var(--text); border-color:var(--line); font-weight:500; }
.cands { display:grid; gap:8px; }
.cand { display:block; width:100%; text-align:left; padding:11px 13px;
  border:1px solid var(--line); border-radius:9px; background:var(--panel);
  color:var(--text); font-weight:400; cursor:pointer; }
.cand:hover { border-color:var(--info); }
.cand code { font-family:ui-monospace,Consolas,monospace; font-size:12px; }
.cand .n { margin-left:8px; font-size:11px; color:var(--info); }
.cand .sample { display:block; margin-top:4px; font-size:12px; color:var(--muted);
  overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.card { border:1px solid var(--line); border-radius:var(--radius); padding:14px 16px;
  background:var(--panel); margin-top:14px; }
.card.ok-card { border-left:3px solid var(--ok); }
.card.warn-card { border-left:3px solid var(--warn); }
.k { font-size:11px; color:var(--muted); margin-top:8px; }
.k:first-child { margin-top:0; }
.v { font-size:13px; word-break:break-all; }
code { font-family:ui-monospace,Consolas,monospace; font-size:12px;
  background:var(--bg); padding:1px 5px; border-radius:4px; }
.pill { display:inline-block; padding:1px 8px; border-radius:999px; font-size:11px;
  background:var(--bg); border:1px solid var(--line); color:var(--muted); margin-left:6px; }
.mini { padding:3px 9px; font-size:11px; font-weight:400; margin:2px 2px 0 0;
  background:var(--bg); color:var(--text); border:1px solid var(--line); }
table { width:100%; border-collapse:collapse; font-size:12px; margin-top:14px; }
th, td { text-align:left; padding:7px 9px; border-bottom:1px solid var(--line); }
th { color:var(--muted); font-weight:500; }
.mono { font-family:ui-monospace,Consolas,monospace; }
.scroll { overflow-x:auto; }
.muted { color:var(--muted); }
.bad { color:var(--fail); }
pre { background:var(--bg); border:1px solid var(--line); border-radius:8px;
  padding:12px; overflow:auto; max-height:420px; font-size:12px;
  font-family:ui-monospace,Consolas,monospace; }
[hidden] { display:none !important; }
a.link { color:var(--info); }
</style>
</head>
<body>
<header class="top">
  <div class="brand">anti-crawl-kit <span class="tag">新建任务</span>
    <a class="headlink" href="/">配方</a>
    <a class="headlink" href="/tasks">任务</a>
  </div>
  <div class="status" id="status">就绪</div>
</header>
<nav class="steps">
  <span class="step active" data-n="1">1 输入地址</span>
  <span class="step" data-n="2">2 确认列表项</span>
  <span class="step" data-n="3">3 添加字段</span>
  <span class="step" data-n="4">4 预览保存</span>
  <a class="link" href="/" style="margin-left:auto;font-size:12px">返回控制台</a>
</nav>
<main class="wrap">

<section class="panel" data-step="1">
  <h1>输入要采集的页面</h1>
  <p class="desc">
    会打开一个真实浏览器窗口。点选就在那个窗口里做——iframe 嵌不进来，
    截图坐标又会随滚动错位，所以只能用真实窗口。
  </p>
  <div class="row">
    <input id="url" placeholder="https://example.com/list" autocomplete="off">
    <button id="probe">开始探测</button>
  </div>
  <div id="probe-result"></div>
</section>

<section class="panel" data-step="2" hidden>
  <h1>确认列表项</h1>
  <p class="desc">
    列表项是「每一条记录」的外层元素。选错了，后面所有字段都会对不齐。
    下面是从页面结构里找到的重复块，命中数就是要抓的条数。
  </p>
  <div id="cands" class="cands"></div>
  <div class="row">
    <button class="ghost" id="pick-item">在浏览器里点选一条</button>
    <button class="ghost" id="back1">返回</button>
  </div>
  <div id="item-pending"></div>
</section>

<section class="panel" data-step="3" hidden>
  <h1>添加字段</h1>
  <p class="desc">
    现在点选「这一条记录里」的标题、链接、时间等。点完回到本页确认字段名。
    至少要加一个字段才能预览。
  </p>
  <div class="row">
    <button id="pick-field">在浏览器里点选字段</button>
    <button class="ghost" id="verify">检查覆盖率</button>
  </div>
  <div id="field-pending"></div>
  <div class="scroll"><table id="fields"></table></div>
  <div class="row">
    <button class="ghost" id="back2">上一步</button>
    <button id="to-preview">预览</button>
  </div>
</section>

<section class="panel" data-step="4" hidden>
  <h1>预览并保存</h1>
  <p class="desc">
    保存前会先用这份配方试跑一遍。试跑不通过就不落盘——
    不允许保存一个没验证过的配方。
  </p>
  <div id="preview"></div>
  <div class="row">
    <input id="rid" placeholder="recipe_id，如 example_list">
    <input id="rtitle" placeholder="任务标题">
    <button id="save">保存配方</button>
    <button class="ghost" id="back3">上一步</button>
  </div>
  <pre id="saved" hidden></pre>
</section>

</main>
<script>
const state = { sid: null, url: '', itemSelector: '', fields: [], pendingAt: 0, verifyOk: null };
let timer = null;

function $(id) { return document.getElementById(id); }

function esc(value) {
  return String(value == null ? '' : value)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

function setStatus(text, cls) {
  const el = $('status');
  el.textContent = text || '';
  el.className = 'status' + (cls ? ' ' + cls : '');
}

async function api(path, body) {
  const options = body === undefined ? {} : {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body)
  };
  const res = await fetch(path, options);
  const text = await res.text();
  let data;
  try { data = JSON.parse(text); } catch (e) { data = { error: text }; }
  if (!res.ok) throw new Error(data.error || ('HTTP ' + res.status));
  return data;
}

function show(step) {
  document.querySelectorAll('[data-step]').forEach(function (el) {
    el.hidden = el.getAttribute('data-step') !== String(step);
  });
  document.querySelectorAll('.step').forEach(function (el) {
    el.classList.toggle('active', el.getAttribute('data-n') === String(step));
  });
}

function guessId(url) {
  try {
    const u = new URL(url);
    const seg = u.pathname.split('/').filter(Boolean).pop() || '';
    const raw = seg || u.hostname;
    const clean = raw.toLowerCase().replace(/[^a-z0-9_-]+/g, '_').replace(/^_+|_+$/g, '');
    return clean || ('task_' + Date.now().toString(36));
  } catch (e) {
    return 'task_' + Date.now().toString(36);
  }
}

function startPoll() {
  if (timer) return;
  timer = setInterval(poll, 800);
}

function stopPoll() {
  if (timer) { clearInterval(timer); timer = null; }
}

async function poll() {
  if (!state.sid) { stopPoll(); return; }
  let st;
  try {
    st = await api('/api/wizard/' + state.sid + '/state');
  } catch (e) {
    stopPoll();
    return;
  }
  if (st.closed) {
    stopPoll();
    setStatus('浏览器已关闭，请重新探测', 'bad');
    return;
  }
  if (st.pending && st.pending.at !== state.pendingAt) {
    state.pendingAt = st.pending.at;
    if (st.pending.mode === 'item') renderItemPending(st.pending);
    else renderFieldPending(st.pending);
    stopPoll();
    setStatus('已选中，请在本页确认', 'ok');
  }
}

function renderCandidates(rows) {
  if (!rows.length) {
    $('cands').innerHTML = '<p class="muted">没找到明显的重复结构，请用下面的按钮手动点一条记录。</p>';
    return;
  }
  $('cands').innerHTML = rows.map(function (r) {
    return '<button class="cand" data-sel="' + esc(r.selector) + '">' +
      '<code>' + esc(r.selector) + '</code><span class="n">' + r.count + ' 个</span>' +
      '<span class="sample">' + esc(r.sample_text || '（无文本）') + '</span></button>';
  }).join('');
  $('cands').querySelectorAll('.cand').forEach(function (btn) {
    btn.addEventListener('click', function () { confirmItem(btn.getAttribute('data-sel')); });
  });
}

async function confirmItem(selector) {
  setStatus('确认列表项…', 'busy');
  try {
    const data = await api('/api/wizard/' + state.sid + '/confirm',
      { target: 'item', selector: selector });
    state.itemSelector = data.item_selector;
    setStatus('列表项命中 ' + data.item_count + ' 条', 'ok');
    $('pick-item').textContent = '重新点选列表项';
    show(3);
  } catch (e) {
    setStatus(e.message, 'bad');
  }
}

function renderItemPending(p) {
  const cands = (p.candidates || []).slice(1, 5);
  $('item-pending').innerHTML =
    '<div class="card ok-card">' +
      '<div class="k">已选中</div>' +
      '<div class="v"><code>' + esc(p.selector) + '</code></div>' +
      '<div class="k">文本</div>' +
      '<div class="v">' + esc(p.text || '（空）') + '</div>' +
      (cands.length ? '<div class="k">其他候选</div><div class="v">' +
        cands.map(function (c) {
          return '<button class="mini" data-sel="' + esc(c.selector) + '">' +
            esc(c.selector) + ' · ' + esc(Number(c.count) || 0) + '</button>';
        }).join('') + '</div>' : '') +
      '<div class="row"><button id="ok-item">用这个选择器</button></div>' +
    '</div>';
  $('item-pending').querySelectorAll('.mini').forEach(function (b) {
    b.addEventListener('click', function () { confirmItem(b.getAttribute('data-sel')); });
  });
  const ok = $('ok-item');
  if (ok) ok.addEventListener('click', function () { confirmItem(p.selector); });
}

function renderFieldPending(p) {
  const guess = p.href ? 'attr' : 'text';
  $('field-pending').innerHTML =
    '<div class="card ok-card">' +
      '<div class="k">已选中</div>' +
      '<div class="v"><code>' + esc(p.selector) + '</code>' +
        '<span class="pill">单条内命中 ' + esc(Number(p.hits_in_item) || 0) + '</span></div>' +
      '<div class="k">文本</div>' +
      '<div class="v">' + esc(p.text || '（空）') + '</div>' +
      '<div class="row">' +
        '<input id="fname" placeholder="字段名，如 title">' +
        '<select id="ftype">' +
          '<option value="text"' + (guess === 'text' ? ' selected' : '') + '>文本</option>' +
          '<option value="attr"' + (guess === 'attr' ? ' selected' : '') + '>属性</option>' +
          '<option value="html">HTML</option>' +
        '</select>' +
        '<input id="fattr" placeholder="属性名" value="href" style="width:110px">' +
        '<button id="ok-field">添加字段</button>' +
      '</div>' +
    '</div>';
  const ok = $('ok-field');
  if (ok) ok.addEventListener('click', async function () {
    const name = $('fname').value.trim();
    if (!name) { setStatus('请先填字段名', 'bad'); return; }
    try {
      const data = await api('/api/wizard/' + state.sid + '/confirm', {
        target: 'field',
        name: name,
        selector: p.selector,
        type: $('ftype').value,
        attr: $('fattr').value.trim()
      });
      state.fields = state.fields
        .filter(function (f) { return f.name !== data.field.name; })
        .concat([data.field]);
      renderFields();
      $('field-pending').innerHTML = '';
      setStatus('已添加字段 ' + name, 'ok');
    } catch (e) {
      setStatus(e.message, 'bad');
    }
  });
}

function renderFields() {
  if (!state.fields.length) { $('fields').innerHTML = ''; return; }
  $('fields').innerHTML =
    '<tr><th>字段</th><th>选择器</th><th>类型</th><th>覆盖率</th></tr>' +
    state.fields.map(function (f) {
      const pct = f.coverage ? Math.round(f.coverage * 100) + '%' : '—';
      return '<tr><td>' + esc(f.name) + '</td>' +
        '<td class="mono">' + esc(f.selector) + '</td>' +
        '<td>' + esc(f.type) + (f.type === 'attr' ? ' @' + esc(f.attr) : '') + '</td>' +
        '<td>' + pct + '</td></tr>';
    }).join('');
}

$('probe').addEventListener('click', async function () {
  const url = $('url').value.trim();
  if (!url) { setStatus('请先填地址', 'bad'); return; }
  setStatus('探测中…', 'busy');
  $('probe-result').innerHTML = '<p class="muted">正在启动浏览器并分析页面结构，最多等十几秒…</p>';
  try {
    const data = await api('/api/wizard/probe', { url: url, wait_ms: 1500 });
    state.sid = data.session_id;
    state.url = data.url;
    $('rid').value = guessId(data.url);
    $('rtitle').value = data.title || guessId(data.url);
    const shape = data.shape || {};
    $('probe-result').innerHTML =
      '<div class="card">' +
        '<div class="k">页面</div><div class="v">' + esc(data.title) + '</div>' +
        '<div class="k">形态</div><div class="v"><code>' + esc(shape.kind) +
          '</code> · ' + esc(shape.advice) + '</div>' +
      '</div>';
    renderCandidates(data.item_candidates || []);
    setStatus(data.browser_visible ? '请在弹出的浏览器窗口里操作' : '探测完成',
      data.browser_visible ? 'busy' : 'ok');
    show(2);
  } catch (e) {
    setStatus(e.message, 'bad');
    $('probe-result').innerHTML = '<p class="bad">' + esc(e.message) + '</p>';
  }
});

$('pick-item').addEventListener('click', async function () {
  try {
    await api('/api/wizard/' + state.sid + '/mode', { mode: 'item' });
    setStatus('请到浏览器窗口里点击「一条记录」', 'busy');
    startPoll();
  } catch (e) { setStatus(e.message, 'bad'); }
});

$('pick-field').addEventListener('click', async function () {
  if (!state.itemSelector) { setStatus('请先确认列表项', 'bad'); return; }
  try {
    await api('/api/wizard/' + state.sid + '/mode', { mode: 'field' });
    setStatus('请到浏览器窗口里点击一个字段', 'busy');
    startPoll();
  } catch (e) { setStatus(e.message, 'bad'); }
});

$('verify').addEventListener('click', async function () {
  if (!state.fields.length) { setStatus('请先添加字段', 'bad'); return; }
  setStatus('检查覆盖率…', 'busy');
  try {
    const data = await api('/api/wizard/' + state.sid + '/verify', {});
    state.verifyOk = !!data.ok;
    state.fields = data.fields || state.fields;
    renderFields();
    if (data.warnings && data.warnings.length) {
      $('field-pending').innerHTML = '<div class="card warn-card">' +
        '<div class="k">提示</div>' +
        data.warnings.map(function (w) { return '<div class="v">' + esc(w) + '</div>'; }).join('') +
        '</div>';
      setStatus(data.ok ? '有提示，但可以继续' : '覆盖率不合格，建议换选择器',
        data.ok ? 'busy' : 'bad');
    } else {
      $('field-pending').innerHTML = '';
      setStatus('所有字段覆盖率 100%', 'ok');
    }
  } catch (e) { setStatus(e.message, 'bad'); }
});

$('to-preview').addEventListener('click', async function () {
  if (!state.fields.length) { setStatus('请至少添加一个字段', 'bad'); return; }
  setStatus('预览中…', 'busy');
  try {
    const data = await api('/api/wizard/' + state.sid + '/preview', { limit: 10 });
    const rows = data.rows || [];
    if (!rows.length) {
      $('preview').innerHTML = '<p class="bad">0 条。选择器可能已过期，回上一步重新点选。</p>';
      setStatus('预览为空', 'bad');
      return;
    }
    const cols = Object.keys(rows[0]);
    $('preview').innerHTML =
      '<p class="muted">共 ' + data.total + ' 条，下面是前 ' + rows.length + ' 条</p>' +
      '<div class="scroll"><table><tr>' +
      cols.map(function (c) { return '<th>' + esc(c) + '</th>'; }).join('') + '</tr>' +
      rows.map(function (r) {
        return '<tr>' + cols.map(function (c) {
          return '<td>' + esc(r[c]) + '</td>';
        }).join('') + '</tr>';
      }).join('') + '</table></div>';
    setStatus('预览正常', 'ok');
    show(4);
  } catch (e) { setStatus(e.message, 'bad'); }
});

$('save').addEventListener('click', async function () {
  const rid = $('rid').value.trim();
  if (!rid) { setStatus('请先填 recipe_id', 'bad'); return; }
  // 后端也会拦，这里提前说清楚，省得用户填完表单才被拒
  if (state.verifyOk === false) {
    setStatus('覆盖率不合格，请先回上一步换选择器', 'bad');
    return;
  }
  setStatus('试运行并保存…（会再跑一遍配方）', 'busy');
  try {
    const data = await api('/api/wizard/' + state.sid + '/save', {
      recipe_id: rid,
      title: $('rtitle').value.trim(),
      filename: rid + '.yaml'
    });
    $('saved').hidden = false;
    $('saved').textContent = data.yaml;
    setStatus('已保存 ' + data.path + '（试运行 ' + data.dry_run.count + ' 条）', 'ok');
    try { await api('/api/wizard/' + state.sid + '/close', {}); } catch (e) {}
    state.sid = null;
  } catch (e) {
    setStatus(e.message, 'bad');
  }
});

$('back1').addEventListener('click', function () { show(1); });
$('back2').addEventListener('click', function () { show(2); });
$('back3').addEventListener('click', function () { show(3); });

show(1);
</script>
</body>
</html>
"""


TASKS_HTML = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>ack-ui · 任务</title>
<style>
:root {
  --bg: #f5f6f8; --panel: #fff; --text: #1f2328; --muted: #656d76;
  --line: #e3e6ea; --ok: #1a7f37; --warn: #9a6700; --fail: #cf222e;
  --info: #0969da; --radius: 10px;
}
@media (prefers-color-scheme: dark) {
  :root {
    --bg: #0f1216; --panel: #171b21; --text: #e6edf3; --muted: #9aa4b2;
    --line: #2a313a; --ok: #4ac26b; --warn: #d29922; --fail: #ff7b72;
    --info: #6cb6ff;
  }
}
* { box-sizing: border-box; }
body {
  margin: 0; background: var(--bg); color: var(--text);
  font: 14px/1.6 -apple-system, BlinkMacSystemFont, "Segoe UI", "Noto Sans SC",
        "PingFang SC", "Microsoft YaHei", sans-serif;
}
.top {
  display: flex; align-items: center; justify-content: space-between;
  padding: 14px 22px; border-bottom: 1px solid var(--line); background: var(--panel);
}
.brand { font-weight: 650; letter-spacing: 0.01em; }
.tag {
  font-family: ui-monospace, Consolas, monospace; font-size: 11px;
  color: var(--muted); border: 1px solid var(--line); border-radius: 999px;
  padding: 1px 8px; margin-left: 6px;
}
.headlink { margin-left: 12px; font-size: 12px; color: var(--info); text-decoration: none; }
.status { font-size: 12px; color: var(--muted); }
.status.busy { color: var(--warn); }
.status.ok { color: var(--ok); }
.status.bad { color: var(--fail); }
.wrap { max-width: 1120px; margin: 0 auto; padding: 26px 24px 60px; }
h1 { font-size: 22px; margin: 0 0 6px; font-weight: 650; }
.desc { color: var(--muted); margin: 0 0 16px; }
.sched {
  display: flex; gap: 14px; flex-wrap: wrap; align-items: center;
  padding: 10px 12px; border: 1px solid var(--line); border-radius: 8px;
  background: var(--panel); font-size: 12px; margin-bottom: 16px;
}
table { width: 100%; border-collapse: collapse; background: var(--panel); border: 1px solid var(--line); }
th, td { text-align: left; padding: 9px 10px; border-bottom: 1px solid var(--line); font-size: 13px; vertical-align: top; }
th { color: var(--muted); font-weight: 500; font-size: 12px; }
tbody tr[data-id] { cursor: pointer; }
tbody tr[data-id]:hover, tbody tr.sel { background: var(--bg); }
.meta { color: var(--muted); font-size: 11px; }
.mono { font-family: ui-monospace, Consolas, monospace; }
.chip {
  display: inline-block; padding: 1px 9px; border-radius: 999px;
  font-size: 11px; border: 1px solid var(--line); color: var(--muted);
}
.chip.ok { color: var(--ok); border-color: var(--ok); }
.chip.warn { color: var(--warn); border-color: var(--warn); }
.chip.bad { color: var(--fail); border-color: var(--fail); }
td.ops { white-space: nowrap; }
td.ops button {
  margin-right: 6px; padding: 3px 10px; border-radius: 6px; border: 1px solid var(--line);
  background: transparent; color: var(--text); font: inherit; font-size: 12px; cursor: pointer;
}
td.ops button:hover { background: var(--bg); }
.card {
  background: var(--panel); border: 1px solid var(--line);
  border-radius: var(--radius); padding: 16px 18px; margin-top: 18px;
}
.card h3 { font-size: 13px; margin: 0 0 8px; color: var(--muted); font-weight: 500; }
table.gates { border: 0; margin: 10px 0 4px; }
.cols { display: grid; grid-template-columns: 1fr 1fr; gap: 20px; margin-top: 14px; }
ul.history { list-style: none; margin: 0; padding: 0; }
ul.history li {
  display: flex; justify-content: space-between; gap: 8px;
  border-bottom: 1px solid var(--line); padding: 4px 0; font-size: 12px;
}
ul.history li:last-child { border-bottom: 0; }
a.link { color: var(--info); text-decoration: none; }
.ok { color: var(--ok); }
.warn { color: var(--warn); }
.bad { color: var(--fail); }
@media (max-width: 720px) {
  .wrap { padding: 20px 14px 40px; }
  .cols { grid-template-columns: 1fr; }
}
</style>
</head>
<body>
<header class="top">
  <div class="brand">anti-crawl-kit <span class="tag">任务</span>
    <a class="headlink" href="/">配方</a>
    <a class="headlink" href="/wizard">建任务</a>
  </div>
  <div class="status" id="status">就绪</div>
</header>
<main class="wrap">
  <h1>任务</h1>
  <p class="desc">到点自动跑，跑完过四道门；坏了状态灯会变色。
    调度只在 ack-ui 或 ack-daemon 开着时生效，关掉窗口就停。</p>
  <div class="sched" id="sched"><span class="meta">读取调度状态…</span></div>
  <table>
    <thead>
      <tr><th>任务</th><th>状态</th><th>上次</th><th>条数</th><th>基线</th><th>下次</th><th></th></tr>
    </thead>
    <tbody id="rows"><tr><td colspan="7" class="meta">加载中…</td></tr></tbody>
  </table>
  <section id="detail"></section>
</main>
<script>
function $(id) { return document.getElementById(id); }

function esc(value) {
  return String(value == null ? '' : value)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

function setStatus(text, cls) {
  const el = $('status');
  el.textContent = text || '';
  el.className = 'status' + (cls ? ' ' + cls : '');
}

async function api(path, body) {
  const options = body === undefined ? {} : {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body)
  };
  const res = await fetch(path, options);
  const text = await res.text();
  let data;
  try { data = JSON.parse(text); } catch (e) { data = { error: text }; }
  if (!res.ok) throw new Error(data.error || ('HTTP ' + res.status));
  return data;
}

const HEALTH = {
  healthy: ['正常', 'ok'],
  warning: ['数据下降', 'warn'],
  degraded: ['可能失效', 'bad'],
  broken: ['连续失败', 'bad'],
  pending: ['未运行', ''],
  disabled: ['已停用', '']
};

function healthChip(health) {
  const item = HEALTH[health] || [health || '未知', ''];
  return '<span class="chip ' + item[1] + '">' + esc(item[0]) + '</span>';
}

function levelChip(level) {
  const map = {
    ok: ['通过', 'ok'], warn: ['提醒', 'warn'],
    fail: ['失败', 'bad'], skip: ['跳过', '']
  };
  const item = map[level] || [level || '—', ''];
  return '<span class="chip ' + item[1] + '">' + esc(item[0]) + '</span>';
}

function fmtTime(text) {
  if (!text) return '—';
  const value = String(text);
  if (/^\d{8}-\d{6}$/.test(value)) {
    return value.slice(4, 6) + '-' + value.slice(6, 8) + ' ' +
      value.slice(9, 11) + ':' + value.slice(11, 13);
  }
  return value.replace('T', ' ').slice(5, 16);
}

function scheduleText(schedule) {
  if (!schedule) return '—';
  const type = schedule.type || '';
  if (type === 'interval') return '每 ' + (schedule.every || '?');
  if (type === 'daily') return '每天 ' + (schedule.at || '?');
  if (type === 'weekly') return '每周第 ' + (schedule.weekday || 1) + ' 天 ' + (schedule.at || '?');
  if (type === 'cron') return 'cron ' + (schedule.cron || '?');
  return type || '—';
}

let rows = [];
let selected = '';

function renderSched(sched) {
  const next = (sched.next || []).map(function (item) {
    return esc(item.task_id) + ' · ' + esc(fmtTime(item.at));
  }).join('　');
  let html = '<span class="' + (sched.running ? 'ok' : 'warn') + '">' +
    (sched.running ? '调度中' : '调度未启动（--no-scheduler 或 ack-daemon 未开）') + '</span>' +
    '<span class="meta">每 ' + esc(Math.round(Number(sched.tick_seconds) || 0)) + 's 扫描</span>';
  if (next) html += '<span class="meta">接下来：' + next + '</span>';
  if (sched.errors && sched.errors.length) {
    html += '<span class="bad">' + sched.errors.map(esc).join('；') + '</span>';
  }
  $('sched').innerHTML = html;
}

function renderRows() {
  const body = $('rows');
  if (!rows.length) {
    body.innerHTML = '<tr><td colspan="7" class="meta">还没有任务。' +
      '把 YAML 放到 tasks/ 目录，或用 POST /api/tasks 创建。</td></tr>';
    return;
  }
  body.innerHTML = rows.map(function (row) {
    if (!row.id) {
      return '<tr><td colspan="7" class="bad">' + esc(row.error || row.title) + '</td></tr>';
    }
    const on = row.enabled !== false;
    return '<tr data-id="' + esc(row.id) + '"' + (row.id === selected ? ' class="sel"' : '') + '>' +
      '<td><strong>' + esc(row.title || row.id) + '</strong>' +
        '<div class="meta mono">' + esc(row.id) + ' · ' + esc(row.recipe) + '</div></td>' +
      '<td>' + healthChip(on ? row.health : 'disabled') + '</td>' +
      '<td class="mono">' + esc(fmtTime(row.last_run_at)) + '</td>' +
      '<td>' + esc(Number(row.last_count) || 0) + '</td>' +
      '<td>' + (row.baseline_count ? esc(Math.round(Number(row.baseline_count))) : '—') + '</td>' +
      '<td class="mono">' + esc(fmtTime(row.next_run_at)) + '</td>' +
      '<td class="ops">' +
        '<button data-act="run" data-id="' + esc(row.id) + '">运行</button>' +
        '<button data-act="toggle" data-id="' + esc(row.id) + '" data-enabled="' +
          (on ? 'false' : 'true') + '">' + (on ? '停用' : '启用') + '</button>' +
      '</td></tr>';
  }).join('');
}

async function loadDetail(id) {
  try {
    const detail = await api('/api/tasks/' + encodeURIComponent(id) + '/state');
    const task = detail.task || {};
    const state = detail.state || {};
    const gates = (state.last_gates || []).map(function (gate) {
      return '<tr><td class="mono">' + esc(gate.gate) + '</td><td>' + esc(gate.name) + '</td>' +
        '<td>' + levelChip(gate.level) + '</td><td>' + esc(gate.detail) + '</td></tr>';
    }).join('');
    const recent = (detail.recent || []).map(function (item) {
      return '<li><a class="link" href="' + esc(item.url) + '" target="_blank" rel="noopener">' +
        esc(fmtTime(item.at)) + '</a><span class="meta">' + esc(Number(item.count) || 0) +
        ' 条 · ' + esc(item.status) + '</span></li>';
    }).join('');
    const exports = (state.last_exports || []).map(function (item) {
      return '<li><span>' + esc(item.format) + '</span><span class="meta">' +
        (item.ok ? '<span class="ok">OK</span>' : '<span class="bad">失败</span>') +
        ' ' + esc(item.detail) + '</span></li>';
    }).join('');
    $('detail').innerHTML = '<div class="card">' +
      '<h3>任务详情</h3>' +
      '<div class="meta">配方 <span class="mono">' + esc(task.recipe) + '</span> · 节奏 ' +
        esc(scheduleText(task.schedule)) + ' · 告警 ' +
        esc((task.alerts && task.alerts.channels || []).join(' / ') || 'console') +
        ' · <a class="link" href="/diff?task=' + encodeURIComponent(id) +
        '">字段级对比</a></div>' +
      (state.last_error ? '<p class="bad">判定原因：' + esc(state.last_error) + '</p>' : '') +
      '<table class="gates"><thead><tr><th>门</th><th>名称</th><th>结果</th><th>说明</th></tr></thead>' +
      '<tbody>' + (gates || '<tr><td colspan="4" class="meta">还没有运行记录</td></tr>') +
      '</tbody></table>' +
      '<div class="cols"><div><h3>最近运行</h3><ul class="history">' +
        (recent || '<li class="meta">暂无</li>') +
      '</ul></div><div><h3>数据出口</h3><ul class="history">' +
        (exports || '<li class="meta">未配置 outputs</li>') +
      '</ul></div></div></div>';
    selected = id;
    renderRows();
  } catch (e) {
    setStatus(e.message, 'bad');
  }
}

async function load() {
  try {
    const results = await Promise.all([api('/api/tasks'), api('/api/scheduler')]);
    rows = results[0] || [];
    renderSched(results[1] || {});
    renderRows();
    if (selected) await loadDetail(selected);
    setStatus('已刷新 ' + new Date().toLocaleTimeString(), '');
  } catch (e) {
    setStatus(e.message, 'bad');
  }
}

async function act(action, id, enabled) {
  setStatus(action === 'run' ? '已提交运行…' : '正在更新…', 'busy');
  try {
    if (action === 'run') {
      const data = await api('/api/tasks/' + encodeURIComponent(id) + '/run', {});
      setStatus('已启动作业 ' + data.job_id + '，稍后自动刷新', 'busy');
      setTimeout(load, 1500);
    } else {
      await api('/api/tasks/' + encodeURIComponent(id) + '/enable', { enabled: enabled });
      await load();
      setStatus(enabled ? '已启用' : '已停用', 'ok');
    }
  } catch (e) {
    setStatus(e.message, 'bad');
  }
}

$('rows').addEventListener('click', function (event) {
  const button = event.target.closest('button[data-act]');
  if (button) {
    event.stopPropagation();
    act(button.dataset.act, button.dataset.id, button.dataset.enabled === 'true');
    return;
  }
  const row = event.target.closest('tr[data-id]');
  if (row) { selected = row.dataset.id; renderRows(); loadDetail(selected); }
});

load();
setInterval(load, 10000);
</script>
</body>
</html>
"""


DIFF_HTML = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>ack-ui · 字段级对比</title>
<style>
:root {
  --bg: #f5f6f8; --panel: #fff; --text: #1f2328; --muted: #656d76;
  --line: #e3e6ea; --ok: #1a7f37; --warn: #9a6700; --fail: #cf222e;
  --info: #0969da; --radius: 10px;
}
@media (prefers-color-scheme: dark) {
  :root {
    --bg: #0f1216; --panel: #171b21; --text: #e6edf3; --muted: #9aa4b2;
    --line: #2a313a; --ok: #4ac26b; --warn: #d29922; --fail: #ff7b72;
    --info: #6cb6ff;
  }
}
* { box-sizing: border-box; }
body {
  margin: 0; background: var(--bg); color: var(--text);
  font: 14px/1.6 -apple-system, BlinkMacSystemFont, "Segoe UI", "Noto Sans SC",
        "PingFang SC", "Microsoft YaHei", sans-serif;
}
.top {
  display: flex; align-items: center; justify-content: space-between;
  padding: 14px 22px; border-bottom: 1px solid var(--line); background: var(--panel);
}
.brand { font-weight: 650; letter-spacing: 0.01em; }
.tag {
  font-family: ui-monospace, Consolas, monospace; font-size: 11px;
  color: var(--muted); border: 1px solid var(--line); border-radius: 999px;
  padding: 1px 8px; margin-left: 6px;
}
.headlink { margin-left: 12px; font-size: 12px; color: var(--info); text-decoration: none; }
.status { font-size: 12px; color: var(--muted); }
.status.busy { color: var(--warn); }
.status.ok { color: var(--ok); }
.status.bad { color: var(--fail); }
.wrap { max-width: 1120px; margin: 0 auto; padding: 26px 24px 60px; }
h1 { font-size: 22px; margin: 0 0 6px; font-weight: 650; }
.desc { color: var(--muted); margin: 0 0 16px; }
.toolbar {
  display: flex; gap: 12px; flex-wrap: wrap; align-items: center;
  padding: 10px 12px; border: 1px solid var(--line); border-radius: 8px;
  background: var(--panel); font-size: 12px; margin-bottom: 14px;
}
.toolbar label { display: flex; gap: 6px; align-items: center; color: var(--muted); }
.toolbar select, .toolbar input {
  padding: 5px 8px; border: 1px solid var(--line); border-radius: 6px;
  background: var(--bg); color: var(--text); font: inherit; font-size: 12px;
}
.toolbar button {
  padding: 5px 14px; border-radius: 6px; border: 1px solid var(--text);
  background: var(--text); color: var(--bg); font: inherit; font-weight: 600;
  cursor: pointer;
}
.range { color: var(--muted); font-size: 12px; margin-bottom: 12px; }
.summary { display: grid; grid-template-columns: repeat(3, 1fr); gap: 12px; margin-bottom: 16px; }
.summary .card { margin: 0; }
.num { font-size: 26px; font-weight: 650; line-height: 1.2; }
.num.added { color: var(--info); }
.num.removed { color: var(--fail); }
.num.changed { color: var(--warn); }
.card {
  background: var(--panel); border: 1px solid var(--line);
  border-radius: var(--radius); padding: 16px 18px; margin-bottom: 14px;
}
.card h3 { font-size: 13px; margin: 0 0 8px; color: var(--muted); font-weight: 500; }
table { width: 100%; border-collapse: collapse; border: 1px solid var(--line); }
th, td { text-align: left; padding: 7px 9px; border-bottom: 1px solid var(--line); font-size: 12px; vertical-align: top; }
th { color: var(--muted); font-weight: 500; }
.mono { font-family: ui-monospace, Consolas, monospace; }
.before { color: var(--muted); text-decoration: line-through; }
.after { color: var(--ok); }
.meta { color: var(--muted); font-size: 11px; font-weight: 400; }
.scroll { overflow-x: auto; }
.empty { text-align: center; color: var(--muted); padding: 40px 0; }
@media (max-width: 720px) {
  .wrap { padding: 20px 14px 40px; }
  .summary { grid-template-columns: 1fr; }
}
</style>
</head>
<body>
<header class="top">
  <div class="brand">anti-crawl-kit <span class="tag">数据对比</span>
    <a class="headlink" href="/">配方</a>
    <a class="headlink" href="/tasks">任务</a>
    <a class="headlink" href="/wizard">建任务</a>
  </div>
  <div class="status" id="status">就绪</div>
</header>
<main class="wrap">
  <h1>字段级对比</h1>
  <p class="desc">同一个任务两次抓取之间：哪些记录新增、删除、哪些字段变了。
    主键默认取任务的 outputs.key；没有主键时按记录序号对齐。</p>

  <div class="toolbar">
    <label>任务 <select id="task"></select></label>
    <label>之前 <select id="before"></select></label>
    <label>之后 <select id="after"></select></label>
    <label>主键 <input id="key" size="8" placeholder="id"></label>
    <button id="go">对比</button>
  </div>
  <div class="range" id="range"></div>
  <div class="summary" id="summary"></div>

  <section class="card" id="changed-box" hidden>
    <h3>字段变化 <span class="meta" id="changed-count"></span></h3>
    <div class="scroll"><table id="changed"></table></div>
  </section>
  <section class="card" id="added-box" hidden>
    <h3>新增记录 <span class="meta" id="added-count"></span></h3>
    <div class="scroll"><table id="added"></table></div>
  </section>
  <section class="card" id="removed-box" hidden>
    <h3>删除记录 <span class="meta" id="removed-count"></span></h3>
    <div class="scroll"><table id="removed"></table></div>
  </section>
  <div class="empty" id="empty" hidden>两次运行没有差异</div>
</main>
<script>
function $(id) { return document.getElementById(id); }

function esc(value) {
  return String(value == null ? '' : value)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

function setStatus(text, cls) {
  const el = $('status');
  el.textContent = text || '';
  el.className = 'status' + (cls ? ' ' + cls : '');
}

async function api(path) {
  const res = await fetch(path);
  const text = await res.text();
  let data;
  try { data = JSON.parse(text); } catch (e) { data = { error: text }; }
  if (!res.ok) throw new Error(data.error || ('HTTP ' + res.status));
  return data;
}

function cell(value) {
  if (value == null) return '';
  if (typeof value === 'object') return JSON.stringify(value);
  return String(value);
}

function fmtStem(stem) {
  const text = String(stem || '');
  if (/^\d{8}-\d{6}$/.test(text)) {
    return text.slice(4, 6) + '-' + text.slice(6, 8) + ' ' +
      text.slice(9, 11) + ':' + text.slice(11, 13);
  }
  return text;
}

let currentTask = '';
let current = null;

function columnsOf(rows) {
  const columns = [];
  (rows || []).forEach(function (row) {
    Object.keys(row || {}).forEach(function (name) {
      if (columns.indexOf(name) < 0) columns.push(name);
    });
  });
  return columns.slice(0, 12);
}

function summaryCard(label, value, cls) {
  return '<div class="card"><h3>' + esc(label) + '</h3><div class="num ' + cls +
    '">' + esc(Number(value) || 0) + '</div></div>';
}

function renderChanged(rows) {
  const box = $('changed-box');
  box.hidden = !rows.length;
  $('changed-count').textContent = rows.length ? '（前 ' + rows.length + ' 条记录）' : '';
  if (!rows.length) { $('changed').innerHTML = ''; return; }
  const body = [];
  rows.forEach(function (item) {
    const fields = item.fields || {};
    Object.keys(fields).forEach(function (name) {
      const change = fields[name] || {};
      body.push('<tr><td class="mono">' + esc(item.key) + '</td>' +
        '<td>' + esc(name) + '</td>' +
        '<td class="before">' + esc(cell(change.before)) + '</td>' +
        '<td class="after">' + esc(cell(change.after)) + '</td></tr>');
    });
  });
  $('changed').innerHTML =
    '<thead><tr><th>记录</th><th>字段</th><th>之前</th><th>之后</th></tr></thead>' +
    '<tbody>' + body.join('') + '</tbody>';
}

function renderRecords(prefix, rows) {
  const box = $(prefix + '-box');
  box.hidden = !rows.length;
  $(prefix + '-count').textContent = rows.length ? '（前 ' + rows.length + ' 条）' : '';
  if (!rows.length) { $(prefix).innerHTML = ''; return; }
  const columns = columnsOf(rows);
  const head = columns.map(function (name) { return '<th>' + esc(name) + '</th>'; }).join('');
  const body = rows.map(function (row) {
    return '<tr>' + columns.map(function (name) {
      return '<td>' + esc(cell((row || {})[name])) + '</td>';
    }).join('') + '</tr>';
  }).join('');
  $(prefix).innerHTML = '<thead><tr>' + head + '</tr></thead><tbody>' + body + '</tbody>';
}

function render(data) {
  current = data;
  $('range').textContent = '对比 ' + fmtStem(data.before.stem) + '（' +
    data.before.count + ' 条） → ' + fmtStem(data.after.stem) + '（' +
    data.after.count + ' 条），主键 ' + data.key;
  $('summary').innerHTML =
    summaryCard('新增', data.added, 'added') +
    summaryCard('删除', data.removed, 'removed') +
    summaryCard('字段变化', data.changed, 'changed');
  renderChanged((data.items && data.items.changed) || []);
  renderRecords('added', (data.items && data.items.added) || []);
  renderRecords('removed', (data.items && data.items.removed) || []);
  $('empty').hidden = !!(data.added || data.removed || data.changed);
}

function renderEmpty(message) {
  $('range').textContent = message || '';
  $('summary').innerHTML = '';
  ['changed-box', 'added-box', 'removed-box'].forEach(function (id) { $(id).hidden = true; });
  $('empty').hidden = true;
}

function fillRuns(data, keepBefore, keepAfter) {
  const options = (data.runs || []).map(function (run) {
    return '<option value="' + esc(run.stem) + '">' + esc(fmtStem(run.stem)) +
      ' · ' + esc(Number(run.count) || 0) + ' 条</option>';
  }).join('');
  $('before').innerHTML = options;
  $('after').innerHTML = options;
  $('before').value = keepBefore || data.before.stem;
  $('after').value = keepAfter || data.after.stem;
  $('key').value = data.key || 'id';
}

async function loadTasks() {
  const rows = await api('/api/tasks');
  const valid = (rows || []).filter(function (row) { return row.id; });
  $('task').innerHTML = valid.length
    ? valid.map(function (row) {
        return '<option value="' + esc(row.id) + '">' + esc(row.title || row.id) + '</option>';
      }).join('')
    : '<option value="">（还没有任务）</option>';
  const known = valid.some(function (row) { return row.id === currentTask; });
  if (!known) currentTask = $('task').value || '';
  $('task').value = currentTask;
}

async function refresh() {
  if (!currentTask) {
    renderEmpty('还没有任务，先去任务页建一个');
    setStatus('没有可对比的任务', 'warn');
    return;
  }
  const params = new URLSearchParams();
  const before = $('before').value;
  const after = $('after').value;
  const key = $('key').value.trim();
  if (before) params.set('before', before);
  if (after) params.set('after', after);
  if (key) params.set('key', key);
  setStatus('对比中…', 'busy');
  try {
    const data = await api('/api/tasks/' + encodeURIComponent(currentTask) +
      '/diff?' + params.toString());
    fillRuns(data, before, after);
    render(data);
    setStatus('已对比 ' + fmtStem(data.before.stem) + ' → ' + fmtStem(data.after.stem), 'ok');
  } catch (e) {
    renderEmpty(e.message);
    setStatus(e.message, 'bad');
  }
}

function selectTask(taskId) {
  currentTask = taskId;
  const params = new URLSearchParams(location.search);
  if (taskId) params.set('task', taskId); else params.delete('task');
  history.replaceState(null, '', location.pathname + (params.toString() ? '?' + params.toString() : ''));
  $('before').innerHTML = '';
  $('after').innerHTML = '';
  refresh();
}

$('task').addEventListener('change', function () { selectTask($('task').value); });
$('before').addEventListener('change', refresh);
$('after').addEventListener('change', refresh);
$('go').addEventListener('click', refresh);
$('key').addEventListener('keydown', function (event) {
  if (event.key === 'Enter') refresh();
});

(async function init() {
  currentTask = new URLSearchParams(location.search).get('task') || '';
  try {
    await loadTasks();
    if (currentTask) {
      await refresh();
    } else {
      renderEmpty('还没有任务，先去任务页建一个');
    }
  } catch (e) {
    setStatus(e.message, 'bad');
  }
})();
</script>
</body>
</html>
"""
