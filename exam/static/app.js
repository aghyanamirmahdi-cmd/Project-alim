/* Mini App آزمون آنلاین FormulaOne — ساخت آزمون دلخواه، آزمون‌های آماده، اجرای آزمون، کارنامه و تحلیل */
(function () {
  const F = window.F1, $app = document.getElementById('app');
  const KEYS = ['subject', 'topic', 'source', 'grade', 'difficulty'];
  const LABELS = { subject: 'درس', topic: 'مبحث', source: 'منبع آزمون', grade: 'پایه', difficulty: 'سطح دشواری' };
  const S = {
    view: 'boot', tab: 'build', user: null, meta: null, facets: null, openAttempt: null,
    sel: { subject: [], topic: [], source: [], grade: [], difficulty: [] },
    count: 20, mode: 'exam', negative: true, onlyNew: false, available: null,
    attempt: null, idx: 0, answers: {}, flags: {}, checked: {}, pending: {}, offset: 0,
    result: null, rtab: 'analysis', rfilter: 'all', exams: null, history: null, board: null, modal: null,
  };
  let timerId = null, saveId = null, countId = null;

  // ---------------------------------------------------------------- boot & session
  async function boot() {
    try {
      if (F.initData) {
        await openSession({ initData: F.initData });
      } else if (F.store.get('token')) {
        try { await openSession({ token: F.store.get('token') }); }
        catch (e) { F.store.del('token'); return showLogin(); }
      } else {
        return showLogin();
      }
      await afterLogin();
    } catch (e) {
      S.view = 'fatal'; S.error = e.message; render();
    }
  }

  async function openSession(body) {
    const d = await F.api('/api/session', { body });
    F.token = d.token; S.user = d.user; S.isAdmin = d.is_admin;
    F.store.set('token', d.token);
    if (d.user.guest_id) F.store.set('guest_id', d.user.guest_id);
  }

  function showLogin() {
    S.view = $app.dataset.guest === '1' ? 'login' : 'fatal';
    if (S.view === 'fatal') S.error = 'این آزمون فقط از داخل ربات تلگرام FormulaOne باز می‌شود.';
    render();
  }

  async function afterLogin() {
    const m = await F.api('/api/meta');
    S.meta = m.taxonomy; S.facets = m.facets; S.openAttempt = m.open_attempt; S.bot = m.bot_username;
    const qs = new URLSearchParams(location.search);
    if (qs.get('attempt')) return openResult(qs.get('attempt'));
    if (qs.get('exam')) { S.tab = 'ready'; S.view = 'home'; render(); return loadExams(); }
    S.view = 'home'; render(); refreshCount();
  }

  // ---------------------------------------------------------------- render
  function render() {
    const v = { boot: vBoot, fatal: vFatal, login: vLogin, home: vHome, take: vTake, result: vResult, board: vBoard }[S.view];
    $app.innerHTML = v() + (S.modal ? vModal() : '');
    F.math($app);
    syncBackButton();
  }
  const vBoot = () => '<div class="boot"><span class="brand-mini">F1</span><div class="spinner"></div></div>';
  const vFatal = () => `<div class="boot"><div style="text-align:center"><span class="brand-mini">F1</span>
    <p>${F.esc(S.error || 'خطایی رخ داد.')}</p><button class="btn ghost" data-act="reload">تلاش دوباره</button></div></div>`;

  function vLogin() {
    return `<div class="top"><span class="brand-mini">F1</span><h1>آزمون آنلاین</h1></div>
      <div class="hero-band"><h2>به آزمون آنلاین FormulaOne خوش آمدی</h2>
      <p>از بین سؤال‌های کنکور، قلم‌چی، ماز، گاج و … بر اساس درس، مبحث و سطح خودت آزمون بساز و کارنامهٔ تحلیلی بگیر.</p></div>
      <form class="card" data-form="login">
        <label for="nm" style="font-weight:700">نام و نام خانوادگی</label>
        <input id="nm" class="input" name="name" autocomplete="name" required minlength="2" maxlength="60" placeholder="مثلاً سارا محمدی" style="margin:8px 0 14px">
        <button class="btn" style="width:100%">شروع</button>
        <p class="muted" style="font-size:12.5px;margin:10px 0 0">اگر از ربات تلگرام وارد شوی، نتیجهٔ آزمون‌ها برایت در ربات هم فرستاده می‌شود.</p>
      </form>`;
  }

  function header() {
    return `<div class="top"><span class="brand-mini">F1</span><h1>آزمون آنلاین</h1>
      <span class="who">${F.esc(S.user ? S.user.name : '')}</span></div>`;
  }

  function vHome() {
    const tabs = [['build', 'آزمون دلخواه'], ['ready', 'آزمون‌های آماده'], ['history', 'کارنامهٔ من']];
    let body = S.tab === 'build' ? vBuild() : S.tab === 'ready' ? vReady() : vHistory();
    const resume = S.openAttempt ? `<div class="card row" style="margin-bottom:14px;border-color:var(--red)">
        <div style="flex:1"><b>آزمون نیمه‌تمام</b><div class="muted" style="font-size:13px">${F.esc(S.openAttempt.title)}</div></div>
        <button class="btn small" data-act="resume">ادامه</button></div>` : '';
    return header() + resume + `<div class="tabs" role="tablist">${tabs.map(([k, l]) =>
      `<button role="tab" aria-selected="${S.tab === k}" data-act="tab" data-v="${k}">${l}</button>`).join('')}</div>` + body;
  }

  function chips(kind, values, counts) {
    return `<div class="chips">${values.map((v) => {
      const n = counts ? (counts[v] || 0) : null, on = S.sel[kind].includes(v);
      return `<button class="chip" aria-pressed="${on}" data-act="chip" data-k="${kind}" data-v="${F.esc(v)}" ${n === 0 && !on ? 'disabled' : ''}>
        ${F.esc(v)}${n !== null ? `<span class="n">${F.num(n)}</span>` : ''}</button>`;
    }).join('')}</div>`;
  }

  function ordered(kind) {
    const known = { subject: S.meta.subject_order || Object.keys(S.meta.subjects), source: S.meta.sources, grade: S.meta.grades, difficulty: S.meta.difficulties }[kind] || [];
    const extra = Object.keys(S.facets[kind] || {}).filter((v) => !known.includes(v));
    return known.concat(extra).filter((v) => (S.facets[kind] || {})[v] || S.sel[kind].includes(v));
  }

  function vBuild() {
    const f = S.facets;
    if (!f.total) return '<div class="empty">هنوز سؤالی در بانک ثبت نشده است.</div>';
    const topics = {};
    (S.sel.subject.length ? S.sel.subject : []).forEach((s) => Object.assign(topics, f.topics_by_subject[s] || {}));
    const topicList = Object.keys(topics).sort((a, b) => topics[b] - topics[a]);
    const avail = S.available;
    const maxCount = Math.min(100, avail ?? 100);
    return `<div class="hero-band"><h2>آزمونت را بساز 🏁</h2><p>درس، مبحث، منبع و سطح را انتخاب کن؛ هر انتخابی خالی بماند یعنی «همه».</p></div>
      <div class="sec">${LABELS.subject}</div>${chips('subject', ordered('subject'), f.subject)}
      ${S.sel.subject.length && topicList.length ? `<div class="sec">${LABELS.topic} <small class="muted">(اختیاری)</small></div>${chips('topic', topicList, topics)}` : ''}
      <div class="sec">${LABELS.source}</div>${chips('source', ordered('source'), f.source)}
      <div class="sec">${LABELS.grade}</div>${chips('grade', ordered('grade'), f.grade)}
      <div class="sec">${LABELS.difficulty}</div>${chips('difficulty', ordered('difficulty'), f.difficulty)}
      <div class="sec">تنظیمات</div>
      <div class="card" style="display:flex;flex-direction:column;gap:10px">
        <div class="row"><span style="flex:1">نوع</span><div class="seg">
          <button aria-pressed="${S.mode === 'exam'}" data-act="mode" data-v="exam">آزمون زمان‌دار</button>
          <button aria-pressed="${S.mode === 'practice'}" data-act="mode" data-v="practice">تمرین با پاسخ فوری</button></div></div>
        <div class="row"><span style="flex:1">تعداد سؤال</span><div class="stepper">
          <button data-act="count" data-v="-5" aria-label="کمتر">−</button><output>${F.num(Math.min(S.count, maxCount || S.count))}</output>
          <button data-act="count" data-v="5" aria-label="بیشتر">+</button></div></div>
        ${S.mode === 'exam' ? `<div class="muted" style="font-size:13px">زمان: ${F.num(Math.max(1, Math.round(Math.min(S.count, maxCount || S.count) * 1.2)))} دقیقه (هر سؤال حدود ۷۲ ثانیه، مثل کنکور)</div>
        <label class="switch"><input type="checkbox" data-act="neg" ${S.negative ? 'checked' : ''}> نمرهٔ منفی (هر ۳ غلط = ۱ درست)</label>` : ''}
        <label class="switch"><input type="checkbox" data-act="new" ${S.onlyNew ? 'checked' : ''}> اول سؤال‌هایی که قبلاً ندیده‌ام</label>
      </div>
      <div class="dock"><div class="inner"><div class="info">${avail === null ? 'در حال شمارش…' : `<b>${F.num(avail)}</b> سؤال با این فیلترها`}</div>
        <button class="btn" data-act="start" ${avail === 0 ? 'disabled' : ''}>شروع آزمون</button></div></div>`;
  }

  function vReady() {
    if (!S.exams) return '<div class="boot" style="min-height:30vh"><div class="spinner"></div></div>';
    if (!S.exams.length) return '<div class="empty">فعلاً آزمون آماده‌ای منتشر نشده است. از «آزمون دلخواه» استفاده کن.</div>';
    const now = S.examsNow || Date.now() / 1000;
    return `<div class="list">${S.exams.map((e) => {
      const tags = Object.values(e.tags || {}).flat().slice(0, 4).map((t) => `<span class="tag">${F.esc(t)}</span>`).join('');
      const mine = e.my_attempt;
      let action;
      if (mine && mine.done) action = `<button class="btn small ghost" data-act="open-result" data-v="${F.esc(mine.id)}">کارنامه · ${F.num(mine.percent, 1)}٪</button>`;
      else if (!e.open) action = `<span class="tag">${e.opens_at > now ? 'شروع: ' + F.date(e.opens_at) : 'بسته شده'}</span>`;
      else action = `<button class="btn small" data-act="start-exam" data-v="${F.esc(e.id)}">${mine ? 'ادامه' : 'شروع'}</button>`;
      return `<div class="card exam-card"><h3>${F.esc(e.title)}</h3>
        ${e.description ? `<div class="muted" style="font-size:13px">${F.esc(e.description)}</div>` : ''}
        <div class="tags"><span class="tag red">${F.num(e.question_count)} سؤال</span><span class="tag">${F.num(e.minutes)} دقیقه</span>
        ${e.negative ? '<span class="tag">نمرهٔ منفی</span>' : ''}${tags}${e.closes_at ? `<span class="tag">مهلت: ${F.date(e.closes_at)}</span>` : ''}</div>
        <div class="row" style="margin-top:4px">${action}<button class="btn small ghost" data-act="board" data-v="${F.esc(e.id)}">رتبه‌بندی</button></div></div>`;
    }).join('')}</div>`;
  }

  function bars(items, limit) {
    return `<div class="bars">${items.slice(0, limit || 99).map((b) => {
      const p = Math.max(-33.3, Math.min(100, b.percent));
      const color = p >= 70 ? 'var(--ok)' : p >= 40 ? 'var(--gold)' : 'var(--bad)';
      return `<div class="barrow"><span class="lbl">${F.esc(b.label)}</span><span class="pct">${F.num(b.percent, 1)}٪</span>
        <span class="track"><i style="width:${Math.max(2, p)}%;background:${color}"></i></span>
        <span class="sub">${F.num(b.correct)} درست · ${F.num(b.wrong)} غلط · ${F.num(b.blank)} نزده از ${F.num(b.total)}</span></div>`;
    }).join('')}</div>`;
  }

  function vHistory() {
    if (!S.history) return '<div class="boot" style="min-height:30vh"><div class="spinner"></div></div>';
    const h = S.history;
    if (!h.attempts.length) return '<div class="empty">هنوز آزمونی نداده‌ای. اولین آزمون را از «آزمون دلخواه» بساز.</div>';
    const weak = h.topics.filter((t) => t.total >= 2).slice(0, 6);
    const strong = h.topics.filter((t) => t.total >= 2 && t.percent >= 60).slice(-4).reverse();
    return `${weak.length ? `<div class="sec">مباحثی که بیشتر به تمرین نیاز دارند</div>${bars(weak)}` : ''}
      ${strong.length ? `<div class="sec">نقاط قوت</div>${bars(strong)}` : ''}
      <div class="sec">آزمون‌های من</div><div class="list">${h.attempts.map((a) => `
        <button class="card row" data-act="open-result" data-v="${F.esc(a.id)}" style="text-align:start">
          <div style="flex:1"><b>${F.esc(a.title)}</b><div class="muted" style="font-size:12.5px">${F.date(a.submitted_at)} · ${a.mode === 'practice' ? 'تمرین' : 'آزمون'} · ${F.num(a.correct)}/${F.num(a.total)}</div></div>
          <b style="font-family:Orbitron,sans-serif;direction:ltr">${F.num(a.percent, 1)}%</b></button>`).join('')}</div>`;
  }

  // ---------------------------------------------------------------- taking
  function q() { return S.attempt.questions[S.idx]; }
  function remaining() { return S.attempt.deadline ? S.attempt.deadline - (Date.now() / 1000 + S.offset) : null; }

  function vTake() {
    const a = S.attempt, cur = q(), n = a.questions.length;
    const answered = Object.keys(S.answers).length;
    const chk = S.checked[cur.id];
    const choice = S.answers[cur.id];
    const practice = a.mode === 'practice';
    const opts = cur.options.map((o, i) => {
      const k = i + 1;
      let cls = '';
      if (chk) cls = k === chk.answer ? 'correct' : (k === choice ? 'wrong' : '');
      return `<button class="opt ${cls}" role="radio" aria-checked="${choice === k && !chk}" data-act="choose" data-v="${k}" ${chk ? 'disabled' : ''}>
        <span class="k">${F.fa(k)}</span><span class="t">${F.esc(o)}</span></button>`;
    }).join('');
    const meta = [cur.subject, cur.topic, cur.source + (cur.year ? ' ' + F.fa(cur.year) : ''), cur.grade, cur.difficulty]
      .filter(Boolean).map((t, i) => `<span class="tag ${i === 0 ? 'red' : ''}">${F.esc(t)}</span>`).join('');
    const rem = remaining();
    return `<div class="bar"><div class="row">
        <button class="btn small ghost" data-act="grid">${F.fa(S.idx + 1)} / ${F.fa(n)}</button>
        <span class="muted" style="font-size:12.5px;flex:1">${F.esc(a.title)}</span>
        ${rem !== null ? `<span class="timer ${rem < 60 ? 'low' : ''}" id="timer">${clock(rem)}</span>` : ''}
      </div><div class="progress"><i style="width:${(answered / n) * 100}%"></i></div></div>
      <div class="qmeta">${meta}<button class="tag" data-act="flag" style="margin-inline-start:auto;${S.flags[cur.id] ? 'background:var(--gold);color:#111' : ''}">${S.flags[cur.id] ? '★ علامت‌دار' : '☆ علامت بزن'}</button></div>
      <div class="qtext">${F.esc(cur.text)}</div>
      ${cur.image ? `<img class="qimg" src="${F.esc(cur.image)}" alt="شکل سؤال" loading="lazy">` : ''}
      <div class="opts" role="radiogroup">${opts}</div>
      ${practice && !chk && choice ? `<button class="btn" style="width:100%;margin-top:12px" data-act="check">بررسی پاسخ</button>` : ''}
      ${chk ? `<div class="explain"><b>${choice === chk.answer ? '✅ درست جواب دادی.' : '❌ پاسخ درست گزینهٔ ' + F.fa(chk.answer) + ' است.'}</b>${chk.explanation ? '\n' + F.esc(chk.explanation) : ''}</div>` : ''}
      <div class="nav">
        <button class="btn ghost" data-act="prev" ${S.idx === 0 ? 'disabled' : ''}>قبلی</button>
        ${S.idx < n - 1 ? '<button class="btn ghost" data-act="next">بعدی</button>' : ''}
        ${S.idx === n - 1 ? '<button class="btn" data-act="finish">پایان آزمون</button>' : ''}
      </div>
      <div style="text-align:center;margin-top:14px"><button class="muted" style="font-size:13px;text-decoration:underline" data-act="finish">تحویل زودتر و دیدن کارنامه</button></div>`;
  }

  function clock(sec) {
    sec = Math.max(0, Math.floor(sec));
    const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
    const pad = (x) => String(x).padStart(2, '0');
    return (h ? h + ':' + pad(m) : pad(m)) + ':' + pad(s);
  }

  function startTimer() {
    clearInterval(timerId);
    if (!S.attempt.deadline) return;
    timerId = setInterval(() => {
      const rem = remaining(), el = document.getElementById('timer');
      if (el) { el.textContent = clock(rem); el.classList.toggle('low', rem < 60); }
      if (rem <= 0) { clearInterval(timerId); F.toast('زمان تمام شد؛ آزمون تحویل داده شد.'); submit(true); }
    }, 1000);
  }

  function enterAttempt(att) {
    S.attempt = att; S.idx = 0; S.answers = {}; S.checked = att.checked || {}; S.flags = {};
    Object.entries(att.answers || {}).forEach(([k, v]) => { S.answers[k] = Number(v); });
    S.offset = att.server_now - Date.now() / 1000;
    const firstBlank = att.questions.findIndex((x) => !S.answers[x.id]);
    S.idx = firstBlank > 0 ? firstBlank : 0;
    S.view = 'take'; S.openAttempt = null;
    render(); startTimer(); scrollTop();
  }

  function queueSave() {
    clearTimeout(saveId);
    saveId = setTimeout(saveNow, 1200);
  }
  function saveNow(keepalive) {
    clearTimeout(saveId);
    if (!S.attempt || S.view !== 'take') return;
    const body = JSON.stringify({ attempt_id: S.attempt.id, answers: S.answers });
    if (keepalive && navigator.sendBeacon) {
      // sendBeacon هدر Authorization ندارد؛ fetch با keepalive
      fetch(F.base + '/api/save', { method: 'POST', keepalive: true, headers: { 'Content-Type': 'application/json', Authorization: 'Bearer ' + F.token }, body }).catch(() => {});
      return;
    }
    F.api('/api/save', { body: { attempt_id: S.attempt.id, answers: S.answers } }).catch((e) => {
      if (e.status === 409) submit(true);
    });
  }

  async function submit(auto) {
    if (S.submitting) return;
    S.submitting = true; clearInterval(timerId); clearTimeout(saveId);
    S.modal = null; S.view = 'boot'; render();
    try {
      const d = await F.api('/api/submit', { body: { attempt_id: S.attempt.id, answers: S.answers } });
      S.attempt = null; S.history = null; S.exams = null;
      showResult(d.result);
      F.haptic('ok');
    } catch (e) {
      S.view = 'take'; render(); startTimer();
      F.toast(e.message);
    } finally { S.submitting = false; }
  }

  // ---------------------------------------------------------------- result
  async function openResult(id) {
    S.view = 'boot'; render();
    try { const d = await F.api('/api/result/' + encodeURIComponent(id)); showResult(d.result); }
    catch (e) { F.toast(e.message); S.view = 'home'; render(); }
  }
  function showResult(r) { S.result = r; S.rtab = 'analysis'; S.rfilter = 'all'; S.view = 'result'; render(); scrollTop(); }

  function vResult() {
    const r = S.result, res = r.result || {};
    const by = res.by || {};
    const weak = res.weak_topics || [];
    const consult = S.bot ? `https://t.me/${encodeURIComponent(S.bot)}` : '';
    const analysis = `
      ${weak.length ? `<div class="cta" style="margin-top:14px"><b>📌 اولویت تمرین:</b> ${weak.map((w) => F.esc(w.label.split(' › ').pop())).join('، ')}
        <div style="margin-top:6px">مشاوران FormulaOne می‌توانند برای رفع همین ضعف‌ها برنامهٔ هفتگی بچینند.</div>
        ${consult ? `<button class="btn small" style="margin-top:10px" data-act="consult">درخواست مشاوره</button>` : ''}</div>` : ''}
      ${(by.subject || []).length > 1 ? `<div class="sec">به تفکیک درس</div>${bars(by.subject)}` : ''}
      <div class="sec">به تفکیک مبحث</div>${bars(by.topic || [])}
      ${(by.source || []).length > 1 ? `<div class="sec">به تفکیک منبع آزمون</div>${bars(by.source)}` : ''}
      ${(by.difficulty || []).length > 1 ? `<div class="sec">به تفکیک سطح دشواری</div>${bars(by.difficulty)}` : ''}`;
    const filters = [['all', 'همه'], ['wrong', 'غلط‌ها'], ['blank', 'نزده‌ها'], ['correct', 'درست‌ها']];
    const items = r.items.filter((it) => S.rfilter === 'all' || it.status === S.rfilter);
    const review = r.answers_hidden ? `<div class="cta" style="margin-top:12px">🔒 این آزمون هنوز برای بقیه باز است؛ پاسخ‌نامه و پاسخ تشریحی
      ${r.answers_open_at ? 'از ' + F.date(r.answers_open_at) : 'بعد از پایان آزمون'} همین‌جا نمایش داده می‌شود.</div>` : `<div class="chips" style="margin:10px 0">${filters.map(([k, l]) =>
      `<button class="chip" aria-pressed="${S.rfilter === k}" data-act="rfilter" data-v="${k}">${l}</button>`).join('')}</div>
      ${items.length ? items.map((it) => {
        const n = r.items.indexOf(it) + 1;
        return `<div class="review-item"><div class="row" style="gap:6px"><b>${F.fa(n)}.</b>
          <span class="tag ${it.status === 'correct' ? 'ok' : it.status === 'wrong' ? 'red' : ''}">${{ correct: 'درست', wrong: 'غلط', blank: 'نزده' }[it.status] || ''}</span>
          <span class="tag">${F.esc(it.subject)}${it.topic ? ' · ' + F.esc(it.topic) : ''}</span><span class="tag">${F.esc(it.source)}${it.year ? ' ' + F.fa(it.year) : ''}</span></div>
          <div class="qtext" style="margin-top:6px;font-size:15px">${F.esc(it.text)}</div>
          ${it.image ? `<img class="qimg" src="${F.esc(it.image)}" alt="شکل سؤال" loading="lazy">` : ''}
          <div class="opts">${it.options.map((o, i) => {
            const k = i + 1, cls = k === it.answer ? 'correct' : (k === it.choice ? 'wrong' : '');
            return `<div class="opt ${cls}"><span class="k">${F.fa(k)}</span><span class="t">${F.esc(o)}</span></div>`;
          }).join('')}</div>
          ${it.explanation ? `<div class="explain">${F.esc(it.explanation)}</div>` : ''}</div>`;
      }).join('') : '<div class="empty">موردی نیست.</div>'}`;
    return `${header()}
      <h2 style="font-size:17px;margin:4px 0 10px">${F.esc(r.title)}</h2>
      <div class="score"><div class="ring" style="--p:${Math.max(0, res.percent || 0)}"><div><div><b>${F.num(res.percent, 1)}%</b><br><small>${F.esc(r.level)}</small></div></div></div>
        <div class="counts"><div><b style="color:var(--ok)">${F.num(res.correct)}</b><span>درست</span></div>
        <div><b style="color:var(--bad)">${F.num(res.wrong)}</b><span>غلط</span></div><div><b>${F.num(res.blank)}</b><span>نزده</span></div></div></div>
      <div class="muted" style="font-size:12.5px;margin-top:8px">${res.negative ? 'درصد با نمرهٔ منفی (روش کنکور)' : 'درصد بدون نمرهٔ منفی'} · مدت: ${F.duration(r.duration)}
        ${r.rank && r.rank.rank ? ` · رتبه: ${F.num(r.rank.rank)} از ${F.num(r.rank.of)}` : ''}${r.late ? ' · پس از پایان زمان تحویل شد' : ''}</div>
      <div class="tabs" style="margin-top:14px"><button aria-selected="${S.rtab === 'analysis'}" data-act="rtab" data-v="analysis">تحلیل</button>
        <button aria-selected="${S.rtab === 'review'}" data-act="rtab" data-v="review">پاسخ‌نامه</button>
        ${r.exam_id ? `<button data-act="board" data-v="${F.esc(r.exam_id)}">رتبه‌بندی</button>` : ''}</div>
      ${S.rtab === 'analysis' ? analysis : review}
      <div class="dock"><div class="inner"><button class="btn ghost" data-act="home">خانه</button><button class="btn" data-act="again">آزمون جدید</button></div></div>`;
  }

  function vBoard() {
    const b = S.board;
    if (!b) return '<div class="boot"><div class="spinner"></div></div>';
    const rows = b.top.map((r) => `<tr class="${r.me ? 'me' : ''}"><td>${F.num(r.rank)}</td><td>${F.esc(r.name)}</td>
      <td style="direction:ltr;text-align:end;font-weight:700">${F.num(r.percent, 1)}%</td><td class="muted" style="font-size:12px">${F.duration(r.duration)}</td></tr>`).join('');
    const mine = b.me && !b.top.some((r) => r.me) ? `<tr class="me"><td>${F.num(b.me.rank)}</td><td>${F.esc(b.me.name)}</td>
      <td style="direction:ltr;text-align:end">${F.num(b.me.percent, 1)}%</td><td></td></tr>` : '';
    return `${header()}<h2 style="font-size:17px;margin:4px 0">رتبه‌بندی: ${F.esc(b.title)}</h2>
      <div class="muted" style="font-size:13px;margin-bottom:10px">${F.num(b.participants)} شرکت‌کننده</div>
      ${b.top.length ? `<table class="lb">${rows}${mine}</table>` : '<div class="empty">هنوز کسی شرکت نکرده است.</div>'}
      <div class="dock"><div class="inner"><button class="btn ghost" data-act="back-board">بازگشت</button></div></div>`;
  }

  // ---------------------------------------------------------------- modal
  function vModal() {
    const m = S.modal;
    if (m.type === 'grid') {
      const a = S.attempt;
      return `<div class="sheet-bg" data-act="close-modal"><div class="sheet" data-stop><h3>نقشهٔ سؤال‌ها</h3>
        <div class="grid">${a.questions.map((x, i) => {
          const chk = S.checked[x.id];
          const cls = [S.answers[x.id] ? 'done' : '', i === S.idx ? 'cur' : '', S.flags[x.id] ? 'flag' : '',
            chk ? (S.answers[x.id] === chk.answer ? 'correct' : 'wrong') : ''].join(' ');
          return `<button class="${cls}" data-act="goto" data-v="${i}">${F.fa(i + 1)}</button>`;
        }).join('')}</div>
        <div class="legend"><span>■ پاسخ‌داده</span><span style="color:var(--gold)">● علامت‌دار</span><span>□ نزده</span></div>
        <div class="modal-actions"><button class="btn ghost" data-act="close-modal">بستن</button><button class="btn" data-act="finish">پایان آزمون</button></div></div></div>`;
    }
    if (m.type === 'confirm-finish') {
      const blank = S.attempt.questions.length - Object.keys(S.answers).length;
      const flagged = Object.keys(S.flags).filter((k) => S.flags[k]).length;
      return `<div class="sheet-bg" data-act="close-modal"><div class="sheet" data-stop><h3>تحویل آزمون؟</h3>
        <p>${blank ? `${F.num(blank)} سؤال را جواب نداده‌ای.` : 'به همهٔ سؤال‌ها جواب داده‌ای.'}${flagged ? ` ${F.num(flagged)} سؤال علامت‌دار هم داری.` : ''}</p>
        <p class="muted" style="font-size:13px">بعد از تحویل، پاسخ‌ها قابل تغییر نیستند.</p>
        <div class="modal-actions"><button class="btn ghost" data-act="close-modal">ادامهٔ آزمون</button><button class="btn" data-act="submit">تحویل و کارنامه</button></div></div></div>`;
    }
    if (m.type === 'resume') {
      return `<div class="sheet-bg"><div class="sheet" data-stop><h3>آزمون نیمه‌تمام داری</h3>
        <p>«${F.esc(m.attempt.title)}» هنوز تمام نشده. ادامه می‌دهی یا آن را تحویل می‌دهی و آزمون جدید را شروع می‌کنی؟</p>
        <div class="modal-actions"><button class="btn ghost" data-act="discard-start">تحویل قبلی و شروع جدید</button><button class="btn" data-act="resume-it">ادامهٔ همان</button></div></div></div>`;
    }
    return '';
  }

  // ---------------------------------------------------------------- data
  function filters() {
    const f = {};
    KEYS.forEach((k) => { if (S.sel[k].length) f[k] = S.sel[k]; });
    return f;
  }
  function refreshCount() {
    clearTimeout(countId);
    countId = setTimeout(async () => {
      try { const d = await F.api('/api/count', { body: { filters: filters() } }); S.available = d.count; }
      catch (e) { S.available = null; }
      if (S.view === 'home' && S.tab === 'build') render();
    }, 250);
  }
  async function loadExams() {
    try { const d = await F.api('/api/exams'); S.exams = d.exams; S.examsNow = d.server_now; }
    catch (e) { S.exams = []; F.toast(e.message); }
    if (S.view === 'home') render();
    const want = new URLSearchParams(location.search).get('exam');
    if (want && S.exams.some((e) => e.id === want && e.open && !(e.my_attempt && e.my_attempt.done))) startExam(want);
  }
  async function loadHistory() {
    try { S.history = await F.api('/api/history'); } catch (e) { S.history = { attempts: [], topics: [] }; F.toast(e.message); }
    if (S.view === 'home') render();
  }
  async function start(discard) {
    const n = Math.min(S.count, S.available || S.count);
    const body = { filters: filters(), count: n, mode: S.mode, negative: S.mode === 'exam' && S.negative, only_new: S.onlyNew, discard_open: !!discard };
    await runStart(body);
  }
  async function startExam(id, discard) { await runStart({ exam_id: id, discard_open: !!discard }); }
  async function runStart(body) {
    S.lastStart = body;
    try {
      const d = await F.api('/api/start', { body });
      if (d.already) return openResult(d.attempt_id);
      if (d.resumed) { S.modal = { type: 'resume', attempt: d.attempt }; render(); return; }
      if (d.short) F.toast('سؤال کافی نبود؛ آزمون با ' + F.num(d.attempt.questions.length) + ' سؤال ساخته شد.');
      enterAttempt(d.attempt);
    } catch (e) { F.toast(e.message); }
  }

  // ---------------------------------------------------------------- telegram back button
  function syncBackButton() {
    const bb = F.tg && F.tg.BackButton;
    if (!bb) return;
    const show = S.view === 'take' || S.view === 'result' || S.view === 'board' || !!S.modal;
    try { show ? bb.show() : bb.hide(); } catch (e) { /* */ }
  }
  if (F.tg && F.tg.BackButton) {
    F.tg.BackButton.onClick(() => {
      if (S.modal && S.modal.type !== 'resume') { S.modal = null; render(); return; }
      if (S.view === 'take') { saveNow(); clearInterval(timerId); S.openAttempt = { id: S.attempt.id, title: S.attempt.title }; S.view = 'home'; render(); F.toast('آزمون ذخیره شد؛ هر وقت خواستی ادامه بده.'); return; }
      if (S.view === 'board') { S.view = S.result ? 'result' : 'home'; render(); return; }
      S.view = 'home'; render();
    });
  }

  function scrollTop() { window.scrollTo({ top: 0 }); }

  // ---------------------------------------------------------------- events
  $app.addEventListener('submit', async (ev) => {
    if (ev.target.dataset.form !== 'login') return;
    ev.preventDefault();
    const name = new FormData(ev.target).get('name');
    try { await openSession({ name, guest_id: F.store.get('guest_id') }); await afterLogin(); }
    catch (e) { F.toast(e.message); }
  });

  $app.addEventListener('change', (ev) => {
    const act = ev.target.dataset.act;
    if (act === 'neg') { S.negative = ev.target.checked; }
    if (act === 'new') { S.onlyNew = ev.target.checked; }
  });

  $app.addEventListener('click', async (ev) => {
    const el = ev.target.closest('[data-act]');
    if (!el) return;
    if (el.classList.contains('sheet-bg') && ev.target.closest('.sheet')) return;
    const act = el.dataset.act, v = el.dataset.v;
    switch (act) {
      case 'reload': location.reload(); break;
      case 'tab':
        S.tab = v; render();
        if (v === 'ready' && !S.exams) loadExams();
        if (v === 'history' && !S.history) loadHistory();
        break;
      case 'chip': {
        const list = S.sel[el.dataset.k], i = list.indexOf(v);
        i >= 0 ? list.splice(i, 1) : list.push(v);
        if (el.dataset.k === 'subject') {
          const valid = new Set();
          S.sel.subject.forEach((s) => Object.keys(S.facets.topics_by_subject[s] || {}).forEach((t) => valid.add(t)));
          S.sel.topic = S.sel.topic.filter((t) => valid.has(t));
        }
        F.haptic(); S.available = null; render(); refreshCount(); break;
      }
      case 'mode': S.mode = v; render(); break;
      case 'count': S.count = Math.max(5, Math.min(100, S.count + Number(v))); render(); break;
      case 'start': await start(false); break;
      case 'start-exam': await startExam(v, false); break;
      case 'resume': {
        try {
          const d = await F.api('/api/open');
          if (d.attempt) enterAttempt(d.attempt); else { S.openAttempt = null; render(); F.toast('این آزمون دیگر باز نیست.'); }
        } catch (e) { F.toast(e.message); }
        break;
      }
      case 'resume-it': { const att = S.modal.attempt; S.modal = null; enterAttempt(att); break; }
      case 'discard-start': {
        S.modal = null;
        const body = Object.assign({}, S.lastStart || {}, { discard_open: true });
        await runStart(body); break;
      }
      case 'choose': {
        const k = Number(v), id = q().id;
        if (S.checked[id]) break;
        if (S.answers[id] === k && S.attempt.mode !== 'practice') delete S.answers[id]; else S.answers[id] = k;
        F.haptic(); render(); queueSave(); break;
      }
      case 'check': {
        const id = q().id;
        try {
          const d = await F.api('/api/check', { body: { attempt_id: S.attempt.id, question_id: id, choice: S.answers[id] } });
          S.checked[id] = { answer: d.answer, explanation: d.explanation };
          F.haptic(d.answer === S.answers[id] ? 'ok' : 'error'); render();
        } catch (e) { F.toast(e.message); }
        break;
      }
      case 'flag': S.flags[q().id] = !S.flags[q().id]; render(); break;
      case 'prev': if (S.idx > 0) { S.idx--; render(); scrollTop(); } break;
      case 'next': if (S.idx < S.attempt.questions.length - 1) { S.idx++; render(); scrollTop(); } break;
      case 'grid': S.modal = { type: 'grid' }; render(); break;
      case 'goto': S.idx = Number(v); S.modal = null; render(); scrollTop(); break;
      case 'finish': S.modal = { type: 'confirm-finish' }; render(); break;
      case 'submit': await submit(false); break;
      case 'close-modal': S.modal = null; render(); break;
      case 'open-result': await openResult(v); break;
      case 'rtab': S.rtab = v; render(); break;
      case 'rfilter': S.rfilter = v; render(); break;
      case 'home': S.view = 'home'; S.tab = 'build'; render(); refreshCount(); break;
      case 'again': S.view = 'home'; S.tab = 'build'; render(); refreshCount(); scrollTop(); break;
      case 'board':
        S.board = null; S.boardFrom = S.view; S.view = 'board'; render();
        try { S.board = await F.api('/api/leaderboard/' + encodeURIComponent(v)); } catch (e) { F.toast(e.message); }
        render(); break;
      case 'back-board': S.view = S.boardFrom === 'result' ? 'result' : 'home'; render(); break;
      case 'consult': {
        const url = 'https://t.me/' + encodeURIComponent(S.bot);
        if (F.tg && F.tg.openTelegramLink) { try { F.tg.openTelegramLink(url); break; } catch (e) { /* */ } }
        window.open(url, '_blank', 'noopener'); break;
      }
      default: break;
    }
  });

  document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'hidden') saveNow(true); });
  window.addEventListener('pagehide', () => saveNow(true));

  boot();
})();
