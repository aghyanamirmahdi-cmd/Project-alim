/* ابزارهای مشترک Mini App آزمون و پنل مدیریت */
(function () {
  const tg = window.Telegram && window.Telegram.WebApp;
  const FA_DIGITS = '۰۱۲۳۴۵۶۷۸۹';
  const F1 = {
    tg,
    initData: tg && tg.initData ? tg.initData : '',
    base: (document.getElementById('app').dataset.base || '/exam').replace(/\/+$/, ''),
    token: '',
    fa(v) { return String(v ?? '').replace(/\d/g, (d) => FA_DIGITS[d]); },
    num(v, digits = 0) {
      const n = Number(v || 0);
      return F1.fa(n.toLocaleString('en-US', { maximumFractionDigits: digits }));
    },
    esc(s) {
      return String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
    },
    async api(path, opts = {}) {
      const headers = Object.assign({}, opts.headers || {});
      if (F1.token) headers.Authorization = 'Bearer ' + F1.token;
      let body = opts.body;
      if (body && !(body instanceof FormData)) { headers['Content-Type'] = 'application/json'; body = JSON.stringify(body); }
      let res;
      try {
        res = await fetch(F1.base + path, { method: opts.method || (body ? 'POST' : 'GET'), headers, body });
      } catch (e) {
        throw new Error('اتصال به سرور برقرار نشد. اینترنت را بررسی کنید.');
      }
      let data = {};
      try { data = await res.json(); } catch (e) { /* پاسخ غیر JSON */ }
      if (!res.ok || data.ok === false) {
        const err = new Error(data.error || ('خطای سرور (' + res.status + ')'));
        err.status = res.status;
        throw err;
      }
      return data;
    },
    toast(msg, ms = 2600) {
      const el = document.getElementById('toast');
      el.textContent = msg;
      el.classList.add('show');
      clearTimeout(F1._tt);
      F1._tt = setTimeout(() => el.classList.remove('show'), ms);
    },
    math(root) {
      if (!root || !window.renderMathInElement) return;
      try {
        window.renderMathInElement(root, {
          delimiters: [{ left: '$$', right: '$$', display: true }, { left: '$', right: '$', display: false }],
          throwOnError: false,
        });
      } catch (e) { /* متن خام می‌ماند */ }
    },
    haptic(kind) {
      try {
        if (!tg || !tg.HapticFeedback) return;
        if (kind === 'ok' || kind === 'error' || kind === 'warning') tg.HapticFeedback.notificationOccurred(kind === 'ok' ? 'success' : kind);
        else tg.HapticFeedback.selectionChanged();
      } catch (e) { /* نسخهٔ قدیمی تلگرام */ }
    },
    store: {
      get(k) { try { return localStorage.getItem('f1exam:' + k); } catch (e) { return null; } },
      set(k, v) { try { localStorage.setItem('f1exam:' + k, v); } catch (e) { /* حالت خصوصی */ } },
      del(k) { try { localStorage.removeItem('f1exam:' + k); } catch (e) { /* */ } },
    },
    duration(sec) {
      sec = Math.max(0, Math.round(sec));
      const m = Math.floor(sec / 60), s = sec % 60;
      return F1.fa(m) + ' دقیقه' + (s ? ' و ' + F1.fa(s) + ' ثانیه' : '');
    },
    date(ts) {
      try { return F1.fa(new Date(ts * 1000).toLocaleDateString('fa-IR', { month: 'long', day: 'numeric', hour: '2-digit', minute: '2-digit' })); }
      catch (e) { return ''; }
    },
  };
  // تم: از تلگرام، وگرنه از سیستم
  const scheme = tg && tg.colorScheme ? tg.colorScheme : (matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light');
  document.documentElement.dataset.theme = scheme;
  if (tg) {
    try {
      tg.ready(); tg.expand();
      if (tg.setHeaderColor) tg.setHeaderColor(scheme === 'dark' ? '#141414' : '#ffffff');
      tg.onEvent && tg.onEvent('themeChanged', () => { document.documentElement.dataset.theme = tg.colorScheme; });
    } catch (e) { /* */ }
  }
  window.F1 = F1;
})();
