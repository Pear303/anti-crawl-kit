"""向导点选的前端资源：注入目标页的覆盖层脚本 + 共用提取脚本。

为什么放在单独模块
------------------
这些是长字符串，塞进 ``pick.py`` 会把业务逻辑冲淡；而 ``recipe.py`` 的
``browser_extract`` 步骤也要用同一份提取脚本，放在这里两边都能导入。

设计要点
--------
- **幂等**：重复注入直接返回，不叠加事件监听（页面导航后需要重新注入）。
- **capture 阶段拦截 click**：否则 ``<a>`` 会跳走、按钮会触发业务逻辑，
  用户点一下页面就跑了。
- **高亮用 outline**：不改变元素尺寸和布局，避免撑破站点样式。
- **选择器在浏览器里生成**：能直接 ``querySelectorAll`` 实测命中数，
  比在 Python 侧猜可靠。
- **主世界执行**：调用方必须传 ``isolated_context=False``，否则
  ``window.__ACK_PICK`` 落在隔离世界，导航后读不到。
"""

from __future__ import annotations

# 注入一次即可；后续用 SET_MODE_JS 切模式。
OVERLAY_JS = r"""() => {
  if (window.__ACK_PICK) return 'exists';

  var HL = '__ack_hl';
  var state = {
    mode: 'off',
    selection: null,
    itemSelector: '',
    version: 1
  };
  window.__ACK_PICK = state;
  var lastHl = null;

  // 改版后会变的 class：构建工具 hash、状态类、栅格类、纯数字开头。
  function unstable(name) {
    return (
      /^(css|sc|jsx|svelte|emotion)-[a-z0-9]{5,}$/.test(name) ||
      /^(active|selected|hover|focus|open|show|current|disabled|checked)$/.test(name) ||
      /^(col|offset|order|row)-/.test(name) ||
      /^\d/.test(name) ||
      /[0-9a-f]{8,}/.test(name)
    );
  }

  function classesOf(el) {
    var out = [];
    var list = el.classList ? Array.from(el.classList) : [];
    for (var i = 0; i < list.length; i++) {
      var c = list[i];
      if (c && !unstable(c)) out.push(c);
    }
    return out;
  }

  function describe(el) {
    var tag = el.tagName ? el.tagName.toLowerCase() : 'div';
    var cls = classesOf(el);
    if (cls.length) return tag + '.' + cls.slice(0, 2).join('.');
    return tag;
  }

  function countIn(sel, root) {
    try {
      return (root || document).querySelectorAll(sel).length;
    } catch (e) {
      return -1;
    }
  }

  function scoreOf(sel, n) {
    var s = 0;
    if (n >= 2) s += 0.5;
    if (n >= 3 && n <= 500) s += 0.15;
    if (sel.charAt(0) === '#') s += 0.2;
    if (sel.indexOf('[data-') >= 0) s += 0.15;
    s += Math.max(0, 1 - sel.length / 80) * 0.25;
    return Math.round(s * 1000) / 1000;
  }

  // 列表项候选：从「最短且能命中多个」的选择器里挑。
  function globalCandidates(el) {
    var tag = el.tagName.toLowerCase();
    var raw = [];
    var id = el.id || '';
    if (/^[A-Za-z][\w-]{0,40}$/.test(id) && !/[0-9a-f]{8,}/.test(id)) {
      raw.push('#' + id);
    }
    var attrs = ['data-testid', 'data-role', 'data-type', 'data-name'];
    for (var i = 0; i < attrs.length; i++) {
      var v = el.getAttribute(attrs[i]);
      if (v && v.length <= 40) raw.push(tag + '[' + attrs[i] + '="' + v + '"]');
    }
    var cls = classesOf(el);
    if (cls.length) {
      raw.push(tag + '.' + cls.join('.'));
      for (var j = 0; j < cls.length; j++) raw.push('.' + cls[j]);
    }
    var parent = el.parentElement;
    if (parent) {
      var pcls = classesOf(parent);
      if (pcls.length) {
        raw.push(parent.tagName.toLowerCase() + '.' + pcls[0] + ' > ' + tag);
      }
      raw.push(parent.tagName.toLowerCase() + ' > ' + tag);
    }
    raw.push(tag);

    var seen = {};
    var rows = [];
    for (var k = 0; k < raw.length; k++) {
      var sel = raw[k];
      if (seen[sel]) continue;
      seen[sel] = 1;
      var n = countIn(sel);
      if (n < 1) continue;
      rows.push({ selector: sel, count: n, score: scoreOf(sel, n) });
    }
    rows.sort(function (a, b) { return b.score - a.score; });
    return rows.slice(0, 8);
  }

  // 字段选择器：相对 item 往上走，取第一个在 item 内唯一命中自己的路径。
  function relPath(el, rootSel) {
    var parts = [];
    var node = el;
    var guard = 0;
    while (node && node.nodeType === 1 && guard++ < 10) {
      parts.unshift(describe(node));
      var cand = parts.join(' > ');
      var root = rootSel ? document.querySelector(rootSel) : document;
      if (root) {
        var hits = [];
        try {
          hits = Array.from(root.querySelectorAll(cand));
        } catch (e) {
          hits = [];
        }
        if (hits.length === 1 && hits[0] === el) {
          return { selector: cand, unique: true };
        }
      }
      if (rootSel && node.matches && node.matches(rootSel)) break;
      node = node.parentElement;
    }
    return { selector: parts.join(' > ') || describe(el), unique: false };
  }

  function pick(el) {
    var base = {
      tag: el.tagName ? el.tagName.toLowerCase() : '',
      text: (el.innerText || '').trim().replace(/\s+/g, ' ').slice(0, 120),
      id: el.id || '',
      classes: classesOf(el),
      href: el.getAttribute ? (el.getAttribute('href') || '') : '',
      at: Date.now()
    };
    if (state.mode === 'item') {
      var cands = globalCandidates(el);
      base.mode = 'item';
      base.selector = cands.length ? cands[0].selector : describe(el);
      base.candidates = cands;
      return base;
    }
    var rel = relPath(el, state.itemSelector);
    var root = state.itemSelector ? document.querySelector(state.itemSelector) : document;
    var hitsInItem = 0;
    if (root) {
      try {
        hitsInItem = root.querySelectorAll(rel.selector).length;
      } catch (e) {
        hitsInItem = 0;
      }
    }
    base.mode = 'field';
    base.selector = rel.selector;
    base.unique = rel.unique;
    base.hits_in_item = hitsInItem;
    base.candidates = [{ selector: rel.selector, count: hitsInItem, score: rel.unique ? 1 : 0.5 }];
    return base;
  }

  function clearHl() {
    if (lastHl && lastHl.classList) lastHl.classList.remove(HL);
    lastHl = null;
  }

  function setHl(el) {
    if (!el || el === lastHl) return;
    clearHl();
    if (el === document.body || el === document.documentElement) return;
    if (el.classList) {
      el.classList.add(HL);
      lastHl = el;
    }
  }

  var style = document.createElement('style');
  style.textContent =
    '.__ack_hl{outline:2px solid #2979ff !important;outline-offset:-2px !important;' +
    'background:rgba(41,121,255,.12) !important;cursor:crosshair !important;}';
  (document.head || document.documentElement).appendChild(style);

  document.addEventListener('mousemove', function (e) {
    if (state.mode === 'off') return;
    setHl(document.elementFromPoint(e.clientX, e.clientY));
  }, true);

  document.addEventListener('click', function (e) {
    if (state.mode === 'off') return;
    // 必须拦在 capture 阶段：否则链接会跳转，页面直接跑掉。
    e.preventDefault();
    e.stopPropagation();
    e.stopImmediatePropagation();
    var el = e.target;
    if (!el || el.nodeType !== 1) return;
    state.selection = pick(el);
  }, true);

  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape') {
      state.mode = 'off';
      state.selection = null;
      clearHl();
    }
  }, true);

  return 'injected';
}"""


# 读取当前状态；页面导航后 overlay 丢了会返回 null，由调用方重新注入。
STATE_JS = r"""() => {
  var s = window.__ACK_PICK;
  if (!s) return null;
  return { mode: s.mode, selection: s.selection, itemSelector: s.itemSelector };
}"""


# 切换模式。itemSelector 只在进入 field 模式时传。
SET_MODE_JS = r"""(arg) => {
  var s = window.__ACK_PICK;
  if (!s) return 'missing';
  s.mode = arg.mode;
  if (arg.itemSelector !== undefined) s.itemSelector = arg.itemSelector;
  if (arg.mode === 'off') s.selection = null;
  return 'ok';
}"""


# 统计选择器命中数；root 为空则在整个文档里数。
COUNT_JS = r"""(arg) => {
  var root = arg.root ? document.querySelector(arg.root) : document;
  if (!root) return 0;
  try {
    return root.querySelectorAll(arg.selector).length;
  } catch (e) {
    return -1;
  }
}"""


# 提取脚本：browser_extract 步骤和向导预览共用同一份，避免两套取值逻辑。
EXTRACT_JS = r"""(arg) => {
  var itemSel = arg.item;
  var fields = arg.fields || {};
  var limit = arg.limit || 0;
  var nodes = [];
  try {
    nodes = Array.from(document.querySelectorAll(itemSel));
  } catch (e) {
    return { count: 0, total: 0, items: [], error: 'invalid selector' };
  }
  var total = nodes.length;
  var picked = limit > 0 ? nodes.slice(0, limit) : nodes;

  function read(el, spec) {
    if (!el) return '';
    var type = spec.type || 'text';
    if (type === 'attr') return el.getAttribute(spec.attr || 'href') || '';
    if (type === 'html') return el.innerHTML || '';
    var text = el.innerText || el.textContent || '';
    return String(text).trim();
  }

  var items = picked.map(function (node) {
    var row = {};
    for (var name in fields) {
      if (!Object.prototype.hasOwnProperty.call(fields, name)) continue;
      var spec = fields[name] || {};
      var sel = spec.selector || '';
      var found = [];
      try {
        found = sel ? Array.from(node.querySelectorAll(sel)) : [node];
      } catch (e) {
        found = [];
      }
      if (spec.multiple) {
        row[name] = found.map(function (el) { return read(el, spec); });
      } else {
        row[name] = found.length ? read(found[0], spec) : '';
      }
    }
    return row;
  });

  return { count: items.length, total: total, items: items };
}"""


__all__ = [
    "COUNT_JS",
    "EXTRACT_JS",
    "OVERLAY_JS",
    "SET_MODE_JS",
    "STATE_JS",
]
