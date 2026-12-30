'use strict';
const data = JSON.parse(document.getElementById('daily-data').textContent);
const $ = (id) => document.getElementById(id);
const esc = (value) =>
  String(value ?? '').replace(
    /[&<>"']/g,
    (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c],
  );
const brands = {
  chrome: ['Chrome', '크롬'],
  edge: ['Edge', '엣지'],
  firefox: ['Firefox', '파이어폭스'],
  safari: ['Safari', '사파리'],
  brave: ['Brave', '브레이브'],
  whale: ['웨일', 'Whale'],
  opera: ['Opera', '오페라'],
  vivaldi: ['Vivaldi', '비발디'],
};
const brand = (id) => brands[id]?.[0] || id;
const boardIcons = {
  all: ['#1d4bff', '<circle cx="7" cy="7" r="3"/><circle cx="17" cy="7" r="3"/><circle cx="7" cy="17" r="3"/><circle cx="17" cy="17" r="3"/>'],
  chrome: ['#f6c453', '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="3.5"/>'],
  safari: ['#1c6fc4', '<circle cx="12" cy="12" r="9"/><path d="M15.5 8.5 13 13l-4.5 2.5L11 11z" fill="currentColor" stroke="none"/>'],
  edge: ['#0e9b8a', '<path d="M20 12a8 8 0 1 1-2.3-5.6"/><path d="M20 4v5h-5"/>'],
  firefox: ['#e86a2a', '<path d="M12 3c2 3.5 6 5 6 10a6 6 0 1 1-12 0c0-2 1-3.5 2-5 .3 1.2 1 2 2 2.5C10 8 10.8 5.2 12 3z"/>'],
  whale: ['#2f56c4', '<path d="M3 15c3-6 8-9 13-8l3-2-1 4c1.5 3 .5 7-3 9-4.5 3-10 1.5-12-3z"/><circle cx="15.5" cy="11" r="1" fill="currentColor" stroke="none"/>'],
  brave: ['#fb542b', '<path d="M12 3l7 3v6c0 4.5-3 7.5-7 9-4-1.5-7-4.5-7-9V6z"/>'],
  opera: ['#e01e2b', '<ellipse cx="12" cy="12" rx="5" ry="9"/>'],
  vivaldi: ['#ef3939', '<path d="M4 5l8 14L20 5"/>'],
};
const boardName = (id) => id === 'all' ? '전체' : id === 'whale' ? 'Whale' : brand(id);
function boardIcon(id) {
  const [, shape] = boardIcons[id] || boardIcons.all;
  return `<span class="board-icon"><svg aria-hidden="true" viewBox="0 0 24 24" fill="none"
    stroke="currentColor" stroke-width="2">${shape}</svg></span>`;
}
const apiTopics = new Set(data.api_topics || []);
const visibleCards = data.cards.filter(c => !apiTopics.has(c.id));
const detailCards = [...visibleCards, ...(data.detail_cards || []).filter(c => !apiTopics.has(c.id))];
const byId = new Map(detailCards.map((c) => [c.id, c]));
for (const c of detailCards) {
  for (const source of c.related_sources || []) byId.set(source.id, source);
}
const byDay = new Map();
for (const c of visibleCards) {
  if (!byDay.has(c.day)) byDay.set(c.day, []);
  byDay.get(c.day).push(c);
}
// Preserve the raw receipts, including unknown totals on incomplete days.
// Project before search or browser filters so tabs and calendar share a baseline.
function displayStatus(day, receipt) {
  if (!receipt.has_detail) return receipt;
  const rows = byDay.get(day) || [];
  function totals(result, cards) {
    if (result.status !== 'complete' || result.change_count == null) return result;
    return {...result, change_count:cards.filter(c => c.collection_kind === '기능 변경').length,
      collected_feature_count:cards.length};
  }
  const results = Object.entries(receipt.browser_results).map(([id, result]) =>
    [id, totals(result, rows.filter(c => c.browser === id))]);
  return {...totals(receipt, rows), browser_results:Object.fromEntries(results)};
}
const dailyStatus = Object.fromEntries(Object.entries(data.daily_status || {}).map(
  ([day, receipt]) => [day, displayStatus(day, receipt)]));
const days = [...new Set([...byDay.keys(), ...Object.keys(dailyStatus)])].sort().reverse();
const editions = [...data.drafts, ...data.issues];
const issueDays = [...new Set(editions.map((i) => i.day))].sort().reverse();
const layoutNames = { board: '브라우저 보드', observatory: '관측소' };
const sections = { updates: '기능 카드', letter: '뉴스레터' };
const weekday = (day) =>
  new Intl.DateTimeFormat('ko-KR', { weekday: 'short', timeZone: 'UTC' }).format(
    new Date(day + 'T00:00:00Z'),
  );
const dateText = (day) => day.slice(5, 7) + '월 ' + day.slice(8) + '일 (' + weekday(day) + ')';
const href = (layout, section, day, rev) =>
  '#' + [layout, section, day, ...(rev == null ? [] : [rev])].join('/');
const mark = (browser) =>
  '<span class="browser-name"><i class="dot ' + esc(browser) + '"></i>' + esc(brand(browser)) + '</span>';
const chip = (value) => '<span class="chip">' + esc(value) + '</span>';
const platformText = (card) => (card.platform || []).filter((value) => value?.trim()).join(' / ') || '미확인';
const stageText = (card) => card.stage?.trim() ? card.stage : '미확인';
function scopeLine(c) {
  const targets = Object.keys(c.targets || {});
  const platforms = targets.length ? ['목표 ' + targets.join(' / ')] : c.platform;
  return [c.version === '미확인' ? '버전 미확인' : c.version, ...(platforms || [])].join(' · ');
}
let state,
  query = '',
  browserFilter = '',
  missing = false,
  generated = '';
let boardVersion = '', boardRelease = '', boardQuery = '', lastBoardBrowser;
let opened = null,
  opener = null;

function validDay(value) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value) || value.startsWith('0000')) return false;
  const date = new Date(value + 'T00:00:00Z');
  return Number.isFinite(date.getTime()) && date.toISOString().slice(0, 10) === value;
}
function todayKST() {
  const fields = Object.fromEntries(new Intl.DateTimeFormat('en', {
    timeZone: 'Asia/Seoul', year: 'numeric', month: '2-digit', day: '2-digit',
  }).formatToParts(new Date()).map(({ type, value }) => [type, value]));
  return [fields.year, fields.month, fields.day].join('-');
}
function updateDays(today = todayKST()) {
  return [...new Set([today, state.day, ...days])].filter(Boolean).sort().reverse();
}
function parseRoute() {
  const [mode, tab, date, revision] = location.hash.slice(1).split('/');
  const layout = Object.hasOwn(layoutNames, mode) ? mode : 'board';
  const section = tab === 'letter' ? 'letter' : 'updates';
  const dates = section === 'letter' ? issueDays : days;
  const day = (section === 'updates' && validDay(date)) || dates.includes(date)
    ? date : dates[0];
  const issue =
    editions.find((i) => i.day === day && String(i.revision) === revision) ||
    editions.find((i) => i.day === day);
  // Keep old date-only bookmarks on Chrome until a browser is chosen.
  const browser = section === 'updates' && Object.hasOwn(boardIcons, revision)
    ? revision : validDay(date) ? lastBoardBrowser || 'chrome' : 'all';
  return { layout, section, day, issue, browser };
}
function navLink(url, label, active) {
  return '<a href="' + esc(url) + '"' + (active ? ' aria-current="page"' : '') + '>' + esc(label) + '</a>';
}
function mediaURL(value) {
  try {
    const u = new URL(value);
    return u.protocol === 'https:' && !u.username && !u.password ? u.href : '';
  } catch {
    return '';
  }
}
function external(url, label) {
  const safe = mediaURL(url);
  return safe
    ? '<a href="' + esc(safe) + '" target="_blank" rel="noopener noreferrer">' + esc(label) + ' ↗</a>'
    : '';
}
function sourceLink(value) {
  const url = new URL(value);
  const release = /^(?:www\.)?firefox\.com$/.test(url.hostname) &&
    url.pathname.match(/\/firefox\/(android\/|ios\/)?(\d+(?:\.\d+)*)(beta)?\/releasenotes\/?$/);
  if (!release) return external(value, url.hostname);
  const platform = { 'android/': ' Android', 'ios/': ' iOS' }[release[1]] || '';
  return external(value, `Firefox${platform} ${release[2]} ${release[3] ? '베타' : '정식판'} 릴리스 노트`);
}
const key = (c) => 'browser-benchmark:daily:media:' + c.id;
function localMedia(c) {
  try {
    const m = JSON.parse(localStorage.getItem(key(c)));
    return m && ['image', 'video'].includes(m.type) && mediaURL(m.url) ? m : null;
  } catch {
    return null;
  }
}
function evidenceMedia(card) {
  const items = [];
  for (const owner of [card, ...(card.related_sources || [])]) {
    for (const media of owner.media) items.push({ media, owner, local: false });
    const saved = localMedia(owner);
    if (saved) items.push({ media: saved, owner, local: true });
  }
  return items;
}
function capturedMedia(media) {
  return media.url?.startsWith('https://raw.githubusercontent.com/sangria-kim/browser-benchmark/main/dashboard/captured-media/');
}
function mediaLabel(c) {
  const item = evidenceMedia(c)[0];
  if (!item) return '화면 미확보';
  return (
    (item.owner.id === c.id ? '' : '원천 ') +
    (item.local ? '내 ' : capturedMedia(item.media) ? '직접 촬영 ' : '공식 ') +
    (item.media.type === 'video' ? '영상' : '화면')
  );
}
function archive() {
  const { layout, section, day, issue } = state;
  const issues = data.issues.filter((i) => !generated || i.generated === generated);
  const entries = section === 'updates' ? updateDays().map((d) => ({
    day: d, count: (byDay.get(d) || []).length,
  })) : issues;
  const option = (v, label, selected) =>
    '<option value="' + esc(v) + '"' + (selected ? ' selected' : '') + '>' + esc(label) + '</option>';
  const dates = entries.map((i) => {
    const active = i.day === day && (section === 'updates' || i.revision === issue?.revision);
    const url = href(layout, section, i.day, i.revision);
    const label = i.day + (i.revision > 1 ? ' · r' + i.revision : '');
    const receipt = dailyStatus[i.day];
    const status = !receipt ? '미반영' : receipt.status === 'incomplete' ? '조사 미완료' : '';
    const update = section === 'updates';
    const optionLabel = update && status ? label + ' · ' + status : label;
    const countLabel = !update ? i.count + '건'
      : [status, (i.count || !status) ? '카드 ' + i.count + '건' : ''].filter(Boolean).join(' · ');
    return { active, url, label, optionLabel, countLabel };
  });
  const group =
    section === 'letter'
      ? '<label class="generated">뉴스레터 생성일<select id="generated">' +
        option('', '모든 생성일', !generated) +
        [...new Set(data.issues.map((i) => i.generated))]
          .sort()
          .reverse()
          .map((d) => option(d, d, d === generated))
          .join('') +
        '</select></label>'
      : '';
  $('archive').innerHTML =
    '<h2>' +
    (section === 'updates' ? '수집일' : '뉴스레터 보관함') +
    '</h2>' +
    group +
    '<label class="compact-date">' +
    (section === 'letter' ? '호 선택' : '수집일 선택') +
    '<select id="compact-day">' +
    (section === 'letter' && issue && !issue.generated
      ? option(href(layout, section, day, issue.revision), day + ' · 발행 전', true)
      : '') +
    dates.map((i) => option(i.url, i.optionLabel, i.active)).join('') +
    '</select></label><nav class="dates" aria-label="날짜 선택">' +
    dates
      .map(
        (i) =>
          '<a href="' +
          i.url +
          '" ' +
          (i.active ? 'aria-current="date"' : '') +
          '><span>' +
          i.label +
          '</span><small>' +
          esc(i.countLabel) +
          '</small></a>',
      )
      .join('') +
    '</nav>';
}
function storyCard(c) {
  return (
    '<button type="button" class="story" data-card="' +
    esc(c.id) +
    '" aria-haspopup="dialog"><span class="card-line">' +
    mark(c.browser) +
    chip(c.stage) +
    '</span><strong>' +
    esc(c.title) +
    '</strong><span class="scope">' +
    esc(scopeLine(c)) +
    '</span><span class="card-foot"><span>' +
    (c.collection_kind === '근거 보강' ? '근거 보강 · ' : '') +
    mediaLabel(c) +
    '</span><span aria-hidden="true">↗</span></span></button>'
  );
}
function counts(rows) {
  const browsers = ['', ...new Set([...Object.keys(brands), ...rows.map((c) => c.browser)])];
  return (
    '<div class="tally" role="group" aria-label="브라우저 필터">' +
    browsers
      .map((id) => {
        const n = id ? rows.filter((c) => c.browser === id).length : rows.length;
        return (
          '<button data-browser="' +
          esc(id) +
          '" aria-pressed="' +
          (browserFilter === id) +
          '"><span>' +
          (id ? mark(id) : '전체') +
          '</span><b>' +
          n +
          '</b><small>건</small></button>'
        );
      })
      .join('') +
    '</div>'
  );
}
const releaseLabels = {
  public: '모두 공개', stable: '정식 채널', gradual: '점진 공개', beta: '베타 공개',
  preview: '실험·프리뷰', unknown: '미확인',
};
const isBoardUpdates = () => state.layout === 'board' && state.section === 'updates';
const featureVersion = (version) => version && version !== '미확인' && !version.startsWith('문서 ')
  ? 'version:' + version : 'unknown';
function releaseKeys(row) {
  const channel = row.channel || '';
  const rollout = (row.rollout_status || '').toLowerCase().replaceAll('_', ' ').trim();
  const keys = [];
  // The release channel and rollout scope can both describe the same evidence row.
  if (channel === 'stable' || channel === 'stable_and_beta') keys.push('stable');
  const beta = channel === 'beta' || channel === 'stable_and_beta' || /\bbeta\b|베타/.test(rollout);
  const preview = /experiment|preview|trial|실험|미리보기|프리뷰/.test(rollout) ||
    /^(developer|nightly|.*preview.*|experiment_source_main)$/.test(channel);
  const gradual = /gradual|progressive|staged|phased|rolling out|점진|순차/.test(rollout);
  if (beta) keys.push('beta');
  if (preview) keys.push('preview');
  if (gradual) keys.push('gradual');
  if (!beta && !preview && !gradual &&
      /^(general availability|generally available|fully rolled out|available to all|모두 공개|전체 공개)$/.test(rollout)) {
    keys.push('public');
  }
  return keys.length ? keys : ['unknown'];
}
function filterRows(card) {
  if (card.filter_evidence?.length) return card.filter_evidence.map((row) =>
    ({ version: featureVersion(row.version), release: releaseKeys(row) }));
  // Legacy source selections describe a document, not a verified feature version.
  const documentVersion = card.version?.startsWith('문서 ');
  const legacyChannel = { '정식판': 'stable', '베타': 'beta', '정식·베타': 'stable_and_beta',
    '개발자판': 'developer', '나이틀리': 'nightly', '소스 실험': 'experiment_source_main',
    '정식판 내 초기 미리보기': 'stable_browser_early_preview_feature',
    '정식판 · Windows 미리보기 필요': 'stable_browser_with_optional_windows_preview_update' }[
    (card.stage || '').replace(/^(과거 보강|초기 기준선|원천 문서) · /, '')
  ];
  return (documentVersion ? card.version.slice(3).split(' / ') : [card.version]).map((version) => ({
    version: documentVersion ? 'document:' + version : featureVersion(version),
    release: releaseKeys({ channel: legacyChannel }),
  }));
}
function allowedByBoardFilters(card) {
  return filterRows(card).some((row) => (!boardVersion || row.version === boardVersion) &&
    (!boardRelease || row.release.includes(boardRelease)));
}
function boardRows(browser = state.browser) {
  return (byDay.get(state.day) || []).filter((card) => browser === 'all' || card.browser === browser);
}
function archiveLabel(count) {
  return count ? '보관 카드 ' + count + '건' : '미반영';
}
function boardOutcome(browser = state.browser) {
  const receipt = dailyStatus[state.day];
  return browser === 'all' ? receipt : receipt?.browser_results?.[browser];
}
function boardReceiptText() {
  const receipt = dailyStatus[state.day];
  if (!receipt) {
    const count = boardRows().length;
    return '결과 미반영' + (count ? ' · ' + archiveLabel(count) : '');
  }
  const results = receipt.browser_results;
  if (state.browser !== 'all' && !results) return '브라우저별 수집 상태 미확인';
  const outcome = boardOutcome();
  if (!outcome) return '이 날짜의 일일 수집 대상 아님';
  if (outcome.status !== 'complete') return '조사 미완료 · 저장된 기능만 표시';
  if (outcome.change_count == null) return '변경 건수 미확인';
  const evidence = outcome.collected_feature_count - outcome.change_count;
  return '수집 완료 · ' + (outcome.change_count ? '기능 변경 ' + outcome.change_count + '건'
    : '기능 변경 없음') + (evidence > 0 ? ' · 근거 보강 ' + evidence + '건' : '') +
    (!results ? ' · 브라우저별 수집 상태 미확인' : '');
}
const choice = (val, label, selected) =>
  '<option value="' + esc(val) + '"' + (val === selected ? ' selected' : '') + '>' + esc(label) + '</option>';
function boardFilters(rows) {
  const values = rows.flatMap(filterRows);
  const versions = [...new Set(values.map((row) => row.version))].sort((a, b) =>
    a === 'unknown' ? (b === 'unknown' ? 0 : 1) : b === 'unknown' ? -1 :
      b.localeCompare(a, undefined, { numeric: true }));
  const releases = Object.keys(releaseLabels);
  if (!versions.includes(boardVersion)) boardVersion = '';
  const versionLabel = (value) => value === 'unknown' ? '미확인'
    : value.startsWith('document:') ? '문서 ' + value.slice(9) : value.slice(8);
  const captureHref = location.protocol === 'file:'
    ? 'https://sangria-kim.github.io/browser-benchmark/mobile-captures/2026-12/index.html'
    : 'mobile-captures/2026-12/index.html';
  return '<div class="board-filters">' +
    '<label>공개 상태<select id="board-release">' + choice('', '모든 상태', boardRelease) +
      releases.map((value) => choice(value, releaseLabels[value], boardRelease)).join('') + '</select></label>' +
    '<label>버전<select id="board-version">' + choice('', '모든 버전', boardVersion) +
      versions.map((value) => choice(value, versionLabel(value), boardVersion)).join('') + '</select></label>' +
    '<a class="mobile-capture-link" href="' + captureHref + '">모바일 실기 캡처 ↗</a>' +
    '<span id="result-count" role="status"></span></div>';
}
function boardTabs() {
  return Object.entries(boardIcons).map(([id, [color]]) => {
    const outcome = boardOutcome(id);
    const text = !dailyStatus[state.day] ? archiveLabel(boardRows(id).length)
      : !outcome ? (dailyStatus[state.day].browser_results ? '대상 아님' : '상태 미확인')
      : outcome.status !== 'complete' ? '조사 미완료'
      : outcome.change_count == null ? '건수 미확인' : '변경 ' + outcome.change_count + '건';
    return `<button data-board-browser="${id}" aria-pressed="${id === state.browser}" style="--brand:${color}">
      ${boardIcon(id)}<b>${boardName(id)}</b><small>${text}</small></button>`;
  }).join('');
}
function boardUpdates() {
  const day = state.day;
  const label = day + ' (' + weekday(day) + ')' + (day === todayKST() ? ' · 오늘' : '');
  $('panel').innerHTML = `
    <div class="board-heading">
      <div><p>${day.slice(0, 4)}년 ${dateText(day)} · ${esc(boardReceiptText())}</p>
        <h1>브라우저 변경 현황</h1></div>
      <div class="board-tools">
        <button id="board-day" aria-haspopup="dialog" aria-expanded="false" aria-controls="calendar"
          aria-label="수집일 · 한국시간 ${label}">📅 ${day}</button>
        <div id="calendar" role="dialog" aria-label="수집일 선택 · 한국시간" hidden></div>
        <input id="board-query" type="search" aria-label="기능 검색" placeholder="🔍 기능 검색…" value="${esc(boardQuery)}">
      </div>
    </div>
    <div class="board-tabs" role="group" aria-label="브라우저 선택">${boardTabs()}</div>
    ${boardFilters(boardRows())}<div id="results"></div>`;
  results();
}
let calendarMonth, calendarDraft;
function calendarShift(day, months, days = 0) {
  const date = new Date(day + 'T00:00:00Z');
  date.setUTCMonth(date.getUTCMonth() + months, date.getUTCDate() + days);
  return date.getUTCFullYear() > 0 && date.getUTCFullYear() <= 9999 ? date.toISOString().slice(0, 10) : '';
}
function calendarCells(month, draft, today) {
  const offset = (new Date(month + 'T00:00:00Z').getUTCDay() + 6) % 7;
  return Array.from({ length: 42 }, (_, index) => {
    const day = calendarShift(month, 0, index - offset);
    if (!day) return '<span></span>';
    const receipt = dailyStatus[day];
    // An unfinished day may already contain changes verified for individual browsers.
    const partial = Object.values(receipt?.browser_results || {}).reduce((sum, result) =>
      sum + (result.status === 'complete' ? result.change_count || 0 : 0), 0);
    const count = receipt?.change_count ?? partial;
    const archived = !receipt && byDay.get(day)?.length;
    const status = !receipt ? archiveLabel(archived) : receipt.change_count != null ? '변경 ' + count + '건'
      : '조사 미완료' + (count ? ' · 확인된 변경 ' + count + '건' : '');
    const label = day + (day === today ? ' · 오늘' : '') + ' · ' + status;
    const marker = count > 0 ? '<i></i>' : archived ? '<i class="archived"></i>' : '';
    const selected = day === draft;
    const other = day.slice(0, 7) !== month.slice(0, 7);
    const focusable = draft.slice(0, 7) === month.slice(0, 7) ? selected : day === month;
    return `<button data-date="${day}" aria-label="${label}" aria-pressed="${selected}"
      ${day === today ? 'aria-current="date"' : ''} tabindex="${focusable ? 0 : -1}"
      class="${other ? 'other' : ''}">${Number(day.slice(8))}${marker}</button>`;
  }).join('');
}
function drawCalendar(month, focusDay) {
  calendarMonth = month.slice(0, 7) + '-01';
  $('calendar-month').textContent = month.slice(0, 4) + '년 ' + Number(month.slice(5, 7)) + '월';
  $('calendar-days').innerHTML = calendarCells(calendarMonth, calendarDraft, todayKST());
  if (focusDay) {
    const grid = $('calendar-days');
    grid.querySelector('[tabindex="0"]').tabIndex = -1;
    const day = grid.querySelector(`[data-date="${focusDay}"]`);
    day.tabIndex = 0;
    day.focus();
  }
}
function setCalendarDraft(day) {
  calendarDraft = day;
  $('calendar-date').value = day;
  drawCalendar(day);
}
function applyCalendarDate(day) {
  if (!validDay(day)) {
    setCalendarDraft(state.day);
    $('calendar-date').focus();
    $('calendar-date').select();
    return;
  }
  closeCalendar();
  if (day !== state.day) location.hash = href('board', 'updates', day, state.browser);
}
function closeCalendar(restore = true) {
  $('calendar').hidden = true;
  $('board-day').setAttribute('aria-expanded', 'false');
  if (restore) $('board-day').focus();
}
function calendarClick(button) {
  const calendar = $('calendar');
  if (button.id === 'board-day') {
    if (!calendar.hidden) return closeCalendar();
    calendar.innerHTML = $('calendar-template').innerHTML;
    calendar.hidden = false;
    button.setAttribute('aria-expanded', 'true');
    setCalendarDraft(state.day);
    $('calendar-date').focus();
    $('calendar-date').select();
  } else if (button.dataset.month) {
    const month = calendarShift(calendarMonth, Number(button.dataset.month));
    if (month) drawCalendar(month);
  } else if (button.dataset.date) applyCalendarDate(button.dataset.date);
  else if (button.id === 'calendar-today') applyCalendarDate(todayKST());
  else if (button.id === 'calendar-cancel') closeCalendar();
  else if (button.id === 'calendar-apply') applyCalendarDate($('calendar-date').value);
}
document.addEventListener('keydown', (e) => {
  if (!$('calendar') || $('calendar').hidden) return;
  if (e.key === 'Enter' && e.target.id === 'calendar-date' && !e.isComposing) {
    e.preventDefault();
    applyCalendarDate(e.target.value);
    return;
  }
  if (e.key === 'Escape') {
    e.preventDefault();
    closeCalendar();
    return;
  }
  const delta = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -7, ArrowDown: 7 }[e.key];
  if (!delta || !e.target.dataset.date) return;
  e.preventDefault();
  const day = calendarShift(e.target.dataset.date, 0, delta);
  if (day) drawCalendar(day, day);
});
document.addEventListener('focusin', (e) => {
  if ($('calendar') && !$('calendar').hidden && !e.target.closest('#calendar, #board-day')) closeCalendar(false);
});
function boardTags(c) {
  const latest = !boardVersion && !boardRelease && c.latest_version;
  const version = latest ? (c.latest_is_target ? '목표 ' : '') + latest : c.version;
  const targets = Object.keys(c.targets || {});
  const platforms = targets.length ? ['목표 ' + targets.join(' / ')] : latest ? c.latest_platform : c.platform;
  return [version === '미확인' ? '버전 미확인' : version, ...(platforms || [])].filter(Boolean);
}
function boardCapture(card) {
  const images = evidenceMedia(card).filter(({ local, media }) => !local && media.type === 'image');
  const src = images.map(({ media }) => archivedScreenshot(media.archive_path)).find(Boolean) ||
    images.map(({ media }) => mediaURL(media.url)).find(Boolean);
  const image = src
    ? `<img loading="lazy" src="${esc(src)}" alt="${esc(card.title)}" referrerpolicy="no-referrer">` : '';
  return `<span class="board-capture">${image}${boardIcon(card.browser)}</span>`;
}
document.addEventListener('error', (e) => {
  if (e.target.matches?.('.board-capture img')) e.target.remove();
}, true);

function boardBadge(card) {
  const label = stageText(card);
  const stage = label.trim().replace(/^(과거 보강|초기 기준선|원천 문서) · /, '');
  const tone = stage.split(/ \/ |·/).every(part => ['정식판', '베타', '정식'].includes(part))
    ? 'published' : 'pending';
  return `<span class="board-badge ${tone}">${esc(label)}</span>`;
}
function boardRow(c) {
  const [color] = boardIcons[c.browser] || boardIcons.all;
  return `<tr role="row">
    <td class="browser-cell" role="cell"><i aria-hidden="true" style="background:${color}"></i>${esc(boardName(c.browser))}</td>
    <td class="capture-cell" role="cell">${boardCapture(c)}</td>
    <td class="title-cell" role="cell"><button type="button" data-card="${esc(c.id)}" aria-haspopup="dialog">${esc(c.title)}</button></td>
    <td class="platform-cell" role="cell"><span class="board-cell-label" aria-hidden="true">플랫폼</span>${esc(platformText(c))}</td>
    <td class="date-cell" role="cell"><span class="board-cell-label" aria-hidden="true">수집 날짜</span><time datetime="${esc(c.day)}">${esc(c.day)}</time></td>
    <td class="status-cell" role="cell"><span class="board-cell-label" aria-hidden="true">상태(확인 단계)</span>${boardBadge(c)}</td>
  </tr>`;
}
function boardList(cards) {
  return `<table class="board-results" role="table" aria-label="기능 목록">
    <thead role="rowgroup"><tr role="row">
      <th scope="col" role="columnheader" class="browser-cell">브라우저</th>
      <th scope="col" role="columnheader" class="capture-cell">캡처</th>
      <th scope="col" role="columnheader">제목</th>
      <th scope="col" role="columnheader" class="platform-cell">플랫폼</th>
      <th scope="col" role="columnheader" class="date-cell">수집 날짜</th>
      <th scope="col" role="columnheader" class="status-cell">상태(확인 단계)</th>
    </tr></thead>
    <tbody role="rowgroup">${cards.map(boardRow).join('')}</tbody>
  </table>`;
}
function boardMatches(card, term) {
  return allowedByBoardFilters(card) && (!term ||
    [card.title, card.original, card.brief, card.delta, ...(brands[card.browser] || []), card.browser,
      ...boardTags(card), scopeLine(card), card.stage, card.collection_kind, platformText(card)]
      .join(' ').toLocaleLowerCase().includes(term));
}
function results() {
  if (isBoardUpdates()) {
    const rows = boardRows();
    const term = boardQuery.trim().toLocaleLowerCase();
    const found = rows.filter((card) => boardMatches(card, term));
    const outcome = boardOutcome();
    $('result-count').textContent = rows.length || outcome?.status === 'complete'
      ? '목록 ' + found.length + '건' : '';
    $('results').innerHTML = found.length
      ? boardList(found)
      : '<p class="empty">' + (term || boardVersion || boardRelease
        ? '조건에 맞는 기능이 없습니다.' : '이 날짜에 표시할 기능이 없습니다.') + '</p>';
    return;
  }
  const rows = byDay.get(state.day) || [];
  const term = query.trim().toLocaleLowerCase();
  const found = rows.filter(
    (c) =>
      (!browserFilter || c.browser === browserFilter) &&
      (!missing || !evidenceMedia(c).length) &&
      [c.title, c.original, c.browser, ...(brands[c.browser] || []), scopeLine(c), c.stage]
        .join(' ')
        .toLocaleLowerCase()
        .includes(term),
  );
  $('result-count').textContent =
    rows.length === found.length
      ? '카드 ' + rows.length + '건'
      : '전체 ' + rows.length + '건 중 ' + found.length + '건';
  if (!found.length) {
    const receipt = dailyStatus[state.day];
    $('results').innerHTML = !rows.length && receipt
      ? '<p class="empty">' + (receipt.status === 'incomplete' ? '이 시점에 저장된 기능 카드가 없습니다.'
          : receipt.collected_feature_count === 0 ? '오늘 저장된 기능 카드가 없습니다.'
          : '이 날짜에는 개별 기능 카드 기록이 없습니다.') + '</p>'
      : '<p class="empty">조건에 맞는 기능 카드가 없습니다. <button data-reset>필터 초기화</button></p>';
  } else {
    $('results').innerHTML = '<div class="cards">' + found.map(storyCard).join('') + '</div>';
  }
}
function updates() {
  const rows = byDay.get(state.day) || [];
  const receipt = dailyStatus[state.day];
  const status = !receipt ? '결과 미반영' : receipt.status === 'incomplete'
    ? '조사 미완료 · 저장된 기능만 표시'
    : receipt.change_count === 0
      ? '수집 완료 · 오늘 업데이트 없음'
      : '수집 완료 · 기능 변경 ' + receipt.change_count + '건';
  const filters =
    '<div class="filters"><label class="search"><span aria-hidden="true">⌕</span><input id="query" type="search" aria-label="기능 카드 검색" placeholder="기능명, 브라우저, 플랫폼 검색" value="' +
    esc(query) +
    '"></label>' +
    '<label class="check"><input type="checkbox" id="missing" ' +
    (missing ? 'checked' : '') +
    '> 화면 미확보만</label></div>';
  $('panel').innerHTML =
    '<div class="section-title"><div><p class="kicker">DAILY UPDATES</p><h2>' +
    dateText(state.day) +
    ' 기능 변화</h2></div><span id="result-count" role="status"></span></div>' +
    (status ? '<p class="coverage">' + esc(status) + '</p>' : '') +
    counts(rows) +
    filters +
    '<div id="results"></div>';
  results();
}
function letter() {
  const i = state.issue;
  if (!i) {
    $('panel').textContent = '생성된 뉴스레터가 없습니다.';
    return;
  }
  const qs = [...new Set(i.stories.map((c) => c.question))].slice(0, 2);
  const lines = i.stories
    .map((c, n) => {
      const headline = byId.has(c.id)
        ? '<button data-card="' + esc(c.id) + '">' + esc(c.title) + '</button>'
        : esc(c.title);
      return (
        '<section class="news-item"><p>' +
        mark(c.browser) +
        ' · ' +
        esc(scopeLine(c)) +
        ' · ' +
        esc(c.stage) +
        '</p><h3>' +
        headline +
        '</h3>' +
        (n === 0 && c.brief ? '<p class="brief">' + esc(c.brief) + '</p>' : '') +
        '</section>'
      );
    })
    .join('');
  const completeness = { partial: '일부 완료', failed: '실패', unknown: '미확인', complete: '완료' };
  const note = i.completeness
    ? '수집 ' +
      (completeness[i.completeness.collection] || '미확인') +
      ' · 평가 ' +
      (completeness[i.completeness.evaluation] || '미확인')
    : '공개 자료 기준';
  const publication = i.generated ? '생성 ' + i.generated : '발행 전 미리보기';
  const emptyText = i.pending
    ? '한글 기능 제목을 편집하고 있습니다.'
    : '이 호에 연결된 기능 카드가 없습니다.';
  $('panel').innerHTML =
    '<div class="letter-tools"><span>' +
    esc(publication) +
    ' · 한국시간</span><button data-print>인쇄 / PDF</button></div><article class="letter"><header><p class="kicker">BROWSER BENCHMARK / DAILY BRIEF</p><h2>브라우저 데일리</h2><div class="issue-line"><b>' +
    esc(i.day) +
    '호' +
    (i.revision > 1 ? ' · r' + i.revision : '') +
    '</b><span>수집 카드 ' +
    i.count +
    '건 · 주요 변화 ' +
    i.stories.length +
    '건' +
    (i.pending ? ' · 한글 제목 대기 ' + i.pending + '건' : '') +
    '</span></div></header>' +
    (lines || '<p class="empty">' + emptyText + '</p>') +
    (qs.length
      ? '<section class="questions"><h3>삼성 브라우저에서 짚어볼 점</h3>' +
        qs.map((q) => '<p>' + esc(q) + '</p>').join('') +
        '</section>'
      : '') +
    '<footer><span>' +
    esc(note) +
    ' · ' +
    esc(publication) +
    '</span><span>1 / 1</span></footer></article>';
}
function render() {
  state = parseRoute();
  const { layout, section, day, issue } = state;
  if (generated && section === 'letter' && issue?.generated !== generated) generated = '';
  document.body.dataset.layout = layout;
  document.body.dataset.section = section;
  const board = isBoardUpdates();
  if (board) lastBoardBrowser = state.browser;
  $('archive').hidden = board;
  document.title = layoutNames[layout] + ' · ' + (board ? boardName(state.browser) : sections[section]) + ' · 브라우저 벤치마크';
  $('hero').innerHTML = board ? '' :
    layout === 'board'
      ? '<div class="hero-name"><p class="kicker">BROWSER BOARD</p><h1>브라우저 보드</h1><p>날짜별 브라우저 기능 변화와 공식 근거</p></div>'
      : '<div class="hero-name"><p class="kicker"><i class="signal"></i>BROWSER OBSERVATORY</p><h1>브라우저의 변화, <span>한눈에.</span></h1><p>날짜별 기능 업데이트와 공식 근거를 살펴보세요.</p></div>';
  $('switcher').innerHTML = board ? ''
    : '<nav aria-label="자료 보기">' +
    Object.entries(sections)
      .map(([id, label]) =>
        navLink(
          href(
            layout,
            id,
            ((id === 'updates' && validDay(day)) || issueDays.includes(day))
              ? day : (id === 'updates' ? days : issueDays)[0],
            layout === 'board' && id === 'updates' ? lastBoardBrowser : null,
          ),
          label,
          id === section,
        ),
      )
      .join('') +
    '</nav><span>KST · 한국시간</span>';
  if (!board) archive();
  else $('archive').innerHTML = '';
  if (!day) $('panel').textContent = '아직 수집된 자료가 없습니다.';
  else if (section === 'letter') letter();
  else if (board) boardUpdates();
  else updates();
}
function player(type, url, label) {
  return type === 'video'
    ? '<video src="' +
        esc(url) +
        '" controls preload="metadata" playsinline aria-label="' +
        esc(label) +
        '"></video>'
    : '<img src="' + esc(url) + '" alt="' + esc(label) + '" referrerpolicy="no-referrer">';
}
function archivedScreenshot(path) {
  return typeof path === 'string' &&
    /^official-screenshots\/[a-z][a-z0-9-]{0,31}\/[0-9a-f]{64}\.(png|jpg|webp)$/.test(path)
    ? path : '';
}
function originalLink(path, label) {
  const prefix =
    'https://github.com/sangria-kim/browser-benchmark/blob/' + encodeURIComponent(data.source.sha) + '/';
  return external(prefix + path.split('/').map(encodeURIComponent).join('/'), label);
}
function officialSearch(card) {
  const title = card.original || card.title;
  const platform = (card.platform || []).filter((value) => value && value !== '플랫폼 미확인');
  const query = [brand(card.browser), title, ...platform, 'official screenshot'].join(' ');
  return 'https://www.google.com/search?' + new URLSearchParams({ q: query });
}

const officialFields = ['source_url', 'reuse_url', 'credit', 'label', 'note'];
function officialInputURL(value) {
  return !/[\s\\\x00-\x1f\x7f]/.test(value) && /^https:\/\/[^/]/.test(value)
    ? mediaURL(value) : '';
}
function officialKind(bytes) {
  const prefix = Array.from(bytes.slice(0, 12));
  const starts = (pattern) => pattern.every((value, index) => value === prefix[index]);
  if (starts([137, 80, 78, 71, 13, 10, 26, 10])) return ['png', 'image/png'];
  if (starts([255, 216, 255]) && bytes.at(-2) === 255 && bytes.at(-1) === 217) return ['jpg', 'image/jpeg'];
  if (starts([82, 73, 70, 70]) && prefix.slice(8).join(',') === '87,69,66,80') return ['webp', 'image/webp'];
  throw new Error('PNG, JPG 또는 WebP 이미지 파일만 추가할 수 있습니다.');
}
async function officialSubmission(card, values, file) {
  if (!file || !file.size || file.size > 2 * 1024 * 1024) {
    throw new Error('2 MiB 이하의 이미지 파일을 선택하세요.');
  }
  const fields = Object.fromEntries(officialFields.map((key) => [key, values[key].trim()]));
  if (!officialInputURL(fields.source_url) || !officialInputURL(fields.reuse_url)) {
    throw new Error('공개 HTTPS 원본 주소와 재게시 허가 주소를 입력하세요.');
  }
  if (!fields.credit || !fields.label || !fields.note) {
    throw new Error('출처 표기, 화면 설명과 적용 범위를 입력하세요.');
  }
  if (!globalThis.crypto?.subtle) throw new Error('HTTPS로 공개 보드를 열어 다시 시도하세요.');
  const content = await file.arrayBuffer();
  const bytes = new Uint8Array(content);
  const [ext, mime] = officialKind(bytes);
  const hash = new Uint8Array(await crypto.subtle.digest('SHA-256', content));
  const digest = Array.from(hash, (x) => x.toString(16).padStart(2, '0')).join('');
  let binary = '';
  for (let n = 0; n < bytes.length; n += 16384) {
    binary += String.fromCharCode(...bytes.subarray(n, n + 16384));
  }
  const image_base64 = btoa(binary);
  return { mime, submission: { version: 1, browser: card.browser, sha256: digest, ext,
    entry: { cards: [card.id], file: card.browser + '/' + digest + '.' + ext, ...fields }, image_base64 } };
}
function officialForm(card) {
  if (!/^[a-z][a-z0-9-]{0,31}$/.test(card.browser) ||
      !detailCards.some((item) => item.id === card.id)) return '';
  const source = (card.sources || []).find((url) => mediaURL(url));
  const help = 'https://github.com/sangria-kim/browser-benchmark/blob/main/dashboard/official-media/README.md#수동-추가';
  return '<details class="attach"><summary>공식 화면 수동 추가</summary><p>' +
    external(officialSearch(card), '공식 화면 찾기') + (source ? ' · ' + external(source, '공식 근거 열기') : '') +
    '</p><p>대상 카드: <code>' + esc(card.id) + '</code></p>' +
    '<form id="official-attach"><label>공식 화면 파일 (PNG, JPG, WebP · 2 MiB 이하)' +
    '<input type="file" name="image" accept=".png,.jpg,.jpeg,.webp,image/png,image/jpeg,image/webp" required></label>' +
    '<label>공식 원본 URL<input type="url" name="source_url" maxlength="2000" required></label>' +
    '<label>공개 재게시 허가 URL<input type="url" name="reuse_url" maxlength="2000" required></label>' +
    '<label>출처 표기<input name="credit" maxlength="300" required></label>' +
    '<label>화면 설명<input name="label" maxlength="300" required></label>' +
    '<label>적용 범위 (플랫폼·버전·단계, 모르면 미확인)<input name="note" maxlength="1000" required></label>' +
    '<label class="official-confirm"><input type="checkbox" required>공개 재게시가 허용되고 개인정보가 없음을 확인했습니다.</label>' +
    '<button type="submit">이미지 미리 보기</button><div id="official-preview" role="status"></div></form>' +
    '<p>이미지는 이 화면에서 전송되지 않습니다. 등록 파일을 내려받아 검토 후 GitHub PR에 반영하세요. ' +
    external(help, '등록 절차') + '</p></details>';
}

let officialPreviewRun = 0;
async function previewOfficial(form, card, box) {
  const run = ++officialPreviewRun;
  const live = () => box.isConnected && opened === card && run === officialPreviewRun;
  box.textContent = '파일 확인 중입니다.';
  try {
    const fields = Object.fromEntries(officialFields.map((key) => [key, form.elements[key].value]));
    const { mime, submission } = await officialSubmission(card, fields, form.elements.image.files[0]);
    if (!live()) return;
    const image = document.createElement('img');
    image.alt = submission.entry.label;
    image.src = 'data:' + mime + ';base64,' + submission.image_base64;
    try {
      await image.decode();
    } catch {
      throw new Error('이미지를 열 수 없습니다. 정상 이미지 파일을 선택하세요.');
    }
    if (!live()) return;
    const button = document.createElement('button');
    button.type = 'button';
    button.textContent = '등록 파일 내려받기';
    button.addEventListener('click', () => {
      if (!live()) return;
      const blob = new Blob([JSON.stringify(submission)], { type: 'application/json' });
      const address = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = address;
      link.download = 'official-media-' + submission.sha256.slice(0, 12) + '.json';
      link.click();
      setTimeout(() => URL.revokeObjectURL(address), 1000);
    });
    box.replaceChildren(image, button);
  } catch (error) {
    if (live()) box.textContent = error.message;
  }
}

function webtoonHTML(item) {
  const labels = { done: '작업 완료', todo: '작업 전', excluded: '작업 대상 아님' };
  const status = item && Object.hasOwn(labels, item.status) ? labels[item.status] : '기록 미연결';
  return '<h3>모찌 &amp; 푸딩 웹툰</h3>' + chip(status) +
    (item?.note ? '<p>' + esc(item.note) + '</p>' : '') +
    (item?.scope ? '<p>제작 범위 · ' + esc(item.scope) + '</p>' : '') +
    (item?.url ? external(item.url, '최종 웹툰 열기') : '');
}
function detailTime(value) {
  if (!value) return '미확인';
  if (validDay(value) || !Number.isFinite(Date.parse(value))) return esc(value);
  return esc(new Intl.DateTimeFormat('sv-SE', {
    timeZone: 'Asia/Seoul', dateStyle: 'short', timeStyle: 'short',
  }).format(new Date(value))) + ' KST';
}
function decisionHTML(c, context) {
  const labels = { selected: '분석 선정', watch: '관찰 중', pending_verification: '검증 대기', excluded: '분석 제외' };
  const status = Object.hasOwn(labels, context.status) ? labels[context.status] : '판단 기록 없음';
  const scope = c.collection_kind ? dailyStatus[c.day] : context.temporal_scope;
  const start = scope?.since || scope?.start;
  const period = start || scope?.cutoff ? detailTime(start) + ' ~ ' + detailTime(scope?.cutoff) : '기록 없음';
  return '<p>현재 판단 · ' + status + (context.assessed_at ? ' · ' + detailTime(context.assessed_at) : '') +
    '</p><p>수집 기간 · ' + period + '</p>' +
    (scope?.evidence_date ? '<p>근거 날짜 · ' + detailTime(scope.evidence_date) + '</p>' : '') +
    (scope?.reason ? '<p>' + esc(scope.reason) + '</p>' : '');
}
function observationHTML({ first_observed_at: first, observed_at: current }) {
  if (!first) return current ? '<p>근거 확인 · ' + detailTime(current) + '</p>' : '';
  return '<p>최초 수집 · ' + detailTime(first) + '</p>' +
    (Date.parse(current) > Date.parse(first) ? '<p>최근 재확인 · ' + detailTime(current) + '</p>' : '');
}
function comparisonHTML(c, context) {
  if (context.before == null && context.after == null) {
    const isEvent = Object.hasOwn(context, 'event_title');
    const title = isEvent ? context.event_title : c.original;
    const note = isEvent
      ? '<small>기록된 요약</small><pre>' + esc(c.original || '기록 없음') + '</pre>'
      : '<small>전후 비교</small><pre>별도 기록 없음</pre>';
    return '<div class="source-compare"><div><small>원제목</small><pre>' +
      esc(title || '기록 없음') + '</pre></div><div>' + note + '</div></div>';
  }
  const value = v => esc(typeof v === 'object' ? JSON.stringify(v, null, 2) : v);
  return '<div class="source-compare"><div><small>BEFORE · 변경 전</small><pre>' +
    value(context.before ?? '별도 변경 전 기록 없음') +
    '</pre></div><div><small>AFTER · 변경 후</small><pre>' +
    value(context.after ?? '별도 변경 후 기록 없음') + '</pre></div></div>';
}
function showDetails(c, button) {
  if (button) opener = button;
  opened = c;
  const context = data.card_context?.[c.id] || {};
  const local = localMedia(c);
  const media = evidenceMedia(c);
  const facts = [
    ['버전', c.version],
    ['플랫폼', platformText(c)],
    ['확인 단계', stageText(c)],
    ...(c.collection_kind ? [['수집 구분', c.collection_kind]] : []),
    ['실기 검증', c.device_test],
    ...(context.first_observed_at ? [] : [['수집일 (KST)', c.day]]),
    ['발표일', c.announced || '미확인'],
    ['적용일', c.effective || '미확인'],
  ];
  if (Object.keys(c.targets || {}).length) {
    facts.push([
      '확인된 플랫폼별 목표',
      Object.entries(c.targets)
        .map(([name, value]) => name + ' ' + value)
        .join(' / '),
    ]);
    facts.push(['출시 버전', '미확인']);
  }
  if (c.builds) facts.push(['빌드', c.builds]);
  const figures = media
    .map((item) => {
      const { media: m, owner } = item;
      const origin = item.local ? '이 브라우저에 저장한 자료' : capturedMedia(m) ? '직접 촬영 자료' : '공식 제품 자료';
      const archived = !item.local && m.type === 'image' && archivedScreenshot(m.archive_path);
      const scope =
        owner.id !== c.id || owner.media_version
          ? '원천 자료 · ' +
            brand(owner.browser) +
            ' · ' +
            (owner.media_version || owner.version) +
            ' · ' +
            platformText(owner) +
            ' · ' +
            owner.stage
          : '';
      const remove = item.local
        ? '<button type="button" data-remove="' + esc(owner.id) + '">이 브라우저의 등록 해제</button>'
        : '';
      return (
        '<figure>' +
        player(m.type, archived || m.url, m.label || owner.title) +
        '<figcaption>' +
        esc([scope, origin, m.note, archived && m.credit].filter(Boolean).join(' · ')) +
        ' · ' +
        external(m.url, '원본') +
        (archived ? ' · ' + external(m.reuse_url, '이용 조건') : '') +
        '</figcaption>' +
        remove +
        '</figure>'
      );
    })
    .join('');
  const attach =
    '<details class="attach"><summary>화면 자료 ' +
    (local ? '수정' : '추가') +
    '</summary><form id="attach"><label>자료 형식<select name="kind"><option value="image">이미지</option><option value="video">동영상</option></select></label><label>실제 화면 주소<input type="url" name="url" required placeholder="https://"></label><button>미리 보기</button><div id="candidate" role="status"></div></form><p>저장한 자료는 이 브라우저의 두 화면에서 볼 수 있습니다. 팀에 공유하려면 ' +
    external(
      'https://github.com/sangria-kim/browser-benchmark/blob/work/browser-benchmark/dashboard/README.md#화면-자료-보강',
      '공용 등록 안내',
    ) +
    '를 확인하세요. 카드 ID <code>' +
    esc(c.id) +
    '</code></p>' +
    '</details>';
  const records = c.records || [c.record];
  $('detail-body').innerHTML =
    '<p class="detail-brand">' +
    mark(c.browser) +
    ' ' +
    chip(stageText(c)) +
    '</p><h2 id="detail-title">' +
    esc(c.title) +
    '</h2><p class="detail-brief">' +
    esc(c.brief) +
    '</p>' +
    (c.title_pending
      ? '<p>' +
        external(
          'https://github.com/sangria-kim/browser-benchmark/blob/work/browser-benchmark/dashboard/daily/titles.json',
          '한글 제목 등록',
        ) +
        ' · <code>' +
        esc(c.title_id || c.id) +
        '</code></p>'
      : '') +
    '<div class="source-grid"><section><h3>보존된 원천 사실</h3>' +
    comparisonHTML(c, context) +
    (c.delta ? '<p>' + esc(c.delta) + '</p>' : '') +
    observationHTML(context) +
    '<dl>' +
    facts.map(([k, v]) => '<div><dt>' + esc(k) + '</dt><dd>' + esc(v) + '</dd></div>').join('') +
    '</dl>' +
    (c.condition ? '<p>' + esc(c.condition) + '</p>' : '') +
    '</section><section class="evidence"><h3>실제 예시 · 공식 화면</h3>' +
    (figures || '<p class="unavailable">실제 화면 미확보</p>') +
    webtoonHTML(context.webtoon) + officialForm(c) +
    (c.media.length ? '' : attach) +
    '</section></div>' +
    '<section class="detail-question"><h3>삼성 브라우저 검토 질문</h3><p>' +
    esc(c.title_pending ? '한글 요약과 함께 검토 질문을 정리할 예정입니다.' : c.question) +
    '</p></section><section class="detail-sources"><h3>판단 시점 · 수집 기간과 근거</h3>' +
    decisionHTML(c, context) +
    '<h4>공식 근거 · 원천 링크</h4><ul>' +
    c.sources.map((url) => '<li>' + sourceLink(url) + '</li>').join('') +
    records.map((path, n) =>
      '<li>' + originalLink(path, '수집 기록' + (records.length > 1 ? ' ' + (n + 1) : '')) + '</li>',
    ).join('') +
    '</ul></section>';
  if (!$('detail').open) $('detail').showModal();
  $('detail').scrollTop = 0;
  $('detail-body')
    .querySelectorAll('figure img, figure video')
    .forEach((el) => {
      const failed = () => {
        if (el.isConnected && !el.hidden) {
          el.hidden = true;
          el.after(document.createTextNode('자료를 불러오지 못했습니다. 원본 주소를 확인하세요.'));
        }
      };
      el.addEventListener('error', failed, { once: true });
      if (el.error || (el.tagName === 'IMG' && el.complete && !el.naturalWidth)) failed();
    });
}
function redrawAfterMedia(message) {
  const c = opened;
  if (state.section === 'updates') results();
  showDetails(c);
  $('detail-body')
    .querySelector('.evidence h3')
    .insertAdjacentHTML('afterend', '<p role="status">' + esc(message) + '</p>');
  $('detail').querySelector('button').focus({ preventScroll: true });
}
$('detail').addEventListener('close', () => {
  $('detail-body').replaceChildren();
  const old = opened;
  opened = null;
  const focus = opener?.isConnected
    ? opener
    : [...document.querySelectorAll('[data-card]')].find((el) => el.dataset.card === old?.id) ||
      $('query') ||
      $('content');
  focus.focus({ preventScroll: true });
});
$('detail').addEventListener('click', (e) => {
  if (e.target === $('detail')) $('detail').close();
  const remove = e.target.closest('[data-remove]');
  const owner =
    remove &&
    opened &&
    [opened, ...(opened.related_sources || [])].find((c) => c.id === remove.dataset.remove);
  if (owner) {
    try {
      localStorage.removeItem(key(owner));
      redrawAfterMedia('로컬 등록을 해제했습니다.');
    } catch {
      redrawAfterMedia('저장소에 접근할 수 없습니다. 브라우저 설정을 확인하세요.');
    }
  }
});
$('detail').addEventListener('submit', (e) => {
  if (e.target.id === 'official-attach' && opened) {
    e.preventDefault();
    if (e.target.reportValidity()) void previewOfficial(e.target, opened, $('official-preview'));
    return;
  }
  if (e.target.id !== 'attach') return;
  e.preventDefault();
  const form = e.target,
    c = opened,
    url = mediaURL(form.elements.url.value),
    type = form.elements.kind.value;
  const box = $('candidate');
  if (!url) {
    box.textContent = '사용자 정보가 없는 HTTPS 주소를 입력하세요.';
    return;
  }
  const el = document.createElement(type === 'video' ? 'video' : 'img');
  const save = document.createElement('button');
  save.type = 'button';
  save.textContent = '확인한 화면 저장';
  save.disabled = true;
  el.addEventListener(
    type === 'video' ? 'loadedmetadata' : 'load',
    () => {
      save.disabled = false;
    },
    { once: true },
  );
  el.addEventListener(
    'error',
    () => {
      if (el.parentElement === box) box.textContent = '자료를 열 수 없습니다. 형식과 주소를 확인하세요.';
    },
    { once: true },
  );
  if (type === 'video') {
    el.controls = true;
    el.preload = 'metadata';
  } else {
    el.alt = '등록할 실제 화면 미리 보기';
    el.referrerPolicy = 'no-referrer';
  }
  box.replaceChildren(el, save);
  el.src = url;
  save.onclick = () => {
    if (!box.isConnected || opened !== c) return;
    try {
      localStorage.setItem(key(c), JSON.stringify({ type, url }));
      redrawAfterMedia('이 브라우저에 저장했습니다.');
    } catch {
      box.textContent = '저장할 수 없습니다. 브라우저 저장소 설정을 확인하세요.';
    }
  };
});
document.addEventListener('input', (e) => {
  if (e.target.id === 'calendar-date' && validDay(e.target.value)) {
    calendarDraft = e.target.value;
    drawCalendar(calendarDraft);
  }
  if (e.target.id === 'board-query') {
    boardQuery = e.target.value;
    results();
  }
  if (e.target.id === 'query') {
    query = e.target.value;
    results();
  }
  if (e.target.closest('#official-attach')) {
    ++officialPreviewRun;
    $('official-preview')?.replaceChildren();
  }
  if (e.target.closest('#attach') && e.target.matches('input,select')) $('candidate')?.replaceChildren();
});
document.addEventListener('change', (e) => {
  if (e.target.id === 'compact-day') location.hash = e.target.value;
  if (e.target.id === 'generated') {
    generated = e.target.value;
    const issue = data.issues.find((i) => !generated || i.generated === generated);
    if (issue && generated && state.issue?.generated !== generated)
      location.hash = href(state.layout, 'letter', issue.day, issue.revision);
    else archive();
  }
  if (e.target.id === 'board-release') {
    boardRelease = e.target.value;
    results();
  }
  if (e.target.id === 'board-version') {
    boardVersion = e.target.value;
    results();
  }
  if (e.target.id === 'missing') {
    missing = e.target.checked;
    results();
  }
});
document.addEventListener('click', (e) => {
  if ($('calendar') && !$('calendar').hidden && !e.target.closest('#calendar, #board-day')) closeCalendar(false);
  if (e.target.closest('.skip')) {
    e.preventDefault();
    $('content').focus();
    return;
  }
  const el = e.target.closest('a,button') || e.target.closest('.board-results tbody tr')?.querySelector('[data-card]');
  if (!el) return;
  if (el.closest('#calendar, #board-day')) return calendarClick(el);
  if (el.dataset.boardBrowser) location.hash = href('board', 'updates', state.day, el.dataset.boardBrowser);
  if (el.dataset.card) {
    const c = byId.get(el.dataset.card);
    if (c) showDetails(c, el);
  }
  if (el.hasAttribute('data-print')) window.print();
  if (el.hasAttribute('data-browser')) {
    browserFilter = el.dataset.browser;
    document
      .querySelectorAll('[data-browser]')
      .forEach((b) => b.setAttribute('aria-pressed', String(b === el)));
    results();
  }
  if (el.hasAttribute('data-reset')) {
    missing = false;
    browserFilter = '';
    query = '';
    updates();
    $('query').focus();
  }
});
window.addEventListener('hashchange', () => {
  if ($('detail').open) $('detail').close();
  const old = state,
    next = parseRoute();
  if (old.day !== next.day) {
    query = '';
    browserFilter = '';
    missing = false;
  }
  if (old.browser !== next.browser && next.section === 'updates' && next.layout === 'board') {
    boardVersion = '';
    boardRelease = '';
  }
  render();
  const target = isBoardUpdates()
    ? old.browser !== state.browser ? '.board-tabs [aria-pressed="true"]' : '#board-day'
    : old.layout !== state.layout || old.section !== state.section
      ? '#switcher [aria-current]' : '.dates [aria-current]';
  const dest = document.querySelector(target);
  if (dest?.getClientRects().length) dest.focus({ preventScroll: true });
  else $('compact-day')?.focus({ preventScroll: true });
});
if (location.protocol === 'file:')
  document.querySelectorAll('.research-link').forEach((a) => {
    a.href = 'https://sangria-kim.github.io/browser-benchmark/?view=features';
  });
render();
