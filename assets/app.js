/* Avalanche tokenized assets front end. No framework; uPlot for charts. All dates are UTC days ("YYYY-MM-DD"). */
(function () {
  'use strict';
  const D = {};                 // loaded data files
  const charts = new Map();     // id -> {u, card, spec}
  const S = { range: 365, grain: 'd', cat: 'all' };
  const Q = new URLSearchParams(location.search);
  const EAGER = Q.get('render') === 'all';   // test mode: draw every chart at once, no lazy loading
  const $ = (s, r = document) => r.querySelector(s);
  const DAY = 86400;
  const SCAN = 'https://snowtrace.io/';

  // ------------------------------------------------------------------ formatting
  const cmp = new Intl.NumberFormat('en', { notation: 'compact', maximumFractionDigits: 2 });
  const int = new Intl.NumberFormat('en', { maximumFractionDigits: 0 });
  function num(v) {
    const a = Math.abs(v);
    if (a === 0) return '0';
    if (a < 1) return a.toPrecision(2);
    if (a < 1000) return (Math.round(a * 100) / 100).toString();
    return cmp.format(a);
  }
  function fmt(v, unit) {
    if (v == null || !isFinite(v)) return 'n/a';
    const s = v < 0 ? '-' : '';
    switch (unit) {
      case 'usd': return s + '$' + num(v);
      case 'price': return s + '$' + (Math.abs(v) >= 1000 ? int.format(Math.abs(v)) : Math.abs(v).toFixed(Math.abs(v) < 10 ? 4 : 2));
      case 'pct': return v.toFixed(1) + '%';
      case 'count': return int.format(v);
      default: return s + num(v);
    }
  }
  const plus = (v, unit) => v == null ? 'n/a' : (v > 0 ? '+' : '') + fmt(v, unit);
  const tsOf = d => Date.UTC(+d.slice(0, 4), +d.slice(5, 7) - 1, +d.slice(8, 10)) / 1000;
  const dOf = ts => new Date(ts * 1000).toISOString().slice(0, 10);
  const addDays = (d, n) => dOf(tsOf(d) + n * DAY);
  const css = n => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
  const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const short = a => a.slice(0, 6) + '...' + a.slice(-4);
  const safeUrl = u => /^https:\/\//.test(u || '') ? esc(u) : '';
  const link = (u, t) => safeUrl(u) ? `<a href="${safeUrl(u)}" rel="noopener">${t}</a>` : t;
  const token = a => link(SCAN + 'token/' + a, short(a));
  const fade = color => u => { const b = u.bbox; if (!b || !isFinite(b.top) || !isFinite(b.height) || b.height <= 0) return color + '20'; const g = u.ctx.createLinearGradient(0, b.top, 0, b.top + b.height); g.addColorStop(0, color + '40'); g.addColorStop(1, color + '00'); return g; };

  // ------------------------------------------------------------------ chart specs
  // c: colour slot, fixed per entity. agg: sum = flows, last = levels. type: line, stack, div (bars above and below zero).
  // scoped: follows the category filter. alt: a second view behind the toggle in the card head.
  const M = (def, src, notes) => ({ def, src, notes });
  const CHAIN = 'Contract reads on the Avalanche public RPC and Transfer logs from Routescan, with missing blocks filled from the RPC';
  const SPECS = {
    flow_price: { file: 'market', scoped: true, title: 'Change in value: tokens issued or burned, and price', unit: 'usd', type: 'div', wide: true,
      series: [{ k: 'flow', label: 'Net issuance', agg: 'sum', c: 2 }, { k: 'price', label: 'Price change', agg: 'sum', c: 3 }, { k: 'coverage', label: 'Coverage change', agg: 'sum', c: 9 }],
      m: M('Each period\'s change in USD value, split in two. Net issuance: tokens minted minus burned, at the previous day\'s price. Price change: tokens held at the end of the day times the price move.', CHAIN + '. Prices as listed per asset in the registry table',
        'The parts add up to the change in total value on every day; this is a hard check. Coverage change is the value of an asset entering the total when its price source starts (HINC in August 2026). Funds fixed at $1 pay income as new tokens, which counts as issuance.') },
    value_cat: { file: 'market', scoped: true, title: 'Total value', unit: 'usd', type: 'line', wide: false,
      series: [{ k: 'value', label: 'Total value', agg: 'last', c: 1 }],
      alt: { label: 'By category', type: 'stack', series: [{ k: 'c_treasury', label: 'Treasuries and money market', agg: 'last', c: 1 }, { k: 'c_credit', label: 'Credit funds', agg: 'last', c: 2 }, { k: 'c_vault', label: 'OpenTrade yield vaults', agg: 'last', c: 3 }, { k: 'c_equity', label: 'Equities', agg: 'last', c: 4 }] },
      m: M('Supply times price for every counted asset at the end of each UTC day.', CHAIN, 'Only assets with a verified address and a usable price. Assets without a price are left out, not estimated.') },
    value_issuer: { file: 'market', scoped: true, title: 'Value by issuer', unit: 'usd', type: 'stack', wide: false,
      series: [{ k: 'g_blackrock', label: 'BlackRock (BUIDL)', agg: 'last', c: 1 }, { k: 'g_anemoy', label: 'Janus Henderson Anemoy', agg: 'last', c: 2 }, { k: 'g_opentrade', label: 'OpenTrade', agg: 'last', c: 3 }, { k: 'g_securitize', label: 'Securitize Corp. (SECZ)', agg: 'last', c: 4 }, { k: 'g_other', label: 'Other issuers', agg: 'last', c: 9 }],
      m: M('The same total, split by the fund or token issuer.', CHAIN, 'Securitize also operates the platform for BUIDL, VBILL, HINC and ACRED. Here a fund is filed under its manager, and Securitize Corp. is only its own stock. Issuer parts add up to the total on every day.') },
    mint_burn: { file: 'market', scoped: true, title: 'Mints and burns', unit: 'usd', type: 'div', wide: true,
      series: [{ k: 'mints', label: 'Minted', agg: 'sum', c: 2 }, { k: 'burns', label: 'Burned', agg: 'sum', c: 1 }],
      alt: { label: 'Net by issuer', type: 'div', series: [{ k: 'n_blackrock', label: 'BlackRock (BUIDL)', agg: 'sum', c: 1 }, { k: 'n_anemoy', label: 'Janus Henderson Anemoy', agg: 'sum', c: 2 }, { k: 'n_opentrade', label: 'OpenTrade', agg: 'sum', c: 3 }, { k: 'n_securitize', label: 'Securitize Corp. (SECZ)', agg: 'sum', c: 4 }, { k: 'n_other', label: 'Other issuers', agg: 'sum', c: 9 }] },
      m: M('Tokens created and destroyed each day, in USD at the previous day\'s price. Burns are drawn below zero.', CHAIN, 'Includes moves between chains, because they mint and burn tokens on the C-Chain too. Mints minus burns equals net issuance on every day.') },
    buidl_flow: { file: 'buidl', title: 'BUIDL mints and burns by type', unit: 'usd', type: 'div', wide: true,
      series: [{ k: 'issued', label: 'Issued', agg: 'sum', c: 2 }, { k: 'distribution', label: 'Batch payout (likely income)', agg: 'sum', c: 3 }, { k: 'bridge_in', label: 'Bridged in', agg: 'sum', c: 6 }, { k: 'mint', label: 'Mint, type not proven', agg: 'sum', c: 9 }, { k: 'redeemed', label: 'Redeemed', agg: 'sum', c: 1 }, { k: 'bridge_out', label: 'Bridged out', agg: 'sum', c: 4 }, { k: 'burn', label: 'Burn, reason not proven', agg: 'sum', c: 9 }],
      m: M('Every BUIDL mint and burn, typed by the contract function that was called. Redeemed means the tokens were burned from the redemption wallet that Securitize publishes. One token is $1.', CHAIN + '. Redemption and bridge addresses: Securitize public feed',
        'Batch payouts are called likely income because they reach every large holder at nearly the same rate. The contract does not label them, so this is an inference. It is tested on every run.') },
    buidl_supply: { file: 'buidl', title: 'BUIDL supply on Avalanche', unit: 'usd', type: 'line', series: [{ k: 'supply', label: 'Supply', agg: 'last', c: 1 }],
      m: M('totalSupply() of the BUIDL contract at the end of each UTC day.', CHAIN, 'BUIDL exists on several chains. This is the C-Chain token only, so a fall here can be a move to another chain.') },
    buidl_top: { file: 'buidl', title: 'BUIDL held by the largest addresses', unit: 'pct', type: 'line', max: 100, series: [{ k: 'top1', label: 'Largest address', agg: 'last', c: 1 }, { k: 'top3', label: 'Three largest', agg: 'last', c: 2 }],
      m: M('Share of supply held by the one and the three largest addresses at the end of each day.', 'Balances rebuilt from all Transfer events', 'Today\'s balances are checked against balanceOf() for every holder. An address can be a custodian for many clients.') },
    asset_share: { file: 'concentration', title: 'Share of the largest assets', unit: 'pct', type: 'line', max: 100, wide: true, series: [{ k: 'top1', label: 'Largest asset', agg: 'last', c: 1 }, { k: 'top3', label: 'Three largest', agg: 'last', c: 2 }, { k: 'top5', label: 'Five largest', agg: 'last', c: 3 }],
      m: M('Value of the one, three and five largest assets divided by the total.', CHAIN, 'Drawn from the first day the total passed $1M. The category filter does not apply.') },
    transfers: { file: 'usage', title: 'Transfers between holders', unit: 'usd', type: 'div', wide: true, series: [{ k: 'transfers', label: 'Between holders', agg: 'sum', c: 2 }, { k: 'to_redemption', label: 'To official redemption wallets', agg: 'sum', c: 9 }],
      m: M('Value of token transfers per day, without mints and burns. Transfers to official redemption wallets are shown apart, because they are the first step of a redemption.', CHAIN, 'Counts every hop, so one move through an intermediary counts twice. The category filter does not apply.') },
  };

  // ------------------------------------------------------------------ data
  const cache = {};
  function load(name) {
    if (!cache[name]) cache[name] = fetch('data/' + name + '.json', { cache: 'no-cache' }).then(r => {
      if (!r.ok) throw new Error(name + ': HTTP ' + r.status);
      return r.json();
    }).then(j => (D[name] = j));
    return cache[name];
  }
  // Column access fails loudly with the missing name instead of a vague TypeError.
  function cols(spec) {
    const f = D[spec.file], c = spec.scoped ? f && f[S.cat] : f;
    if (!c || !c.dates) throw new Error(`${spec.file}.json has no ${spec.scoped ? S.cat : 'dates'} block`);
    return new Proxy(c, { get: (t, k) => {
      if (typeof k === 'string' && !(k in t)) throw new Error(`column '${k}' missing in ${spec.file}.json`);
      return t[k];
    } });
  }

  // Weekly = ISO weeks (Mon-Sun), monthly = calendar months. Incomplete periods are dropped, never shown as partial sums.
  function periods(dates, col, how, grain) {
    const out = new Map();
    for (let i = 0; i < dates.length; i++) {
      const d = dates[i];
      const key = grain === 'm' ? d.slice(0, 8) + '01' : addDays(d, -((new Date(tsOf(d) * 1000).getUTCDay() + 6) % 7));
      if (!out.has(key)) out.set(key, []);
      out.get(key).push(col[i]);
    }
    const keys = [], vals = [];
    for (const [k, v] of out) {
      const full = grain === 'm' ? new Date(Date.UTC(+k.slice(0, 4), +k.slice(5, 7), 0)).getUTCDate() : 7;
      if (v.length !== full) continue;
      keys.push(k);
      vals.push(how === 'sum' ? (v.some(x => x == null) ? null : v.reduce((a, b) => a + b, 0)) : v[v.length - 1]);
    }
    return { keys, vals };
  }
  window.__periods = periods; // exposed for tests

  const modes = {};
  const view = (spec, id) => modes[id] === 'alt' && spec.alt ? { type: spec.alt.type, ser: spec.alt.series } : { type: spec.type, ser: spec.series };

  function frame(spec, id) {
    const c = cols(spec), v = view(spec, id), last = c.dates[c.dates.length - 1];
    let x = c.dates, ys = v.ser.map(s => c[s.k]);
    if (S.grain !== 'd') {
      const p = v.ser.map(s => periods(c.dates, c[s.k], s.agg, S.grain));
      x = p[0].keys; ys = p.map(q => q.vals);
    }
    if (S.range) {
      const from = addDays(last, -(S.range - 1) - (S.grain === 'w' ? 6 : S.grain === 'm' ? 30 : 0));
      const i0 = x.findIndex(d => d >= from);
      ys = ys.map(y => i0 < 0 ? [] : y.slice(i0)); x = i0 < 0 ? [] : x.slice(i0);
    }
    let first = 0;
    while (first < x.length && ys.every(y => y[first] == null || y[first] === 0)) first++;
    x = x.slice(first); ys = ys.map(y => y.slice(first));
    // a series that is zero across the whole range only adds noise to the legend
    const keep = ys.map((y, i) => v.ser.length < 3 || i === 0 || y.some(q => q));
    return { x, ys: ys.filter((_, i) => keep[i]), ser: v.ser.filter((_, i) => keep[i]), type: v.type };
  }

  // ------------------------------------------------------------------ rendering
  const MON = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  function xVal(u, splits, ai, space, incr) {
    return splits.map(ts => {
      const d = new Date(ts * 1000), m = d.getUTCMonth();
      if (incr < 28 * DAY) return `${MON[m]} ${d.getUTCDate()}`;
      if (incr >= 365 * DAY) return String(d.getUTCFullYear());
      return m === 0 ? String(d.getUTCFullYear()) : MON[m];
    });
  }
  const when = d => S.grain === 'w' ? 'Week of ' + d : S.grain === 'm' ? MON[+d.slice(5, 7) - 1] + ' ' + d.slice(0, 4) : d;

  // Bars stacked up from zero for positive values and down for negative ones, with a gap between segments.
  function divBars(raw, colors) {
    return { hooks: { draw: u => {
      const { ctx, bbox: b } = u, xs = u.data[0], dpr = devicePixelRatio || 1;
      if (!xs.length) return;
      const step = xs.length > 1 ? Math.min(...xs.slice(1).map((x, i) => x - xs[i])) : DAY * (S.grain === 'm' ? 30 : S.grain === 'w' ? 7 : 1);
      const px = Math.abs(u.valToPos(xs[0] + step, 'x', true) - u.valToPos(xs[0], 'x', true));
      const w = Math.max(1, Math.min(px * 0.78, 26 * dpr)), y0 = u.valToPos(0, 'y', true), seam = w > 5 * dpr ? 1.5 * dpr : 0;
      ctx.save(); ctx.beginPath(); ctx.rect(b.left, b.top, b.width, b.height); ctx.clip();
      for (let i = 0; i < xs.length; i++) {
        const cx = u.valToPos(xs[i], 'x', true); let up = 0, dn = 0;
        for (let s = 0; s < raw.length; s++) {
          const v = raw[s][i]; if (!v) continue;
          const from = v > 0 ? up : dn, to = from + v; if (v > 0) up = to; else dn = to;
          const a = u.valToPos(from, 'y', true), z = u.valToPos(to, 'y', true), h = Math.abs(z - a);
          ctx.fillStyle = colors[s];
          ctx.fillRect(cx - w / 2, Math.min(a, z), w, Math.max(h > seam * 3 ? h - seam : h, 0.75 * dpr));
        }
      }
      ctx.strokeStyle = css('--muted'); ctx.lineWidth = dpr; ctx.beginPath(); ctx.moveTo(b.left, y0); ctx.lineTo(b.left + b.width, y0); ctx.stroke();
      ctx.restore();
    } } };
  }

  function tooltip(f, unit, colors) {
    let el;
    return { hooks: {
      init: u => { el = document.createElement('div'); el.className = 'tip'; el.hidden = true; u.over.appendChild(el); u.over.addEventListener('mouseleave', () => { el.hidden = true; }); },
      setCursor: u => {
        const i = u.cursor.idx;
        if (i == null || u.cursor.left < 0) { el.hidden = true; return; }
        const rows = f.ser.map((s, k) => [s.label, f.ys[k][i], colors[k]]).filter(r => r[1] || f.ser.length < 4);
        const tot = f.ser.length > 1 && f.type !== 'line' ? `<div class="tip-t"><span>${f.type === 'div' ? 'Net' : 'Total'}</span><b>${fmt(f.ys.reduce((a, y) => a + (y[i] || 0), 0), unit)}</b></div>` : '';
        el.innerHTML = `<div class="tip-d">${when(f.x[i])}</div>` + rows.map(r => `<div><i style="background:${r[2]}"></i><span>${esc(r[0])}</span><b>${fmt(r[1], unit)}</b></div>`).join('') + tot;
        el.hidden = false;
        const w = el.offsetWidth, W = u.over.clientWidth, x = u.cursor.left;
        el.style.left = Math.max(0, Math.min(x + 14 + w > W ? x - w - 14 : x + 14, W - w)) + 'px'; el.style.top = '4px';
      },
    } };
  }

  function render(id) {
    const rec = charts.get(id); if (!rec) return;
    const { spec, plotEl } = rec;
    if (rec.u) { rec.u.destroy(); rec.u = null; }
    const f = frame(spec, id), latest = rec.card.querySelector('.latest');
    plotEl.innerHTML = ''; latest.innerHTML = '';
    rec.card.querySelector('.unit').textContent = unitLabel(spec) + ', ' + { d: 'daily', w: 'weekly', m: 'monthly' }[S.grain] + (spec.scoped && S.cat !== 'all' ? ', ' + catName(S.cat) : '');
    if (!f.x.length) { plotEl.innerHTML = '<p class="note">No data in this range.</p>'; return; }
    const xs = f.x.map(tsOf), colors = f.ser.map(s => css('--s' + s.c)), muted = css('--muted'), grid = css('--grid');
    const stacked = f.type === 'stack', div = f.type === 'div';
    let ys = f.ys;
    if (stacked) { const acc = new Array(xs.length).fill(0); ys = f.ys.map(y => y.map((v, i) => (acc[i] += (v || 0)))); }
    const series = [{}, ...f.ser.map((s, i) => ({ label: s.label, stroke: colors[i], width: div ? 0 : 2, points: { show: !div && xs.length === 1 },
      fill: div ? colors[i] : stacked ? colors[i] + '55' : f.ser.length === 1 ? fade(colors[i]) : undefined, paths: div ? () => null : undefined }))];
    let data = [xs, ...ys];
    if (stacked) { series.splice(1, series.length - 1, ...series.slice(1).reverse()); data = [xs, ...ys.slice().reverse()]; } // top layer first, so lower layers stay visible
    let lo = 0, hi = 0;
    if (div) for (let i = 0; i < xs.length; i++) { let p = 0, n = 0; f.ys.forEach(y => { const v = y[i] || 0; if (v > 0) p += v; else n += v; }); hi = Math.max(hi, p); lo = Math.min(lo, n); }
    else ys.forEach(y => y.forEach(v => { if (v != null) hi = Math.max(hi, v); }));
    const top = spec.max || hi * 1.06 || 1, bottom = lo * 1.06, pad = div ? (xs.length > 1 ? (xs[1] - xs[0]) * 0.6 : DAY) : 0;
    rec.u = new uPlot({
      width: plotEl.clientWidth || 600, height: height(),
      tzDate: ts => uPlot.tzDate(new Date(ts * 1000), 'Etc/UTC'),
      scales: { x: { time: true, range: (u, a, b) => [a - pad, b + pad] }, y: { range: () => [bottom, top] } }, series,
      axes: [{ stroke: muted, grid: { show: false }, ticks: { stroke: grid }, size: 34, values: xVal },
        { stroke: muted, grid: { stroke: grid, width: 1 }, ticks: { show: false }, size: 64, values: (u, v) => v.map(q => q == null ? '' : spec.unit === 'pct' ? Math.round(q) + '%' : fmt(q, spec.unit)) }],
      cursor: { drag: { x: false, y: false }, y: false, points: { show: !div, size: 6 } }, legend: { show: false },
      plugins: [...(div ? [divBars(f.ys, colors)] : []), tooltip(f, spec.unit, colors)],
    }, data, plotEl);
    rec.card.querySelector('.key').innerHTML = f.ser.length < 2 ? '' : f.ser.map((s, i) => `<span><i style="background:${colors[i]}"></i>${esc(s.label)}</span>`).join('');
    const z = f.x.length - 1, sum = y => y.reduce((a, b) => a + (b || 0), 0);
    if (div) { const parts = f.ys.map(sum), t = parts.reduce((a, b) => a + b, 0);
      latest.innerHTML = id === 'transfers' ? `<b>${fmt(parts[0], spec.unit)}</b><span>between holders, ${when(f.x[0])} to ${when(f.x[z])}</span>`
        : `<b>${plus(t, spec.unit)}</b><span>net, ${when(f.x[0])} to ${when(f.x[z])}</span>`; }
    else { const v = stacked ? f.ys.reduce((a, y) => a + (y[z] || 0), 0) : f.ys[0][z]; latest.innerHTML = `<b>${fmt(v, spec.unit)}</b><span>${stacked ? 'Total' : esc(f.ser[0].label)}, ${when(f.x[z])}</span>`; }
    plotEl.setAttribute('aria-label', `${spec.title}. ${when(f.x[0])} to ${when(f.x[z])}. Last period: ` + f.ser.map((s, i) => `${s.label} ${fmt(f.ys[i][z], spec.unit)}`).join(', '));
  }
  const height = () => window.innerWidth < 560 ? 220 : 260;
  const unitLabel = spec => ({ usd: 'USD', pct: 'Percent' }[spec.unit] || '');
  const catName = c => { const o = $(`#cat option[value="${c}"]`); return o ? o.textContent : c; };

  function csv(id) {
    const { spec } = charts.get(id), f = frame(spec, id);
    const lines = [['date_utc', ...f.ser.map(s => s.label.replace(/,/g, ''))].join(',')].concat(f.x.map((d, i) => [d, ...f.ys.map(y => y[i] == null ? '' : y[i])].join(',')));
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([lines.join('\n')], { type: 'text/csv' }));
    a.download = `avalanche-rwa-${id}-${S.grain}.csv`;
    a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  }

  function card(id) {
    const spec = SPECS[id], el = document.createElement('article');
    el.className = 'card' + (spec.wide ? ' wide' : ''); el.id = 'c-' + id;
    const first = spec.type === 'div' ? 'Minted and burned' : 'Total';
    const toggle = spec.alt ? `<div class="seg seg-sm" role="radiogroup" aria-label="${spec.title}: view"><button type="button" role="radio" data-m="main" aria-checked="true">${first}</button><button type="button" role="radio" data-m="alt" aria-checked="false">${spec.alt.label}</button></div>` : '';
    el.innerHTML = `<div class="card-head"><div><h3>${spec.title}</h3><div class="unit">${unitLabel(spec)}</div></div>${toggle}</div><div class="latest"></div><div class="key"></div>
      <div class="plot" role="img" aria-label="${spec.title}"><div class="skel"></div></div>
      <div class="tools"><details><summary>Method</summary><p><b>Definition.</b> ${spec.m.def}</p><p><b>Source.</b> ${spec.m.src}.</p><p><b>Notes.</b> ${spec.m.notes}</p></details>
        <button class="csv" type="button" aria-label="Download ${spec.title} as CSV">CSV</button></div>`;
    el.querySelector('.csv').addEventListener('click', () => csv(id));
    el.querySelectorAll('[data-m]').forEach(b => b.addEventListener('click', () => {
      modes[id] = b.dataset.m;
      el.querySelectorAll('[data-m]').forEach(x => x.setAttribute('aria-checked', String(x === b)));
      try { render(id); } catch (e) { fail(id, e); }
    }));
    charts.set(id, { spec, card: el, plotEl: el.querySelector('.plot') });
    return el;
  }

  // Draw a chart only when its card nears the viewport, one per idle slot, so first load stays responsive.
  const queue = [];
  let pumping = false;
  function pump() {
    if (!queue.length) { pumping = false; return; }
    pumping = true;
    const id = queue.shift();
    try { render(id); } catch (e) { fail(id, e); }
    if (EAGER) pump(); else if (window.requestIdleCallback) requestIdleCallback(pump, { timeout: 120 }); else setTimeout(pump, 16);
  }
  function fail(id, e) {
    console.error('chart ' + id + ':', e);
    const r = charts.get(id); if (!r) return;
    if (r.u) { try { r.u.destroy(); } catch (_) { /* ignore */ } r.u = null; }
    r.plotEl.innerHTML = '<p class="err chart-error">This chart could not be drawn. The other charts are not affected.</p>';
  }
  function enqueue(id) { if (!queue.includes(id)) queue.push(id); if (!pumping) pump(); }
  const cardIO = 'IntersectionObserver' in window ? new IntersectionObserver(es => es.forEach(e => {
    if (!e.isIntersecting) return;
    const id = e.target.id.slice(2);
    cardIO.unobserve(e.target); charts.get(id).seen = true; enqueue(id);
  }), { rootMargin: '200px 0px' }) : null;
  function lazyRender(id) { const r = charts.get(id); if (cardIO && !EAGER) cardIO.observe(r.card); else { r.seen = true; enqueue(id); } }
  function renderAll() {
    for (const [id, r] of charts) if (D[r.spec.file] && (r.seen || !cardIO || EAGER)) enqueue(id);
    if (D.market) bridge();
    if (D.events) eventsTable();
  }

  // ------------------------------------------------------------------ sections
  function initSection(sec) {
    const grid = sec.querySelector('.grid');
    if (grid) grid.dataset.charts.split(',').forEach(id => grid.appendChild(card(id)));
    let started = false;
    const go = () => {
      if (started) return; started = true;
      Promise.all(sec.dataset.files.split(',').map(load)).then(() => {
        if (grid) grid.dataset.charts.split(',').forEach(lazyRender);
        if (EXTRA[sec.id]) EXTRA[sec.id]();
      }).catch(e => { console.error(e); sec.insertAdjacentHTML('beforeend', `<p class="err">Could not load data: ${esc(e.message)}</p>`); });
    };
    if ('IntersectionObserver' in window && !EAGER) {
      const io = new IntersectionObserver(es => { if (es.some(e => e.isIntersecting)) { go(); io.disconnect(); } }, { rootMargin: '500px 0px' });
      io.observe(sec);
    } else go();
    if (location.hash === '#' + sec.id) go();
  }

  function table(caption, head, rows, note, cls) {
    return `<div class="card ${cls || ''}"><div class="scroll" tabindex="0" role="region" aria-label="${esc(caption)}"><table><caption>${esc(caption)}</caption><thead><tr>${head.map(h => `<th scope="col">${h}</th>`).join('')}</tr></thead>
      <tbody>${rows.map(r => `<tr>${r.map(c => `<td>${c}</td>`).join('')}</tr>`).join('')}</tbody></table></div>${note ? `<p class="note">${note}</p>` : ''}</div>`;
  }
  const meter = v => v == null ? 'n/a' : `<span class="meter"><i style="width:${Math.min(100, v).toFixed(1)}%"></i></span><span class="mv">${v.toFixed(1)}%</span>`;
  const who = h => (h.label ? link(h.source, esc(h.label)) : h.kind === 'contract' ? 'Unlabelled contract' : 'Unlabelled wallet') + ` <span class="addr">${link(SCAN + 'address/' + h.address, short(h.address))}</span>`;

  // The signature of this page: value at the start, what was minted, burned and repriced, value at the end.
  function bridge() {
    const c = D.market[S.cat], n = c.dates.length, i1 = n - 1, i0 = S.range ? Math.max(-1, i1 - S.range) : -1;
    const sum = k => { let t = 0; for (let i = i0 + 1; i <= i1; i++) t += c[k][i]; return t; };
    const start = i0 < 0 ? 0 : c.value[i0], end = c.value[i1], mint = sum('mints'), burn = sum('burns'), price = sum('price'), cov = sum('coverage');
    const steps = [['Value on <span class="nb">' + (i0 < 0 ? c.dates[0] : c.dates[i0]) + '</span>', start, 0, start, 'lvl'], ['Minted', mint, start, start + mint, 'mint'], ['Burned', burn, start + mint, start + mint + burn, 'burn'],
      ['Price change', price, start + mint + burn, start + mint + burn + price, 'px']];
    if (Math.abs(cov) >= 1) steps.push(['Coverage change', cov, end - cov, end, 'cov']);
    steps.push(['Value on <span class="nb">' + c.dates[i1] + '</span>', end, 0, end, 'lvl']);
    const max = Math.max(1, ...steps.map(s => Math.max(s[2], s[3]))), net = mint + burn;
    const pct = start ? (end / start - 1) * 100 : null, span = { 7: '7 days', 30: '30 days', 90: '90 days', 365: '1 year', 0: 'all time' }[S.range];
    const head = pct == null ? `${fmt(end, 'usd')} since the first mint` : `${Math.abs(pct) < 0.5 ? 'Nearly unchanged' : (pct > 0 ? 'Up ' : 'Down ') + Math.abs(pct).toFixed(1) + '%'} over ${span}`;
    $('#bridge').innerHTML = `<div class="card bridge"><h3>${head}${S.cat === 'all' ? '' : ', ' + esc(catName(S.cat).toLowerCase())}</h3>
      <p class="unit">Net issuance ${plus(net, 'usd')}, price change ${plus(price, 'usd')}</p>
      <div class="bars">${steps.map(s => { const a = Math.min(s[2], s[3]) / max * 100, w = Math.abs(s[3] - s[2]) / max * 100;
        return `<div class="br"><span class="bl">${s[0]}</span><span class="bt"><i class="${s[4]}" style="left:${a.toFixed(3)}%;width:${w.toFixed(3)}%"></i></span><b>${s[4] === 'lvl' ? fmt(s[1], 'usd') : plus(s[1], 'usd')}</b></div>`; }).join('')}</div></div>`;
  }

  function eventsTable() {
    const e = D.events, last = D.market.all.dates[D.market.all.dates.length - 1], from = S.range ? addDays(last, -(S.range - 1)) : '0';
    const rows = e.rows.filter(r => r.date >= from && (S.cat === 'all' || r.category === S.cat)).sort((a, b) => b.usd - a.usd).slice(0, 12);
    const sym = {}; ((D.assets || {}).rows || []).forEach(r => { sym[r.id] = r.symbol; });
    $('#events-table').innerHTML = rows.length ? table('Largest mints and burns in the selected range', ['Date', 'Asset', 'Type', 'Tokens', 'USD', 'Transaction'],
      rows.map(r => [r.date, esc(sym[r.id] || r.id), `<span class="tag ${r.side}">${esc(e.kinds[r.kind])}</span>`, (r.side === 'burn' ? '-' : '') + fmt(r.tokens), (r.side === 'burn' ? '-' : '') + fmt(r.usd, 'usd'), link(SCAN + 'tx/' + r.tx, short(r.tx))]),
      `Single events of at least ${fmt(e.min_usd, 'usd')}. The type is shown only when the contract call or an official wallet proves it.`)
      : `<div class="card"><p class="note">No mint or burn of at least ${fmt(e.min_usd, 'usd')} in this range.</p></div>`;
  }

  const A = { key: 'value', dir: -1, q: '', all: false };
  const COLS = [['symbol', 'Asset'], ['value', 'Value'], ['price', 'Price'], ['net_7d_usd', 'Net issuance 7D'], ['net_30d_usd', 'Net issuance 30D'], ['holders', 'Holder addresses'], ['top1', 'Largest holder'], ['last_transfer', 'Last transfer']];
  function assetTable() {
    const el = $('#asset-table');
    if (!el.firstChild) {
      el.innerHTML = `<div class="card"><div class="tbl-tools"><label class="pick">Search <input id="asset-q" type="search" placeholder="Name, issuer or address" autocomplete="off"></label>
        <label class="check"><input type="checkbox" id="asset-all"> Show token-only assets and those below $1,000</label></div><div class="scroll" tabindex="0" role="region" aria-label="Asset table"><table id="asset-t"></table></div>
        <p class="note">Net issuance is in USD for priced assets. The largest holder can be a custodian. Last transfer leaves out mints and burns.</p></div>`;
      $('#asset-q').addEventListener('input', e => { A.q = e.target.value.toLowerCase(); assetTable(); });
      $('#asset-all').addEventListener('change', e => { A.all = e.target.checked; assetTable(); });
      $('#asset-t').addEventListener('click', e => { const b = e.target.closest('[data-k]'); if (!b) return; A.dir = A.key === b.dataset.k ? -A.dir : (b.dataset.k === 'symbol' ? 1 : -1); A.key = b.dataset.k; assetTable(); $(`#asset-t [data-k="${A.key}"]`).focus(); });
    }
    const rows = D.assets.rows.filter(r => (A.all || r.active) && (S.cat === 'all' || r.category === S.cat || A.q) && (!A.q || [r.symbol, r.name, r.issuer, r.contract].join(' ').toLowerCase().includes(A.q)))
      .sort((a, b) => { const x = a[A.key], y = b[A.key]; if (x == null) return 1; if (y == null) return -1; return (x > y ? 1 : x < y ? -1 : 0) * A.dir; });
    $('#asset-t').innerHTML = `<caption class="sr-only">Assets with value, net issuance and holders</caption><thead><tr>${COLS.map(([k, t]) => `<th scope="col" aria-sort="${A.key === k ? (A.dir > 0 ? 'ascending' : 'descending') : 'none'}"><button type="button" data-k="${k}">${t}<span aria-hidden="true">${A.key === k ? (A.dir > 0 ? ' ↑' : ' ↓') : ''}</span></button></th>`).join('')}</tr></thead><tbody>` +
      (rows.map(r => `<tr><td><b>${esc(r.symbol)}</b> <span class="addr">${token(r.contract)}</span><br><span class="sub">${esc(r.name)}${r.verification === 'onchain_link' ? ' <span class="tag">onchain link</span>' : ''}</span></td>
        <td>${r.value == null ? fmt(r.supply) + ' tokens' : fmt(r.value, 'usd')}</td><td>${r.price == null ? 'No price' : fmt(r.price, 'price')}</td><td>${r.net_7d_usd == null ? 'n/a' : plus(r.net_7d_usd, 'usd')}</td><td>${r.net_30d_usd == null ? 'n/a' : plus(r.net_30d_usd, 'usd')}</td>
        <td>${int.format(r.holders)}</td><td>${r.top1 == null ? 'n/a' : r.top1.toFixed(1) + '%'}</td><td>${r.last_transfer || 'none'}</td></tr>`).join('') || `<tr><td colspan="8">No asset matches.</td></tr>`) + '</tbody>';
  }

  const EXTRA = {
    change: bridge,
    issuance: eventsTable,
    buidl: () => {
      const r = D.assets.rows.find(x => x.id === 'BUIDL');
      $('#buidl-holders').innerHTML = table(`BUIDL holders on ${D.assets.as_of}`, ['Address', 'Share of supply'], r.top_holders.filter(h => h.pct >= 0.01).map(h => [who(h), meter(h.pct)]), `${r.holders} addresses hold BUIDL on the C-Chain. A name is shown only when an official source proves it.`);
    },
    concentration: () => {
      $('#holder-table').innerHTML = table(`Holder concentration on ${D.assets.as_of}`, ['Asset', 'Holders', 'Top 1', 'Top 5', 'Top 10', 'Largest holder'],
        D.assets.rows.filter(r => r.active || r.id === 'AZX1').map(r => [`<b>${esc(r.symbol)}</b>`, int.format(r.holders), meter(r.top1), meter(r.top5), meter(r.top10), r.top_holders[0] ? who(r.top_holders[0]) : 'none']),
        'Share of each token\'s C-Chain supply. AZX1 is listed for its concentration only; it is not in any USD total.');
    },
    assets: assetTable,
    usage: () => {
      const u = D.usage;
      $('#usage-table').innerHTML = table(`Use from ${u.window[0]} to ${u.window[1]}`, ['Asset', 'Transfers', 'Value moved', 'To redemption wallets', 'Active addresses', 'Held by contracts'],
        u.rows.map(r => [`<b>${esc(r.symbol)}</b>`, int.format(r.transfers), fmt(r.transfers_usd, 'usd'), fmt(r.redemption_usd, 'usd'), int.format(r.active_addresses), r.contract_held_pct == null ? 'n/a' : r.contract_held_pct.toFixed(1) + '%' + (r.contract_label && r.contract_held_pct > 1 ? ` <span class="sub">${esc(r.contract_label)}</span>` : '')]),
        `Contracts hold ${u.contract_held_pct.toFixed(1)}% of the total value, and Grove's treasury contract alone holds ${u.grove_held_pct.toFixed(1)}%. A contract is not always a DeFi app. This share has no reliable history, so a daily archive started on ${u.snapshot_start}.`);
    },
    new: () => {
      const a = D.arrivals;
      $('#new-table').innerHTML = table(`First minted since ${a.since}`, ['Asset', 'Issuer', 'First mint', 'Tokens now', 'Value now'],
        a.rows.map(r => [`<b>${esc(r.symbol)}</b> <span class="addr">${token(r.contract)}</span>`, esc(r.issuer), r.launch, fmt(r.supply), r.value == null ? 'No price' : fmt(r.value, 'usd')])
          .concat(a.announcements.map(r => [`<b>${esc(r.name)}</b>`, 'Announced ' + esc(r.date), 'none', '0', link(r.source, esc(r.status))])), 'An announcement is not issuance. Only tokens that exist on the C-Chain have a supply here.');
    },
  };

  function methodTables() {
    load('registry').then(g => {
      $('#registry-table').innerHTML = `<details class="card"><summary>Registry: ${g.assets.length} contracts, their sources and price methods</summary>` + table('Registry', ['Asset', 'Contract', 'Address source', 'Price', 'How it works', 'In totals'],
        g.assets.map(a => [`<b>${esc(a.symbol)}</b><br><span class="sub">${esc(a.name)}</span>`, token(a.contract), link(a.address_source, a.verification === 'issuer' ? 'Issuer source' : 'Onchain link') + (a.note ? `<br><span class="sub">${esc(a.note)}</span>` : ''), esc(a.price.basis), esc(a.mechanics), a.in_total ? 'Yes' : 'No']), '', 'flat text') + '</details>';
      $('#excluded-table').innerHTML = `<details class="card"><summary>Not counted, and why</summary>` + table('Not counted', ['Name', 'Reason', 'Value on rwa.xyz, ' + g.reference.date], g.excluded.map(x => [`<b>${esc(x.name)}</b>`, link(x.source, esc(x.reason)), x.rwa_xyz_value_usd ? fmt(x.rwa_xyz_value_usd, 'usd') : '']), '', 'flat text') + '</details>';
    }).catch(e => { $('#registry-table').innerHTML = `<p class="err">Could not load the registry: ${esc(e.message)}</p>`; });
    load('validation').then(v => {
      const rows = v.checks.slice().sort((a, b) => 'fail,warn,pass'.indexOf(a.status) - 'fail,warn,pass'.indexOf(b.status)).map(c => [`<span class="st ${c.status}">${c.status.toUpperCase()}</span>`, esc(c.name), c.max_diff_pct != null ? c.max_diff_pct.toFixed(3) + '%' : '']);
      $('#checks').innerHTML = `<details class="card"><summary>Checks for ${v.last_complete_day}: ${v.summary.pass} passed, ${v.summary.warn} notes, ${v.summary.fail} failed</summary>` + table('Validation report', ['Status', 'Check', 'Largest difference'], rows, 'FAIL blocks publishing. WARN is a note. Full details are in data/validation.json.', 'flat text') + '</details>';
    }).catch(e => { $('#checks').innerHTML = `<p class="err">Could not load the validation report: ${esc(e.message)}</p>`; });
  }

  // ------------------------------------------------------------------ KPIs, findings and health
  const tone = v => v > 0 ? 'up' : v < 0 ? 'down' : '';
  const delta = (v, f, label, neutral) => `<span class="sub"><span class="${neutral ? '' : tone(v)}">${v == null ? 'n/a' : f(v)}</span> ${label}</span>`;
  function kpis() {
    const k = D.kpis, m = D.meta, p = v => (v > 0 ? '+' : '') + v.toFixed(1) + '%', pp = v => (v > 0 ? '+' : '') + v.toFixed(1) + ' pts', n = v => (v > 0 ? '+' : '') + int.format(v), u = v => plus(v, 'usd');
    const cards = [
      ['Total value', fmt(k.value.value, 'usd'), delta(k.value.d7, p, '7D') + delta(k.value.d30, p, '30D')],
      ['Net issuance, 30 days', plus(k.net_issuance_30d.value, 'usd'), delta(k.net_issuance_30d.w7, u, 'last 7D') + delta(k.net_issuance_30d.prev, u, 'prior 30D')],
      ['Assets above $1,000', int.format(k.assets.value), delta(k.assets.d7, n, '7D') + delta(k.assets.d30, n, '30D')],
      ['Addresses holding at least $1', int.format(k.holders.value), delta(k.holders.d7, n, '7D') + delta(k.holders.d30, n, '30D')],
      [`Largest asset, ${esc(k.largest_share.name)}`, fmt(k.largest_share.value, 'pct'), delta(k.largest_share.d7, pp, '7D', true) + delta(k.largest_share.d30, pp, '30D', true)],
      ['Moved between holders, 30 days', fmt(k.transfers_30d.value, 'usd'), `<span class="sub">${fmt(k.transfers_30d.w7, 'usd')} last 7D</span><span class="sub">${fmt(k.transfers_30d.prev, 'usd')} prior 30D</span>`],
    ];
    $('#kpis').innerHTML = cards.map(([t, v, s]) => `<div class="kpi"><h2>${t}</h2><div class="v">${v}</div><div class="subs">${s}</div></div>`).join('');
    $('#through').textContent = m.last_complete_day;
    $('#coverage').innerHTML = `${k.assets.value} verified assets, about ${Math.round(m.coverage.pct)}% of the ${link(m.coverage.source, 'rwa.xyz total')} (${Math.round(m.coverage.pct_without_azx1)}% without AZX1), as of ${m.coverage.date}. Data through ${m.last_complete_day} UTC, updated ${m.generated_at.slice(0, 16).replace('T', ' ')} UTC.`;
  }
  function findings() { $('#findings').innerHTML = D.findings.rows.map(r => `<article class="finding"><h2>${esc(r.title)}</h2><p>${esc(r.text)}</p></article>`).join(''); }
  function health(h) {
    const el = $('#health');
    if (!h) { el.textContent = 'Health unknown'; return; }
    const age = (Date.now() - Date.parse(h.last_success || 0)) / 36e5;
    if (h.status !== 'ok') { el.className = 'pill bad'; el.textContent = 'Stale: last refresh failed'; }
    else if (age > 48) { el.className = 'pill bad'; el.textContent = `Stale: ${Math.floor(age / 24)} days old`; }
    else { el.className = 'pill ' + (h.warnings ? 'warn' : 'ok'); el.textContent = h.warnings ? `Checks passed, ${h.warnings} notes` : 'All checks passed'; }
    el.title = `Checked ${h.checked_at} UTC. Last success ${h.last_success || 'never'} UTC.`;
  }

  // ------------------------------------------------------------------ controls
  function seg(id, key, parse) {
    const g = $('#' + id);
    const sync = () => g.querySelectorAll('button').forEach(b => b.setAttribute('aria-checked', String(parse(b.dataset.v) === S[key])));
    g.addEventListener('click', e => { const b = e.target.closest('button'); if (!b) return; S[key] = parse(b.dataset.v); sync(); save(); renderAll(); });
    g.addEventListener('keydown', e => {
      if (!['ArrowLeft', 'ArrowRight'].includes(e.key)) return;
      const bs = [...g.querySelectorAll('button')], i = bs.indexOf(document.activeElement);
      const n = bs[(i + (e.key === 'ArrowRight' ? 1 : bs.length - 1)) % bs.length]; n.focus(); n.click();
    });
    sync();
  }
  function save() { try { localStorage.setItem('rwa-view', JSON.stringify({ range: S.range, grain: S.grain })); } catch (e) { /* private mode */ } }
  function restore() { try { const v = JSON.parse(localStorage.getItem('rwa-view') || '{}'); if ([0, 7, 30, 90, 365].includes(v.range)) S.range = v.range; if (['d', 'w', 'm'].includes(v.grain)) S.grain = v.grain; } catch (e) { /* ignore */ } }

  function theme() {
    const btn = $('#theme');
    const cur = () => document.documentElement.dataset.theme || (matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark');
    const label = () => btn.setAttribute('aria-label', cur() === 'dark' ? 'Switch to light theme' : 'Switch to dark theme');
    btn.addEventListener('click', () => {
      const t = cur() === 'dark' ? 'light' : 'dark';
      document.documentElement.dataset.theme = t;
      try { localStorage.setItem('theme', t); } catch (e) { /* ignore */ }
      label(); renderAll();
    });
    label();
  }

  function init() {
    restore();
    if (Q.has('grain') && ['d', 'w', 'm'].includes(Q.get('grain'))) S.grain = Q.get('grain');
    if (Q.has('range')) S.range = Number(Q.get('range')) || 0;
    const cat = $('#cat');
    if (Q.has('cat') && [...cat.options].some(o => o.value === Q.get('cat'))) S.cat = Q.get('cat');
    cat.value = S.cat;
    cat.addEventListener('change', () => { S.cat = cat.value; renderAll(); if (D.assets && $('#asset-t')) assetTable(); });
    seg('range', 'range', Number); seg('grain', 'grain', String);
    theme();
    Promise.all([load('meta'), load('kpis')]).then(kpis).catch(e => { $('#kpis').innerHTML = `<p class="err">Could not load data: ${esc(e.message)}</p>`; });
    load('findings').then(findings).catch(e => { $('#findings').innerHTML = `<p class="err">Could not load findings: ${esc(e.message)}</p>`; });
    fetch('data/health.json', { cache: 'no-cache' }).then(r => r.ok ? r.json() : null).then(health).catch(() => health(null));
    document.querySelectorAll('section.sec[data-files]').forEach(initSection);
    if (EAGER || !('IntersectionObserver' in window)) methodTables();
    else { const io = new IntersectionObserver(es => { if (es.some(e => e.isIntersecting)) { methodTables(); io.disconnect(); } }, { rootMargin: '400px 0px' }); io.observe($('#method')); }
    let rt; window.addEventListener('resize', () => { clearTimeout(rt); rt = setTimeout(() => { for (const r of charts.values()) if (r.u) r.u.setSize({ width: r.plotEl.clientWidth, height: height() }); }, 150); });
    if ('IntersectionObserver' in window) {
      const links = [...document.querySelectorAll('.nav a')];
      const so = new IntersectionObserver(es => es.forEach(e => { if (e.isIntersecting) links.forEach(a => a.toggleAttribute('aria-current', a.getAttribute('href') === '#' + e.target.id)); }), { rootMargin: '-40% 0px -55% 0px' });
      document.querySelectorAll('main section[id]').forEach(s => so.observe(s));
    }
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init); else init();
})();
