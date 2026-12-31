const $ = (s, r = document) => r.querySelector(s), $$ = (s, r = document) => [...r.querySelectorAll(s)];

// Forms: send in the background so an error never loses what was typed.
document.addEventListener('submit', async e => {
  const f = e.target, by = e.submitter;
  if (f.method !== 'post') return;
  e.preventDefault();
  if (by?.dataset.confirm && !confirm(by.dataset.confirm)) return;
  const err = $('.err', f) || f.appendChild(Object.assign(document.createElement('p'), {className: 'err', hidden: true}));
  err.setAttribute('role', 'alert');
  const body = new FormData(f);
  if (by?.name) body.set(by.name, by.value);
  const btns = $$('button', f);
  btns.forEach(b => b.disabled = true);
  let stay = true;
  try {
    const r = await fetch(f.getAttribute('action') || location.href, {method: 'POST', body, headers: {'x-form': '1'}});
    const j = await r.json();
    if (j.go) {
      stay = false;
      const to = new URL(j.go, location);
      if (to.origin + to.pathname + to.search === location.origin + location.pathname + location.search) { location.hash = to.hash; location.reload(); } else location.href = j.go;
    }
    else if (j.need) { const c = $('#code'); c.hidden = false; $('input', c).focus(); err.hidden = true; }
    else { err.textContent = j.error; err.hidden = false; err.scrollIntoView({block: 'nearest'}); }
  } catch { err.textContent = "Couldn't reach Time Off. Check your connection and try again."; err.hidden = false; }
  if (stay) btns.forEach(b => b.disabled = false);
});
addEventListener('pageshow', e => e.persisted && location.reload());

document.addEventListener('click', async e => {
  const b = e.target.closest('[data-copy]');
  if (!b) return;
  const i = $('input', b.parentNode);
  i.select();
  try { await navigator.clipboard.writeText(i.value); } catch { document.execCommand('copy'); }
  b.textContent = 'Copied';
});
$$('[data-go]').forEach(s => s.addEventListener('change', () => s.form.submit()));

// Request form: show what it costs before sending.
const rq = $('#request');
if (rq) {
  const say = $('#say'), el = rq.elements;
  let n = 0, timer;
  const line = (tag, t) => Object.assign(document.createElement(tag), {textContent: t});
  const show = (cls, ...k) => { say.className = 'say ' + cls; say.replaceChildren(...k); };
  const update = async () => {
    const part = el.part.value;
    $('#end').hidden = part !== 'full'; $('#hrs').hidden = part !== 'hours';
    if (el.end.value && el.end.value < el.start.value) el.end.value = el.start.value;
    el.end.min = el.start.value;
    if (!el.start.value || !el.type_id.value || (part === 'hours' && !el.hours.value)) return show('', line('span', 'Pick a type and dates to see what it uses.'));
    const me = ++n, q = new URLSearchParams(new FormData(rq)); q.delete('note');
    let j;
    try { j = await (await fetch('/api/preview?' + q)).json(); } catch { return; }
    if (me !== n) return;
    if (j.error) return show('bad', line('span', j.error));
    const out = [line('b', `Uses ${j.uses}`)];
    if (j.after !== null) out.push(line('div', `Leaves ${j.after} of ${j.type.toLowerCase()}.`));
    if (j.free) out.push(line('div', `${j.free} weekend or holiday ${j.free === 1 ? 'day is' : 'days are'} not counted.`));
    if (j.others.length) out.push(line('div', `Also out on your team: ${j.others.join(', ')}.`));
    show('ok', ...out);
  };
  rq.addEventListener('input', () => { clearTimeout(timer); timer = setTimeout(update, 200); });
  update();
}
// Policy form: hide the details of leave types that are switched off.
$$('[data-toggles]').forEach(x => { const t = document.getElementById(x.dataset.toggles), f = () => t.hidden = !x.checked; x.addEventListener('change', f); f(); });
$('.wall .now')?.scrollIntoView({inline: 'center', block: 'nearest'});
if ('serviceWorker' in navigator) navigator.serviceWorker.register('/sw.js').catch(() => {});
