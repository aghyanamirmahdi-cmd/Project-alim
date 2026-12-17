/* پنل مدیریت آزمون آنلاین FormulaOne */
(function () {
  const F = window.F1, $app = document.getElementById('app');
  const S = { view: 'boot', tab: 'dash', meta: null, facets: null, stats: null, qs: null, qf: {}, page: 0,
    edit: null, exams: null, importResult: null, name: '' };
  const FIELDS = [['subject', 'درس'], ['topic', 'مبحث'], ['source', 'منبع'], ['grade', 'پایه'], ['field', 'رشته'], ['difficulty', 'سطح'], ['year', 'سال']];

  async function boot() {
    const link = new URLSearchParams(location.hash.slice(1)).get('link');
    let body = null;
    if (F.initData) body = { initData: F.initData };
    else if (link) body = { link };
    else if (F.store.get('admin')) { F.token = F.store.get('admin'); return enter(); }
    if (!body) { S.view = 'login'; return render(); }
    try { await login(body); } catch (e) { S.view = 'login'; S.error = e.message; render(); }
  }
  async function login(body) {
    const d = await F.api('/admin/api/login', { body });
    F.token = d.token; S.name = d.name; F.store.set('admin', d.token);
    if (location.hash) history.replaceState(null, '', location.pathname);
    await enter();
  }
  async function enter() {
    try {
      const m = await F.api('/api/meta');
      S.meta = m.taxonomy; S.facets = m.facets;
      S.view = 'main'; render(); loadTab();
    } catch (e) { F.store.del('admin'); S.view = 'login'; S.error = e.message; render(); }
  }
  function loadTab() {
    if (S.tab === 'dash') loadStats();
    if (S.tab === 'questions') loadQuestions();
    if (S.tab === 'exams') loadExams();
  }
  async function guard(fn) {
    try { return await fn(); } catch (e) {
      if (e.status === 403) { F.store.del('admin'); S.view = 'login'; S.error = 'نشست مدیریت منقضی شد؛ دوباره وارد شوید.'; render(); }
      else F.toast(e.message);
    }
  }
  async function loadStats() { await guard(async () => { S.stats = await F.api('/admin/api/stats'); render(); }); }
  async function loadQuestions() {
    await guard(async () => {
      const p = new URLSearchParams();
      Object.entries(S.qf).forEach(([k, v]) => { if (v) p.append(k, v); });
      p.set('page', S.page);
      S.qs = await F.api('/admin/api/questions?' + p.toString()); render();
    });
  }
  async function loadExams() { await guard(async () => { S.exams = (await F.api('/admin/api/exams')).items; render(); }); }
  async function refreshMeta() { const m = await F.api('/api/meta'); S.facets = m.facets; }

  function render() {
    $app.innerHTML = S.view === 'boot' ? '<div class="boot"><div class="spinner"></div></div>' : S.view === 'login' ? vLogin() : vMain();
    F.math($app);
  }
  function vLogin() {
    const pw = $app.dataset.password === '1';
    return `<div class="top"><span class="brand-mini">F1</span><h1>مدیریت آزمون‌ها</h1></div>
      ${S.error ? `<p class="err">${F.esc(S.error)}</p>` : ''}
      <div class="card"><p>پنل را از ربات باز کنید: در پنل ادمین ربات، دکمهٔ «مدیریت آزمون‌ها 📝» را بزنید.</p>
      ${pw ? `<form data-form="pw" class="row"><input class="input" type="password" name="password" placeholder="رمز مدیریت وب" style="flex:1" autocomplete="current-password"><button class="btn">ورود</button></form>` : ''}</div>`;
  }
  function vMain() {
    const tabs = [['dash', 'داشبورد'], ['questions', 'بانک سؤال'], ['add', 'افزودن و درون‌ریزی'], ['exams', 'آزمون‌های آماده']];
    const body = { dash: vDash, questions: vQuestions, add: vAdd, exams: vExams }[S.tab]();
    return `<div class="top"><span class="brand-mini">F1</span><h1>مدیریت آزمون‌ها</h1><span class="who">${F.esc(S.name)}
      <button class="muted" data-act="logout" style="text-decoration:underline;margin-inline-start:8px">خروج</button></span></div>
      <div class="tabs">${tabs.map(([k, l]) => `<button aria-selected="${S.tab === k}" data-act="tab" data-v="${k}">${l}</button>`).join('')}</div>${body}`;
  }
  function bars(items) {
    if (!items || !items.length) return '<div class="empty">هنوز داده‌ای نیست.</div>';
    return `<div class="bars">${items.map((b) => {
      const p = Math.max(0, Math.min(100, b.percent));
      const color = p >= 70 ? 'var(--ok)' : p >= 40 ? 'var(--gold)' : 'var(--bad)';
      return `<div class="barrow"><span class="lbl">${F.esc(b.label)}</span><span class="pct">${F.num(b.percent, 1)}٪</span>
        <span class="track"><i style="width:${Math.max(2, p)}%;background:${color}"></i></span><span class="sub">${F.num(b.total)} پاسخ</span></div>`;
    }).join('')}</div>`;
  }
  function vDash() {
    const d = S.stats;
    if (!d) return '<div class="boot" style="min-height:30vh"><div class="spinner"></div></div>';
    const s = d.stats;
    return `<div class="stats">
        <div class="card"><b>${F.num(s.active_questions)}</b><span>سؤال فعال از ${F.num(s.questions)}</span></div>
        <div class="card"><b>${F.num(s.attempts)}</b><span>آزمون تحویل‌شده</span></div>
        <div class="card"><b>${F.num(s.users)}</b><span>شرکت‌کننده</span></div>
        <div class="card"><b>${F.num(s.attempts_24h)}</b><span>آزمون در ۲۴ ساعت گذشته</span></div>
        <div class="card"><b>${F.num(s.exams)}</b><span>آزمون آمادهٔ فعال</span></div></div>
      <div class="row" style="margin:14px 0"><button class="btn small ghost" data-act="dl" data-v="/admin/export/attempts.csv" data-n="exam_attempts.csv">خروجی اکسل نتایج</button>
        <button class="btn small ghost" data-act="dl" data-v="/admin/export/questions.csv" data-n="exam_questions.csv">خروجی بانک سؤال</button></div>
      <div class="cols"><div><div class="sec">ضعیف‌ترین مباحث (همهٔ شرکت‌کننده‌ها)</div>${bars(d.topics.slice(0, 12))}</div>
        <div><div class="sec">عملکرد به تفکیک منبع</div>${bars(d.sources)}</div></div>
      <div class="sec">سخت‌ترین سؤال‌ها</div>${d.hardest.length ? `<table class="t"><tr><th>سؤال</th><th>درس / مبحث</th><th>درصد پاسخ درست</th></tr>
        ${d.hardest.map((h) => `<tr><td>${F.esc(h.text)}</td><td>${F.esc(h.subject)} · ${F.esc(h.topic)}</td><td>${F.num(h.correct_rate)}٪ از ${F.num(h.attempts)}</td></tr>`).join('')}</table>` : '<div class="empty">برای این بخش، هر سؤال باید دست‌کم ۳ بار پاسخ داده شده باشد.</div>'}
      <div class="sec">آخرین آزمون‌ها</div>${d.recent.length ? `<table class="t"><tr><th>نام</th><th>آزمون</th><th>درصد</th><th>زمان</th></tr>
        ${d.recent.map((r) => `<tr><td>${F.esc(r.name)}${r.telegram ? ' ✈︎' : ''}</td><td>${F.esc(r.title)}</td><td>${F.num(r.percent, 1)}٪</td><td class="muted">${F.date(r.submitted_at)}</td></tr>`).join('')}</table>` : '<div class="empty">هنوز آزمونی تحویل نشده است.</div>'}`;
  }
  function options(kind, value, all) {
    const known = { subject: S.meta.subject_order || Object.keys(S.meta.subjects), source: S.meta.sources, grade: S.meta.grades, field: S.meta.fields, difficulty: S.meta.difficulties }[kind] || [];
    const extra = Object.keys((S.facets || {})[kind] || {}).filter((v) => !known.includes(v));
    return `<option value="">${all ? 'همه' : '—'}</option>` + known.concat(extra).map((v) =>
      `<option ${v === value ? 'selected' : ''}>${F.esc(v)}</option>`).join('');
  }
  function vQuestions() {
    const qs = S.qs;
    const filters = `<form class="form" data-form="qfilter">
      ${['subject', 'source', 'grade', 'difficulty'].map((k) => `<label>${FIELDS.find((f) => f[0] === k)[1]}<select name="${k}">${options(k, S.qf[k], true)}</select></label>`).join('')}
      <label>جست‌وجو<input name="q" value="${F.esc(S.qf.q || '')}" placeholder="متن یا مبحث"></label>
      <label>&nbsp;<button class="btn small">اعمال</button></label></form>`;
    if (!qs) return filters + '<div class="boot" style="min-height:30vh"><div class="spinner"></div></div>';
    const pages = Math.ceil(qs.total / 30);
    return filters + `<div class="muted" style="margin:10px 0">${F.num(qs.total)} سؤال</div>
      ${qs.items.map((x) => `<div class="qrow"><div><div class="tags" style="margin-bottom:4px">
        <span class="tag red">${F.esc(x.subject)}</span>${x.topic ? `<span class="tag">${F.esc(x.topic)}</span>` : ''}<span class="tag">${F.esc(x.source)} ${F.fa(x.year)}</span>
        ${x.grade ? `<span class="tag">${F.esc(x.grade)}</span>` : ''}<span class="tag">${F.esc(x.difficulty)}</span>${x.active ? '' : '<span class="tag">غیرفعال</span>'}</div>
        <div class="txt">${F.esc(x.text)}</div><div class="muted" style="font-size:12.5px">پاسخ: گزینهٔ ${F.fa(x.answer)} — ${F.esc(x.options[x.answer - 1] || '')}</div></div>
        <div class="acts"><button class="btn small ghost" data-act="edit" data-v="${F.esc(x.id)}">ویرایش</button>
        <button class="btn small ghost" data-act="toggle-q" data-v="${F.esc(x.id)}" data-on="${x.active ? 0 : 1}">${x.active ? 'غیرفعال' : 'فعال'}</button>
        <button class="btn small ghost" data-act="del-q" data-v="${F.esc(x.id)}" style="color:var(--bad)">حذف</button></div></div>`).join('') || '<div class="empty">سؤالی پیدا نشد.</div>'}
      ${pages > 1 ? `<div class="pager"><button class="btn small ghost" data-act="page" data-v="-1" ${S.page === 0 ? 'disabled' : ''}>قبلی</button>
        <span>${F.fa(S.page + 1)} / ${F.fa(pages)}</span><button class="btn small ghost" data-act="page" data-v="1" ${S.page >= pages - 1 ? 'disabled' : ''}>بعدی</button></div>` : ''}`;
  }
  function vAdd() {
    const e = S.edit || { options: ['', '', '', ''], answer: 1, difficulty: 'متوسط', source: 'تألیفی' };
    const opts = (e.options.concat(['', '', '', ''])).slice(0, Math.max(4, e.options.length));
    const topicList = (S.meta.subjects[e.subject] || []).map((t) => `<option>${F.esc(t)}</option>`).join('');
    const ir = S.importResult;
    return `<div class="cols"><div>
      <div class="sec">${S.edit && S.edit.id ? 'ویرایش سؤال' : 'افزودن یک سؤال'}</div>
      <form class="form card" data-form="question">
        <input type="hidden" name="id" value="${F.esc(e.id || '')}">
        <label>درس<select name="subject" required data-act="subject-change">${options('subject', e.subject)}</select></label>
        <label>مبحث<input name="topic" list="topics" value="${F.esc(e.topic || '')}"><datalist id="topics">${topicList}</datalist></label>
        <label>منبع<select name="source">${options('source', e.source)}</select></label>
        <label>پایه<select name="grade">${options('grade', e.grade)}</select></label>
        <label>رشته<select name="field">${options('field', e.field)}</select></label>
        <label>سطح<select name="difficulty">${options('difficulty', e.difficulty)}</select></label>
        <label>سال<input name="year" value="${F.esc(e.year || '')}" inputmode="numeric" placeholder="1403"></label>
        <label class="wide">متن سؤال (فرمول‌ها بین $ $)<textarea name="text" required>${F.esc(e.text || '')}</textarea></label>
        ${opts.map((o, i) => `<label class="wide">گزینهٔ ${F.fa(i + 1)}<input name="option${i + 1}" value="${F.esc(o)}" ${i < 2 ? 'required' : ''}></label>`).join('')}
        <label>گزینهٔ درست<select name="answer">${[1, 2, 3, 4, 5, 6].map((k) => `<option value="${k}" ${k === e.answer ? 'selected' : ''}>${F.fa(k)}</option>`).join('')}</select></label>
        <label>تصویر (اختیاری)<input type="file" accept="image/*" data-act="upload-img"></label>
        <label class="wide">آدرس تصویر<input name="image" value="${F.esc(e.image || '')}" placeholder="https://..."></label>
        <label class="wide">پاسخ تشریحی<textarea name="explanation">${F.esc(e.explanation || '')}</textarea></label>
        <div class="wide row"><button class="btn">ذخیره</button>${S.edit ? '<button type="button" class="btn ghost" data-act="new-q">سؤال جدید</button>' : ''}</div>
      </form></div>
      <div><div class="sec">درون‌ریزی گروهی (اکسل، CSV یا JSON)</div>
      <form class="form card" data-form="import">
        <label class="wide">فایل<input type="file" name="file" accept=".xlsx,.csv,.json" required></label>
        <p class="wide muted" style="font-size:12.5px;margin:0">سرستون‌ها: درس، مبحث، منبع، پایه، رشته، سطح، سال، متن سؤال، گزینه ۱ تا ۴، پاسخ، پاسخ تشریحی، تصویر.
          اگر ستونی در فایل نیست، مقدار پیش‌فرض زیر برای همهٔ ردیف‌ها استفاده می‌شود. ردیف با شناسهٔ تکراری، سؤال قبلی را به‌روز می‌کند.</p>
        <label>درس پیش‌فرض<select name="subject">${options('subject', '')}</select></label>
        <label>منبع پیش‌فرض<select name="source">${options('source', '')}</select></label>
        <label>پایه پیش‌فرض<select name="grade">${options('grade', '')}</select></label>
        <label>سال پیش‌فرض<input name="year" inputmode="numeric"></label>
        <div class="wide row"><button class="btn">درون‌ریزی</button>
          <button type="button" class="btn ghost small" data-act="dl" data-v="/admin/template.csv" data-n="exam_template.csv">دانلود فایل نمونه</button></div>
      </form>
      ${ir ? `<div class="card" style="margin-top:10px"><b>${F.num(ir.added)} سؤال اضافه و ${F.num(ir.updated)} به‌روز شد.</b>
        ${ir.error_count ? `<div class="err">${F.num(ir.error_count)} ردیف رد شد:</div><ul class="err">${ir.errors.map((x) => `<li>ردیف ${F.fa(x.row)}: ${F.esc(x.error)}</li>`).join('')}</ul>` : ''}</div>` : ''}
      </div></div>`;
  }
  function checks(kind, values) {
    return `<div class="checks">${values.map((v) => `<label class="chip"><input type="checkbox" name="${kind}" value="${F.esc(v)}" style="margin:0"> ${F.esc(v)}</label>`).join('')}</div>`;
  }
  function vExams() {
    const f = S.facets;
    const list = (k) => Object.keys(f[k] || {});
    return `<div class="sec">ساخت آزمون آماده</div>
      <form class="form card" data-form="exam">
        <label class="wide">عنوان<input name="title" required maxlength="150" placeholder="مثلاً آزمون جمع‌بندی زیست — هفتهٔ اول"></label>
        <label class="wide">توضیح<input name="description" maxlength="500"></label>
        <div class="wide"><b style="font-size:13px">درس</b>${checks('subject', list('subject'))}</div>
        <div class="wide"><b style="font-size:13px">منبع</b>${checks('source', list('source'))}</div>
        <div class="wide"><b style="font-size:13px">پایه</b>${checks('grade', list('grade'))}</div>
        <div class="wide"><b style="font-size:13px">سطح</b>${checks('difficulty', list('difficulty'))}</div>
        <label>تعداد سؤال<input name="count" type="number" min="3" max="100" value="20"></label>
        <label>زمان (دقیقه)<input name="minutes" type="number" min="1" max="600" value="25"></label>
        <label>شروع (اختیاری)<input name="opens_at" type="datetime-local"></label>
        <label>پایان (اختیاری)<input name="closes_at" type="datetime-local"></label>
        <label class="switch wide"><input type="checkbox" name="negative" checked> نمرهٔ منفی</label>
        <label class="switch wide"><input type="checkbox" name="one_attempt" checked> هر نفر فقط یک بار (برای رتبه‌بندی منصفانه)</label>
        <div class="wide"><button class="btn">ساخت آزمون</button>
          <span class="muted" style="font-size:12.5px">سؤال‌ها هنگام ساخت به‌صورت تصادفی از فیلترها انتخاب و ثابت می‌شوند تا همه یک آزمون یکسان بدهند.</span></div>
      </form>
      <div class="sec">آزمون‌ها</div>
      ${!S.exams ? '<div class="spinner"></div>' : S.exams.length ? `<table class="t"><tr><th>عنوان</th><th>سؤال/زمان</th><th>شرکت‌کننده</th><th>میانگین</th><th></th></tr>
        ${S.exams.map((e) => `<tr><td><b>${F.esc(e.title)}</b>${e.active ? '' : ' <span class="tag">غیرفعال</span>'}<div class="muted" style="font-size:12px">${e.closes_at ? 'پایان: ' + F.date(e.closes_at) : ''}</div></td>
          <td>${F.num(e.question_count)} / ${F.num(e.minutes)}′</td><td>${F.num(e.participants)}</td><td>${e.average === null ? '—' : F.num(e.average, 1) + '٪'}</td>
          <td class="row" style="gap:4px"><button class="btn small ghost" data-act="copy-link" data-v="${F.esc(e.id)}">لینک</button>
          <button class="btn small ghost" data-act="toggle-e" data-v="${F.esc(e.id)}" data-on="${e.active ? 0 : 1}">${e.active ? 'غیرفعال' : 'فعال'}</button>
          <button class="btn small ghost" data-act="del-e" data-v="${F.esc(e.id)}" style="color:var(--bad)">حذف</button></td></tr>`).join('')}</table>` : '<div class="empty">هنوز آزمونی ساخته نشده است.</div>'}`;
  }

  async function download(path, name) {
    await guard(async () => {
      const res = await fetch(F.base + path, { headers: { Authorization: 'Bearer ' + F.token } });
      if (!res.ok) throw Object.assign(new Error('دانلود انجام نشد.'), { status: res.status });
      const blob = await res.blob(), a = document.createElement('a');
      a.href = URL.createObjectURL(blob); a.download = name; document.body.appendChild(a); a.click();
      setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
    });
  }
  const ts = (v) => (v ? Math.floor(new Date(v).getTime() / 1000) : 0);

  $app.addEventListener('submit', async (ev) => {
    const form = ev.target, kind = form.dataset.form;
    if (!kind) return;
    ev.preventDefault();
    const fd = new FormData(form);
    if (kind === 'pw') { try { await login({ password: fd.get('password') }); } catch (e) { S.error = e.message; render(); } return; }
    if (kind === 'qfilter') { S.qf = Object.fromEntries(fd.entries()); S.page = 0; S.qs = null; render(); return loadQuestions(); }
    if (kind === 'question') {
      const body = Object.fromEntries(fd.entries());
      await guard(async () => {
        await F.api('/admin/api/questions', { body });
        F.toast('ذخیره شد.'); S.edit = null; await refreshMeta(); render();
      });
      return;
    }
    if (kind === 'import') {
      await guard(async () => {
        F.toast('در حال درون‌ریزی…', 6000);
        S.importResult = await F.api('/admin/api/import', { body: fd });
        await refreshMeta(); render();
      });
      return;
    }
    if (kind === 'exam') {
      const filters = {};
      ['subject', 'source', 'grade', 'difficulty'].forEach((k) => { const v = fd.getAll(k); if (v.length) filters[k] = v; });
      const body = { title: fd.get('title'), description: fd.get('description'), filters, count: Number(fd.get('count')),
        minutes: Number(fd.get('minutes')), negative: fd.get('negative') === 'on', one_attempt: fd.get('one_attempt') === 'on',
        opens_at: ts(fd.get('opens_at')), closes_at: ts(fd.get('closes_at')) };
      await guard(async () => {
        const d = await F.api('/admin/api/exams', { body });
        F.toast(`آزمون با ${F.num(d.question_count)} سؤال ساخته شد.`); form.reset(); await loadExams();
      });
    }
  });

  $app.addEventListener('change', async (ev) => {
    const act = ev.target.dataset.act;
    if (act === 'subject-change') {
      const fd = new FormData(ev.target.form); S.edit = Object.assign({}, S.edit || {}, collect(fd)); render();
    }
    if (act === 'upload-img' && ev.target.files[0]) {
      const fd = new FormData(); fd.append('file', ev.target.files[0]);
      await guard(async () => {
        const d = await F.api('/admin/api/media', { body: fd });
        const form = ev.target.form; form.elements.image.value = d.url; F.toast('تصویر بارگذاری شد.');
      });
    }
  });
  function collect(fd) {
    const o = Object.fromEntries(fd.entries());
    o.options = [1, 2, 3, 4, 5, 6].map((i) => o['option' + i]).filter((x) => x !== undefined);
    o.answer = Number(o.answer || 1);
    return o;
  }

  $app.addEventListener('click', async (ev) => {
    const el = ev.target.closest('[data-act]');
    if (!el || el.tagName === 'SELECT' || el.tagName === 'INPUT') return;
    const act = el.dataset.act, v = el.dataset.v;
    switch (act) {
      case 'tab': S.tab = v; render(); loadTab(); break;
      case 'logout': F.store.del('admin'); F.token = ''; S.view = 'login'; S.error = ''; render(); break;
      case 'dl': await download(v, el.dataset.n); break;
      case 'page': S.page += Number(v); S.qs = null; render(); loadQuestions(); break;
      case 'edit': S.edit = S.qs.items.find((x) => x.id === v); S.tab = 'add'; render(); window.scrollTo({ top: 0 }); break;
      case 'new-q': S.edit = null; render(); break;
      case 'toggle-q': await guard(async () => { await F.api(`/admin/api/questions/${v}/toggle`, { body: { active: el.dataset.on === '1' } }); loadQuestions(); }); break;
      case 'del-q':
        if (el.dataset.confirm !== '1') { el.dataset.confirm = '1'; el.textContent = 'مطمئنید؟'; setTimeout(() => { el.dataset.confirm = ''; el.textContent = 'حذف'; }, 3000); break; }
        await guard(async () => { await F.api(`/admin/api/questions/${v}`, { method: 'DELETE' }); F.toast('حذف شد.'); loadQuestions(); });
        break;
      case 'toggle-e': await guard(async () => { await F.api(`/admin/api/exams/${v}/toggle`, { body: { active: el.dataset.on === '1' } }); loadExams(); }); break;
      case 'del-e':
        if (el.dataset.confirm !== '1') { el.dataset.confirm = '1'; el.textContent = 'مطمئنید؟'; setTimeout(() => { el.dataset.confirm = ''; el.textContent = 'حذف'; }, 3000); break; }
        await guard(async () => { await F.api(`/admin/api/exams/${v}`, { method: 'DELETE' }); loadExams(); });
        break;
      case 'copy-link': {
        const url = location.origin + F.base + '?exam=' + v;
        try { await navigator.clipboard.writeText(url); F.toast('لینک کپی شد.'); } catch (e) { F.toast(url, 6000); }
        break;
      }
      default: break;
    }
  });

  boot();
})();
