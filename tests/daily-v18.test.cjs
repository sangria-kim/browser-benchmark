const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const day = '2028-02-29';
const older = '2028-02-28';
const base = {
  day, browser: 'chrome', title: '탭 <설정>', original: 'Tab options', brief: '화면 정리',
  stage: '정식판', version: '159 / 158', platform: ['Windows', 'Android'],
  latest_version: '159', latest_platform: ['Android'], latest_is_target: true,
  collection_kind: '기능 변경', media: [],
  filter_evidence: [{version:'158', channel:'stable'}, {version:'159', channel:'beta'}],
};
const complete = (changes, total) =>
  ({status:'complete', change_count:changes, collected_feature_count:total});
function board(hash = '', savedLayout, api_topics = [], fixture, protocol = 'https:') {
  const handlers = {};
  const nodes = {};
  let focus;
  function node(id) {
    return nodes[id] ||= {
      id, dataset:{}, hidden:true, addEventListener(){}, select(){}, setAttribute(){},
      focus() { focus = id; }, closest() { return null; },
      querySelector(selector) { return node(selector); },
    };
  }
  node('daily-data').textContent = JSON.stringify(fixture || {
    drafts:[], issues:[], api_topics,
    cards:[
      {...base, id:'one'}, {...base, id:'two', browser:'edge', title:'메뉴', brief:'창 관리',
        original:'Menu', collection_kind:'근거 보강', stage:'단계 미확인'},
      {...base, id:'older', day:older},
      {...base, id:'archived', day:'2028-02-22', brief:base.title, delta:'원문 <발췌>'},
    ],
    daily_status:{
      [day]:{has_detail:true,...complete(1,2), browser_results:{chrome:complete(1,1), edge:complete(0,1)}},
      [older]:{has_detail:true,status:'incomplete', change_count:null,
        browser_results:{chrome:complete(1,1), edge:{status:'incomplete'}}},
      '2028-02-27':complete(0,0),
    },
  });
  const addEventListener = (event, fn) => { handlers[event] = fn; };
  const context = vm.createContext({
    location:{protocol, hash}, window:{addEventListener},
    localStorage:{getItem(){return savedLayout;},setItem(){}},
    document:{body:{dataset:{}}, getElementById:node, addEventListener, querySelector(){return null;}, querySelectorAll(){return [];}},
  });
  vm.runInContext(fs.readFileSync('dashboard/daily/app.js','utf8'), context);
  function input(id, value, event = 'input') {
    node(id).value = value;
    handlers[event]({target:node(id)});
  }
  function go(next) {
    context.location.hash = next;
    handlers.hashchange();
  }
  return {context, node, input, go, handlers, focus:()=>focus,
    panel:()=>node('panel').innerHTML, cards:()=>node('results').innerHTML};
}

test('board opens on all browsers and preserves explicit and legacy date routes', () => {
  const view = board();
  assert.match(view.panel(), /data-board-browser="all" aria-pressed="true"/);
  assert.equal(view.panel().match(/data-board-browser=/g).length, 9);
  assert.equal(view.panel().match(/<svg aria-hidden="true"/g).length, 9);
  assert.match(view.panel(), /기능 변경 1건 · 근거 보강 1건/);
  assert.match(view.panel(), /Edge<\/b><small>변경 0건/);
  assert.match(view.panel(), /Brave<\/b><small>대상 아님/);
  assert.match(view.cards(), /탭 &lt;설정&gt;/);
  assert.doesNotMatch(view.cards(), /목표 159|화면 정리|board-brief|board-tags/);
  assert.match(view.cards(), /<table [^>]*aria-label="기능 목록">/);
  assert.deepEqual([...view.cards().matchAll(/<th scope="col"[^>]*>([^<]+)</g)].map(m => m[1]),
    ['브라우저', '캡처', '제목', '플랫폼', '수집 날짜', '상태(확인 단계)']);
  assert.deepEqual(view.cards().match(/data-card="[^"]+"/g), ['data-card="one"', 'data-card="two"']);
  assert.equal(view.node('result-count').textContent, '목록 2건');
  assert.doesNotMatch(view.cards(), /data-card="older"/);
  assert.match(board('#board/updates/'+day).panel(), /data-board-browser="chrome" aria-pressed="true"/);
  view.go('#board/updates/'+day+'/edge');
  view.go('#board/updates/'+older);
  assert.match(view.panel(), /data-board-browser="edge" aria-pressed="true"/);
  assert.match(view.panel(), /조사 미완료/);
  view.go('#board/updates/2028-02-27/all');
  assert.match(view.panel(), /브라우저별 수집 상태 미확인/);
  assert.match(view.panel(), /Chrome<\/b><small>상태 미확인/);
});

test('board search intersects date, browser and same-row filters without changing receipts', () => {
  const view = board();
  for (const term of ['크롬', 'tab OPTIONS', '화면 정리', '탭', '기능 변경']) {
    view.input('board-query',term);
    assert.deepEqual(view.cards().match(/data-card="[^"]+"/g), ['data-card="one"']);
  }
  view.input('board-query','목표 159');
  assert.equal(view.node('result-count').textContent, '목록 2건');
  view.input('board-query','android');
  view.input('board-release','stable','change');
  view.input('board-version','version:159','change');
  assert.doesNotMatch(view.cards(), /data-card=/);
  assert.match(view.cards(), /조건에 맞는 기능이 없습니다/);
  view.input('board-version','version:158','change');
  assert.equal(view.node('result-count').textContent,'목록 2건');
  view.input('board-query','창 관리');
  view.go('#board/updates/'+day+'/chrome');
  assert.doesNotMatch(view.cards(), /data-card=/);
  assert.match(view.panel(), /기능 변경 1건/);
  view.go('#board/updates/'+day+'/all');
  assert.match(view.cards(), /data-card="two"/);
  assert.doesNotMatch(view.cards(), /data-card="one"/);
  view.go('#board/updates/'+older+'/all');
  assert.doesNotMatch(view.cards(), /data-card=/);
  view.input('board-query','');
  assert.match(view.cards(), /data-card="older"/);
});

test('board search includes displayed platforms and preserves target searches', () => {
  const {context} = board();
  const card = {...base, targets:{Windows:{version:'159'}}, platform:['미확인']};
  assert.equal(context.boardMatches(card, '미확인'), true);
  assert.equal(context.boardMatches(card, '목표 windows'), true);
  const multiple = {...card, platform:['Windows', 'Android']};
  assert.equal(context.boardMatches(multiple, 'windows / android'), true);
});

test('calendar starts Monday and distinguishes incomplete, verified zero and unpublished dates', () => {
  const {context} = board();
  const html = context.calendarCells('2028-02-01',day,older);
  assert.equal(html.match(/data-date=/g).length,42);
  assert.match(html,/^<button data-date="2028-01-31"/);
  assert.equal(html.match(/tabindex="0"/g).length,1);
  assert.equal(html.match(/<i><\/i>/g).length,2);
  assert.match(html,/2028-02-28 · 오늘 · 조사 미완료 · 확인된 변경 1건/);
  assert.match(html,/2028-02-29 · 변경 1건" aria-pressed="true"/);
  assert.match(html,/2028-02-27 · 변경 0건/);
  assert.match(html,/2028-02-26 · 미반영/);
  assert.equal(context.calendarShift('2028-12-01',1),'2029-01-01');
  assert.equal(context.calendarShift('2028-01-01',-1),'2027-12-01');
});

test('header shows only the brand and stale layout preferences cannot hide the board', () => {
  const header = fs.readFileSync('dashboard/daily/page.html','utf8').match(/<header[\s\S]*?<\/header>/)[0];
  assert.equal(header.replace(/<[^>]+>/g, '').trim(), 'BrowserBenchmark');
  assert.doesNotMatch(header, /<nav|<a |<button/);
  const view = board('', 'observatory');
  assert.match(view.panel(), /id="board-day"/);
  view.go('#observatory/updates/'+day);
  assert.equal(view.context.document.body.dataset.layout, 'observatory');
});

test('mobile captures link stays in the board filters across date and browser changes', () => {
  const view = board();
  const check = () => {
    const filters = view.panel().match(/<div class="board-filters">[\s\S]*?<\/div>/)[0];
    assert.match(filters, /<a class="mobile-capture-link" href="mobile-captures\/2026-12\/index.html">모바일 실기 캡처 ↗<\/a>/);
    assert.equal(view.panel().match(/class="mobile-capture-link"/g).length, 1);
    assert.match(filters, /id="result-count" role="status"/);
  };
  check();
  view.go('#board/updates/'+older+'/edge');
  check();
  const offline = board('', undefined, [], undefined, 'file:');
  assert.match(offline.panel(), /href="https:\/\/sangria-kim\.github\.io\/browser-benchmark\/mobile-captures\/2026-12\/index.html"/);
});

test('day and Today clicks commit immediately and keep the current browser', () => {
  const view = board('#board/updates/'+day+'/chrome');
  const {context, node, handlers} = view;
  context.calendarClick(node('board-day'));
  const cell = {
    dataset:{date:older},
    closest(selector) { return selector === 'a,button' || selector.includes('#calendar') ? this : null; },
  };
  handlers.click({target:cell});
  assert.equal(node('calendar').hidden,true);
  assert.equal(context.location.hash,'#board/updates/'+older+'/chrome');
  handlers.hashchange();
  assert.match(view.panel(), /2028-02-28/);
  assert.match(view.panel(), /수집 완료 · 기능 변경 1건/);
  assert.match(view.cards(), /data-card="older"/);
  assert.equal(node('result-count').textContent,'목록 1건');
  context.calendarClick(node('board-day'));
  context.calendarClick(node('calendar-today'));
  assert.equal(node('calendar').hidden,true);
  assert.equal(context.location.hash,'#board/updates/'+context.todayKST()+'/chrome');
});

test('Enter commits a typed day and refreshes the receipt, tabs and results', () => {
  const view = board();
  const {context, node, input, handlers} = view;
  context.calendarClick(node('board-day'));
  input('calendar-date','2028-02-27');
  assert.equal(context.location.hash,'');
  handlers.keydown({key:'Enter',target:node('calendar-date'),preventDefault(){}});
  assert.equal(context.location.hash,'#board/updates/2028-02-27/all');
  handlers.hashchange();
  assert.match(view.panel(), /기능 변경 없음/);
  assert.match(view.panel(), /전체<\/b><small>변경 0건/);
  assert.equal(node('result-count').textContent,'목록 0건');
  assert.match(view.cards(), /이 날짜에 표시할 기능이 없습니다/);
  assert.doesNotMatch(view.cards(), /data-card=/);
});

test('calendar navigation and typed edits can be cancelled before confirmation', () => {
  const view = board();
  const {context, node, input, handlers} = view;
  const click = id => context.calendarClick(node(id));
  click('board-day');
  assert.equal(view.focus(),'calendar-date');
  input('calendar-date',older);
  click('calendar-cancel');
  assert.equal(view.focus(),'board-day');
  assert.equal(context.location.hash,'');
  click('board-day');
  handlers.keydown({target:{dataset:{date:day}},key:'ArrowRight',preventDefault(){}});
  assert.equal(view.focus(),'[data-date="2028-03-01"]');
  handlers.keydown({key:'Escape',preventDefault(){}});
  assert.equal(node('calendar').hidden,true);
  click('board-day');
  input('calendar-date',older);
  handlers.click({target:node('outside')});
  assert.equal(node('calendar').hidden,true);
  assert.equal(context.location.hash,'');
  click('board-day');
  for (const invalid of ['2028-02-30','2027-02-29','2028-2-1','2028-02-01x','0000-01-01','']) {
    input('calendar-date',invalid);
    click('calendar-apply');
    assert.equal(node('calendar-date').value,day);
    assert.equal(context.location.hash,'');
  }
  input('calendar-date','2032-02-29');
  assert.equal(context.location.hash,'');
  click('calendar-apply');
  assert.equal(context.location.hash,'#board/updates/2032-02-29/all');
});

test('archived cards can be found without presenting them as verified daily changes', () => {
  const view = board('#board/updates/2028-02-22/all');
  assert.match(view.panel(), /결과 미반영 · 보관 카드 1건/);
  assert.match(view.panel(), /Chrome<\/b><small>보관 카드 1건/);
  assert.match(view.panel(), /Safari<\/b><small>미반영/);
  assert.doesNotMatch(view.panel(), /수집 완료|변경 1건/);
  const html = view.context.calendarCells('2028-02-01',day,older);
  assert.match(html,/2028-02-22 · 보관 카드 1건[^>]*>22<i class="archived">/);
  assert.equal(html.match(/<i><\/i>/g).length,2);
});

test('evidence excerpts remain searchable without rendering descriptions', () => {
  const view = board('#board/updates/2028-02-22/all');
  view.input('board-query','발췌');
  assert.match(view.cards(), /data-card="archived"/);
  assert.doesNotMatch(view.cards(), /발췌/);
  assert.equal(view.cards().match(/탭 &lt;설정&gt;/g).length,1);
});

test('version and release filters keep their evidence rules while the badge shows the recorded stage', () => {
  const view = board();
  const labels = {stable:'정식 채널', public:'모두 공개', beta:'베타 공개', gradual:'점진 공개',
    preview:'실험·프리뷰', unknown:'미확인'};
  for (const [key, label] of Object.entries(labels)) {
    assert.ok(view.panel().includes(`<option value="${key}">${label}</option>`));
  }
  view.input('board-version','version:158','change');
  assert.match(view.cards(), /board-badge published">정식판</);
  view.input('board-version','version:159','change');
  assert.match(view.cards(), /board-badge published">정식판</);
  assert.match(view.cards(), /board-badge pending">단계 미확인</);
  assert.match(view.cards(), /Windows \/ Android<\/td>/);
  view.input('board-release','stable','change');
  assert.equal(view.node('result-count').textContent, '목록 0건');
  view.input('board-version','','change');
  assert.match(view.cards(), /board-badge published">정식판</);
  assert.equal(view.node('result-count').textContent, '목록 2건');
  const badge = stage => view.context.boardBadge({stage});
  assert.match(badge('원천 문서 · 베타'), /published">원천 문서 · 베타</);
  assert.match(badge('베타 / 정식판'), /published">베타 \/ 정식판</);
  assert.match(badge('정식판 / 미리보기'), /pending">정식판 \/ 미리보기</);
  assert.match(badge('정식판 내 초기 미리보기'), /pending">정식판 내 초기 미리보기</);
  assert.match(badge('소스 실험'), /pending">소스 실험</);
  assert.match(badge(), /pending">미확인</);
});

test('API topics stay in receipts but never reach cards, search, tabs or the calendar', () => {
  const view = board('#board/updates/'+day+'/all', undefined, ['one', 'two', 'older', 'archived']);
  assert.equal(view.node('result-count').textContent,'목록 0건');
  assert.doesNotMatch(view.cards(), /data-card=/);
  assert.match(view.panel(), /Chrome<\/b><small>변경 0건/);
  assert.doesNotMatch(view.panel(), /근거 보강 1건|기능 변경 1건|문서 158/);
  view.input('board-query','Tab options');
  assert.equal(view.node('result-count').textContent,'목록 0건');
  const cells=vm.runInContext("calendarCells('2028-02-01', '"+day+"', '2028-03-01')",view.context);
  assert.match(cells,/2028-02-29 · 변경 0건/);
  assert.match(cells,/2028-02-28 · 조사 미완료"/);
  assert.doesNotMatch(cells,/보관 카드 1건|확인된 변경 1건/);
  assert.equal(vm.runInContext("data.daily_status['"+day+"'].collected_feature_count",view.context),2);
  view.go('#observatory/updates/'+day);
  assert.equal(view.node('result-count').textContent,'카드 0건');
  assert.equal(vm.runInContext("byId.has('one')",view.context),false);
});

test('visible evidence counts remain separate from visible changes and search', () => {
  const view = board('#board/updates/'+day+'/all', undefined, ['one']);
  assert.match(view.panel(),/기능 변경 없음 · 근거 보강 1건/);
  assert.equal(view.node('result-count').textContent,'목록 1건');
  view.input('board-query','Tab options');
  assert.equal(view.node('result-count').textContent,'목록 0건');
  view.input('board-query','Menu');
  assert.equal(view.node('result-count').textContent,'목록 1건');
  assert.match(view.cards(),/data-card="two"/);
});

test('API search retains mixed features and excludes returned URLs from date and browser counts', () => {
  const fixture = {
    drafts:[], issues:[], api_topics:['icons'],
    cards:[
      {...base,id:'icons',title:'아이콘 URL 임시 서명 링크 전환',delta:'URLs returned by the Chrome Management API'},
      {...base,id:'toggle',title:'사이트별 확장 프로그램 접근 권한 전환 제안',delta:'toolbar menu and permissions API'},
      {...base,id:'xslt',browser:'edge',title:'브라우저 내장 XSLT 기본 비활성화',delta:'XSLTProcessor JavaScript API'},
    ],
    daily_status:{[day]:{has_detail:true,...complete(3,3),
      browser_results:{chrome:complete(2,2),edge:complete(1,1)}}},
  };
  const view = board('#board/updates/'+day+'/all', undefined, [], fixture);
  assert.match(view.panel(), /기능 변경 2건/);
  assert.match(view.panel(), /Chrome<\/b><small>변경 1건/);
  view.input('board-query','API');
  assert.equal(view.node('result-count').textContent,'목록 2건');
  assert.deepEqual(view.cards().match(/data-card="[^"]+"/g), ['data-card="toggle"', 'data-card="xslt"']);
  for (const term of ['Chrome Management API','아이콘 URL']) {
    view.input('board-query',term);
    assert.equal(view.node('result-count').textContent,'목록 0건');
  }
  assert.equal(vm.runInContext("data.daily_status['"+day+"'].change_count",view.context),3);
});
