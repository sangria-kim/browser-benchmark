const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

function loadDaily(cards, stored = new Map(), daily_status = {}, extra = {}) {
  const node = {textContent:JSON.stringify({cards,issues:[],drafts:[],daily_status,...extra}),addEventListener(){}};
  const context = vm.createContext({
    URL,URLSearchParams,crypto:require('node:crypto').webcrypto,btoa,location:{protocol:'https:'},window:{addEventListener(){}},
    document:{getElementById:()=>node,addEventListener(){}},
    localStorage:{getItem:key=>stored.get(key)||null},
  });
  vm.runInContext(fs.readFileSync('dashboard/daily/app.js','utf8').replace(/render\(\);\s*$/,''),context);
  return context;
}

test('Firefox permission evidence distinguishes stable and beta and keeps both note anchors', () => {
  const context = loadDaily([]);
  const event = JSON.parse(fs.readFileSync('data/events/firefox-local-network-permissions-stable-160-20261110.json','utf8'));
  const links = event.sources.map(source => context.sourceLink(source.url || source));
  assert.match(links[0], /#note-792488"[^>]*>Firefox Android 160\.0 정식판 릴리스 노트/);
  assert.match(links[1], /#note-792402"[^>]*>Firefox 160\.0 베타 릴리스 노트/);
  assert.match(links[2], />support\.mozilla\.org ↗</);
});

test('merged source retains official and device-local evidence with its original identity', () => {
  const source = {
    id: 'source-before-merge', day: '2026-11-17', version: '문서 150', stage: '과거 보강',
    media: [{type:'image', url:'https://example.org/official.png'}],
  };
  const card = {id:'event-after-merge',day:source.day,media:[],related_sources:[source]};
  const stored = new Map([['browser-benchmark:daily:media:'+source.id,JSON.stringify({type:'video',url:'https://example.org/local.mp4'})]]);
  const context = loadDaily([card], stored);
  const result = vm.runInContext(`JSON.stringify({
    media:evidenceMedia(byId.get('event-after-merge')).map(i=>[i.owner.id,i.owner.version,i.local,i.media.type]),
    archive:byId.get('source-before-merge').stage,
    label:mediaLabel(byId.get('event-after-merge'))
  })`,context);
  assert.deepEqual(JSON.parse(result),{
    media:[[source.id,source.version,false,'image'],[source.id,source.version,true,'video']],
    archive:source.stage,label:'원천 공식 화면',
  });
});

test('board uses browser receipts and retains verified zero days without assigning zero outside scope', () => {
  const day = '2026-11-26', zero = '2026-11-27';
  const card = { id: 'f1', day, title: '탭 꾸미기', browser: 'edge', stage: '베타',
    platform: ['Windows'], version: '158', media: [], collection_kind: '근거 보강' };
  const context = loadDaily([card], new Map(), {
    [day]: { status:'incomplete', browser_results:{
      edge:{status:'incomplete'}, firefox:{status:'complete', change_count:0, collected_feature_count:0},
    } },
    [zero]: { status:'complete', browser_results:{
      edge:{status:'complete', change_count:0, collected_feature_count:1},
    } },
  });
  assert.equal(vm.runInContext('days[0]', context), zero);
  function render(boardDay, browser) {
    return vm.runInContext(`
      state={layout:'board',section:'updates',day:'${boardDay}',browser:'${browser}'};
      (()=>{ const nodes={}; const node=document.getElementById;
        document.getElementById=id=>nodes[id] ||= {};
        boardUpdates(); document.getElementById=node;
        return JSON.stringify(nodes);
      })();
    `, context);
  }
  assert.match(render(day,'edge'), /조사 미완료.*탭 꾸미기/);
  assert.doesNotMatch(render(day,'edge'), /근거 보강/);
  assert.match(render(day,'firefox'), /수집 완료 · 기능 변경 없음/);
  assert.match(render(zero,'edge'), /수집 완료 · 기능 변경 없음 · 근거 보강 1건/);
  assert.match(render(zero,'brave'), /일일 수집 대상 아님/);
  assert.doesNotMatch(render(zero,'brave'), /수집 완료/);
});

test('board preserves a requested unpublished date and does not show it as zero', () => {
  const context = loadDaily([], new Map(), {
    '2026-12-04': {status:'complete', browser_results:{
      chrome:{status:'complete',change_count:0,collected_feature_count:0},
    }},
    '2026-12-05': {status:'incomplete', browser_results:{
      chrome:{status:'complete',change_count:2,collected_feature_count:2},
      firefox:{status:'incomplete',change_count:null,collected_feature_count:null},
    }},
  });
  const data = vm.runInContext(`JSON.stringify((() => {
    const RealDate = Date;
    Date = class extends RealDate {
      constructor(...args) { super(...(args.length ? args : ['2026-12-05T15:05:00Z'])); }
    };
    const nodes = {};
    document.getElementById = id => nodes[id] ||= {};
    location.hash = '#board/updates/2026-12-06/chrome';
    state = parseRoute();
    boardUpdates();
    const absent = {day:state.day,label:nodes.panel.innerHTML,count:nodes['result-count'].textContent};
    location.hash = '#board/updates/2026-02-31/chrome';
    const fallback = parseRoute().day;
    state = {day:'2026-12-05', browser:'chrome'};
    const completeInPartial = boardReceiptText();
    state.browser = 'firefox';
    const incomplete = boardReceiptText();
    state = {day:'2026-12-04',browser:'chrome'};
    const zero = boardReceiptText();
    return {absent, fallback, completeInPartial, incomplete, zero, today:todayKST()};
  })())`, context);
  const {absent,fallback,completeInPartial,incomplete,zero,today} = JSON.parse(data);
  assert.equal(today,'2026-12-06');
  assert.equal(absent.day,today);
  assert.match(absent.label,/결과 미반영/);
  assert.match(absent.label,/2026-12-06 \(일\) · 오늘/);
  assert.equal(absent.count,'');
  assert.equal(fallback,'2026-12-05');
  assert.equal(completeInPartial,'수집 완료 · 기능 변경 2건');
  assert.match(incomplete,/조사 미완료/);
  assert.equal(zero,'수집 완료 · 기능 변경 없음');
});

test('observatory archive distinguishes unpublished, incomplete and zero days on both layouts', () => {
  const context = loadDaily([], new Map(), {
    '2026-12-04': {status:'complete', change_count:0, collected_feature_count:0},
    '2026-12-05': {status:'incomplete', change_count:null, collected_feature_count:null},
  }, {issues:[{day:'2026-12-04',revision:1,count:2,generated:'2026-12-04'}]});
  const result = JSON.parse(vm.runInContext(`JSON.stringify((() => {
    const RealDate = Date;
    Date = class extends RealDate {
      constructor(...args) { super(...(args.length ? args : ['2026-12-06T15:00:00Z'])); }
    };
    const nodes = {};
    document.getElementById = id => nodes[id] ||= {};
    location.hash = '#observatory/updates/2026-12-07';
    state = parseRoute();
    archive();
    const updates = nodes.archive.innerHTML;
    location.hash = '#observatory/letter/2026-12-04/1';
    state = parseRoute();
    archive();
    return {updates, letter:nodes.archive.innerHTML};
  })())`, context));
  assert.match(result.updates, /2026-12-07 · 미반영<[/]option>/);
  assert.match(result.updates, /2026-12-05 · 조사 미완료<[/]option>/);
  assert.match(result.updates, /2026-12-07<[/]span><small>미반영<[/]small>/);
  assert.match(result.updates, /2026-12-05<[/]span><small>조사 미완료<[/]small>/);
  assert.match(result.updates, /2026-12-04<[/]span><small>카드 0건<[/]small>/);
  assert.match(result.letter, /2026-12-04<[/]span><small>2건<[/]small>/);
});

test('board version and release are independent and must match the same evidence row', () => {
  const context = loadDaily([]);
  const actual = vm.runInContext(`JSON.stringify((() => {
    const mixed = { filter_evidence: [
      {version:'158', channel:'stable'}, {version:'159', channel:'beta'}
    ] };
    const select = (v, r, card = mixed) => {
      boardVersion = v; boardRelease = r; return allowedByBoardFilters(card);
    };
    const values = [select('', 'beta'), select('version:158', ''), select('version:158', 'beta'),
      select('version:159', 'beta'), select('', 'public'),
      select('', 'gradual', {filter_evidence:[{channel:'stable',rollout_status:'rolling_out'}]}),
      select('', 'preview', {filter_evidence:[{channel:'stable',rollout_status:'Experimental; rolling out'}]}),
      select('version:158', '', {version:'문서 158',stage:'원천 문서 · 베타'}),
      select('document:158', '', {version:'문서 158',stage:'원천 문서 · 베타'})];
    state={day:'2026-11-26',browser:'edge'};
    boardVersion = 'version:158'; boardRelease = 'beta';
    const both = boardFilters([mixed]);
    return [values, both.includes('version:159'), both.includes('value="stable"'), both.includes('disabled')];
  })())`, context);
  assert.deepEqual(JSON.parse(actual), [[true,true,false,true,false,true,true,false,true],true,true,false]);
});

test('board independently matches channel and rollout without assuming general availability', () => {
  const context = loadDaily([]);
  const cases = [
    [{channel:'beta', rollout_status:'gradual'}, ['beta','gradual']],
    [{channel:'stable', rollout_status:'phased'}, ['stable','gradual']],
    [{channel:'developer', rollout_status:'experimental; progressive rollout'}, ['preview','gradual']],
    [{channel:'stable', rollout_status:'fully rolled out'}, ['stable','public']],
    [{channel:'beta', rollout_status:'available to all'}, ['beta']],
    [{channel:'technology_preview', rollout_status:'available to all'}, ['preview']],
    [{channel:'stable_and_beta'}, ['stable','beta']],
    [{channel:'stable'}, ['stable']],
    [{}, ['unknown']],
  ];
  for (const [row, expected] of cases) assert.deepEqual(Array.from(context.releaseKeys(row)), expected);
});

test('a gradual beta card renders once and requires a version from the same matching row', () => {
  const day = '2026-11-28';
  const card = { id:'edge-password', browser:'edge', day, title:'강력한 비밀번호 제안 대화상자 개선',
    platform:['Windows'], version:'159.0.4402.7 / 158', stage:'베타', media:[],
    filter_evidence:[{version:'159.0.4402.7',channel:'beta',rollout_status:'gradual'},
      {version:'159.0.4402.7',channel:'stable',rollout_status:'gradual'},
      {version:'158',channel:'stable'}] };
  const context = loadDaily([card]);
  const results = vm.runInContext(`JSON.stringify((() => {
    state={layout:'board',section:'updates',day:'${day}',browser:'edge'};
    const nodes={}; document.getElementById=id=>nodes[id] ||= {};
    return [['version:159.0.4402.7','gradual'],['','beta'],
      ['version:158','gradual'],['','public']].map(([version,release]) => {
      boardVersion=version; boardRelease=release; results();
      return [nodes['result-count'].textContent,
        (nodes.results.innerHTML.match(/data-card="edge-password"/g) || []).length];
    });
  })())`, context);
  assert.deepEqual(JSON.parse(results), [['목록 1건', 1], ['목록 1건', 1], ['목록 0건', 0], ['목록 0건', 0]]);
});

test('board browser hashes do not replace newsletter revision hashes', () => {
  const day = '2026-11-26';
  const context = loadDaily([{id:'edge',day,browser:'edge'}], new Map(), {}, {
    issues:[{day,revision:2},{day,revision:1}],
  });
  context.location.hash = '#board/updates/' + day + '/edge';
  assert.equal(context.parseRoute().browser, 'edge');
  context.location.hash = '#board/updates/' + day;
  assert.equal(context.parseRoute().browser, 'chrome');
  context.location.hash = '#board/letter/' + day + '/1';
  assert.equal(context.parseRoute().issue.revision, 1);
});

test('newsletter keeps details for a legacy card hidden from the same-day board', () => {
  const day = '2026-11-26';
  const card = {id:'daily-edge', day, title:'아침 수집 기능', browser:'edge', media:[]};
  const story = {id:'editorial-edge', day, title:'편집 제목', browser:'edge',
    stage:'정식판', platform:['Windows'], version:'158', media:[], question:'질문'};
  const context = loadDaily([card], new Map(), {}, {
    detail_cards:[story], drafts:[{day,revision:0,stories:[story],count:1}],
  });
  const rendered = vm.runInContext(`
    state={issue:editions[0]};
    (()=>{ const nodes={}; document.getElementById=id=>nodes[id] ||= {};
      letter();
      return [nodes.panel.innerHTML, byDay.get('${day}').length, byId.get('editorial-edge').title];
    })();
  `, context);
  assert.match(rendered[0],/<button data-card="editorial-edge">편집 제목<\/button>/);
  assert.equal(rendered[1], 1);
  assert.equal(rendered[2], '편집 제목');
});

test('repository screenshots use constrained portable paths and link to their official origin', () => {
  const context = loadDaily([], new Map(), {}, {source:{sha:'0'.repeat(40)}});
  const path = 'official-screenshots/firefox/' + 'a'.repeat(64) + '.png';
  assert.equal(context.archivedScreenshot(path), path);
  for (const bad of ['/browser-benchmark/' + path, '//example.org/' + path,
                     'official-screenshots/firefox/../outside.png',
                     path.replace('.png', '.svg'), path + '?override']) {
    assert.equal(context.archivedScreenshot(bad), '');
  }
  assert.match(context.player('image', path, 'Widget picker'), /<img src="official-screenshots\/firefox\//);
  assert.match(context.external('https://example.org/source', '원본'), /href="https:\/\/example.org\/source"/);
  const detail = vm.runInContext(`
    (() => {
      const nodes = {};
      document.getElementById = id => nodes[id] ||= {open:true, querySelectorAll:()=>[]};
      showDetails({id:'test', browser:'firefox', platform:['Android'], stage:'정식판',
        version:'161', day:'2026-11-26', title:'Widget picker', record:'record.json', sources:[], media:[{
          type:'image', archive_path:'${path}', url:'https://example.org/source',
          reuse_url:'https://example.org/license', credit:'Publisher', label:'Widget picker',
        }]});
      return nodes['detail-body'].innerHTML;
    })()
  `, context);
  assert.ok(detail.includes('src="' + path + '"'));
  assert.match(detail, /https:\/\/example.org\/source/);
  assert.match(detail, /https:\/\/example.org\/license/);
  assert.match(detail, /Publisher/);
});

test('manual official media export binds the real image bytes to the exact card without uploading', async () => {
  const card = {id:'daily-2026-11-29-feature-widget',browser:'firefox', title:'위젯',
    original:'Widget picker', platform:['Android'], sources:['https://example.org/release']};
  const context = loadDaily([card]);
  assert.match(context.officialForm(card), /공식 화면 수동 추가/);
  assert.match(context.officialForm(card), /공식 근거 열기/);
  assert.equal(context.officialForm({...card,id:'unpublished-card'}),'');
  assert.equal(new URL(context.officialSearch(card)).searchParams.get('q'),
    'Firefox Widget picker Android official screenshot');
  const content = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aAioAAAAASUVORK5CYII=', 'base64');
  const file = {size: content.length, arrayBuffer:async () => new Uint8Array(content).buffer};
  const fields = {source_url:'https://example.org/image',reuse_url:'https://example.org/license',
    credit:'Publisher',label:'Picker',note:'Android'};
  const result = await context.officialSubmission(card, fields, file);
  const digest = require('node:crypto').createHash('sha256').update(content).digest('hex');
  assert.equal(result.mime, 'image/png');
  assert.equal(result.submission.entry.file, 'firefox/' + digest + '.png');
  assert.deepEqual(Array.from(result.submission.entry.cards), [card.id]);
  assert.deepEqual(Buffer.from(result.submission.image_base64,'base64'), content);
  await assert.rejects(context.officialSubmission(card,{...fields,reuse_url:'https://name@example.org'},file));
  await assert.rejects(context.officialSubmission(card,fields,{size:2*1024*1024+1}));
  await assert.rejects(context.officialSubmission(card,fields,{size:3,arrayBuffer:async()=>new Uint8Array([1,2,3]).buffer}));
});

test('daily row preserves column order and connects only its own details', () => {
  const day = '2026-12-23';
  const card = {id:'event-1', browser:'firefox', day, title:'단축키', original:'Source shortcut',
    stage:'베타', version:'161', platform:['macOS'], media:[], record:'data/events/event-1.json',
    sources:['https://www.firefox.com/en-US/firefox/161.0beta/releasenotes/']};
  const context = loadDaily([card], new Map(), {
    [day]:{start:'2026-11-23T07:00:00+09:00',cutoff:'2026-12-23T07:00:00+09:00'},
  }, {source:{sha:'1'.repeat(40)},card_context:{'event-1':{
    before:'기존 <조합>', after:'새 조합', status:'selected', assessed_at:'2026-11-17',
    webtoon:{status:'done',url:'https://www.notion.so/example',note:'완료 <확인>'},
    temporal_scope:{since:'2026-01-01',cutoff:'2026-11-19',evidence_date:'2026-11-09'},
  }}});
  const row = context.boardRow(card);
  assert.deepEqual([...row.matchAll(/<td class="([^"]+)"/g)].map(match => match[1]),
    ['browser-cell', 'capture-cell', 'title-cell', 'platform-cell', 'date-cell', 'status-cell']);
  assert.match(row, /aria-hidden="true"[^]*Firefox[^]*board-capture[^]*board-icon[^]*data-card="event-1" aria-haspopup="dialog">단축키<[/]button>/);
  assert.match(row, /macOS[^]*<time datetime="2026-12-23">2026-12-23<[/]time>[^]*board-badge published">베타</);
  assert.doesNotMatch(row, /<img/);
  const nodes = {};
  context.document.getElementById = id => nodes[id] ||= {open:true,querySelectorAll:()=>[]};
  context.showDetails(card);
  const html = nodes['detail-body'].innerHTML;
  assert.match(html, /<dt>플랫폼<\/dt><dd>macOS<\/dd><\/div><div><dt>확인 단계<\/dt><dd>베타<\/dd>/);
  assert.match(html,/보존된 원천 사실[^]*기존 &lt;조합&gt;[^]*새 조합/);
  assert.match(html,/실제 예시 · 공식 화면[^]*모찌 &amp; 푸딩 웹툰[^]*완료 &lt;확인&gt;/);
  assert.match(html,/href="https:\/\/www.notion.so\/example"/);
  const section = html.match(/<section class="detail-sources">[^]*?<\/section>/)[0];
  assert.match(section,/분석 선정 · 2026-11-17[^]*2026-01-01[^]*2026-11-09[^]*공식 근거 · 원천 링크/);
  assert.ok(section.includes(card.sources[0]));
  context.showDetails({...card,id:'other',collection_kind:'기능 변경'});
  const other = nodes['detail-body'].innerHTML;
  assert.match(other,/기록 미연결/);
  assert.match(other,/2026-11-23 07:00 KST ~ 2026-12-23 07:00 KST/);
  assert.doesNotMatch(other,/notion.so|분석 선정/);

  const qualified = {...card, platform:['Windows <ARM>', 'macOS'], stage:'정식판 · <조건부>'};
  assert.match(context.boardRow(qualified), /Windows &lt;ARM&gt; \/ macOS[^]*정식판 · &lt;조건부&gt;/);
  context.showDetails(qualified);
  assert.match(nodes['detail-body'].innerHTML, /Windows &lt;ARM&gt; \/ macOS[^]*확인 단계<\/dt><dd>정식판 · &lt;조건부&gt;/);

  for (const values of [{}, {platform:[], stage:''}, {platform:[' '], stage:' '}]) {
    const incomplete = {...card, platform:undefined, stage:undefined, ...values};
    assert.match(context.boardRow(incomplete), /플랫폼<\/span>미확인[^]*board-badge pending">미확인/);
    assert.equal(context.boardMatches(incomplete, '단축키'), true);
    context.showDetails(incomplete);
    assert.match(nodes['detail-body'].innerHTML,
      /<dt>플랫폼<\/dt><dd>미확인<\/dd><\/div><div><dt>확인 단계<\/dt><dd>미확인<\/dd>/);
  }
});

test('source observations stay distinct from later checks and never use the display date as evidence', () => {
  const card = {id:'src-shortcut', browser:'firefox', day:'2026-11-16', title:'단축키',
    original:'Shortcut <key>', record:'data/source-items/shortcut.json', stage:'베타', version:'161', platform:['macOS'], media:[], sources:[]};
  const time = {first_observed_at:'2026-11-16T01:44:11Z', observed_at:'2026-11-19T00:17:33Z'};
  const context = loadDaily([card], new Map(), {}, {source:{sha:'1'.repeat(40)},card_context:{[card.id]:time}});
  const nodes = {};
  context.document.getElementById = id => nodes[id] ||= {open:true,querySelectorAll:()=>[]};
  context.showDetails(card);
  const html = nodes['detail-body'].innerHTML;
  assert.match(html, /최초 수집 · 2026-11-16 10:44 KST/);
  assert.match(html, /최근 재확인 · 2026-11-19 09:17 KST/);
  assert.doesNotMatch(context.observationHTML({...time, observed_at:time.first_observed_at}), /재확인/);
  assert.doesNotMatch(context.observationHTML({observed_at:time.observed_at}), /최초 수집|재확인/);
  assert.equal(context.observationHTML({}), '');
});

test('evidence additions never invent a comparison or a source title', () => {
  const card = {original:'AV2 <Decoder>', title:'근거 보강', brief:'요약', collection_kind:'근거 보강'};
  const context = loadDaily([]);
  const html = context.comparisonHTML(card, {});
  assert.match(html, /원제목[^]*AV2 &lt;Decoder&gt;/);
  assert.doesNotMatch(html, /변경 후|AFTER/);
  const missing = context.comparisonHTML({...card, original:null}, {});
  assert.doesNotMatch(missing, /근거 보강|요약|AFTER/);
  const partial = context.comparisonHTML(card, {before:false});
  assert.match(partial, /false[^]*별도 변경 후 기록 없음/);
  assert.doesNotMatch(partial, /Decoder/);
});

test('archived event summaries are never used as original titles', () => {
  const context = loadDaily([]);
  const card = {original:'Preserved <summary>', title:'편집한 제목'};
  const absent = context.comparisonHTML(card, {event_title:null});
  assert.match(absent, /원제목<\/small><pre>기록 없음<\/pre>/);
  assert.match(absent, /기록된 요약[^]*Preserved &lt;summary&gt;/);
  const titled = context.comparisonHTML(card, {event_title:'Recorded <title>'});
  assert.match(titled, /원제목<\/small><pre>Recorded &lt;title&gt;<\/pre>/);
  assert.doesNotMatch(titled, /편집한 제목/);
});

test('board captures use only official images and prefer the verified archive', () => {
  const url = 'https://example.org/screen.png';
  const image = {type:'image', url};
  const card = {id:'daily', title:'탭 <보기>', browser:'edge', media:[{type:'video',url}]};
  const stored = new Map([['browser-benchmark:daily:media:daily',JSON.stringify(image)]]);
  const context = loadDaily([card], stored);
  assert.doesNotMatch(context.boardCapture(card), /<img/);
  card.related_sources = [{id:'source', media:[image]}];
  assert.ok(context.boardCapture(card).includes(`<img loading="lazy" src="${url}" alt="탭 &lt;보기&gt;"`));
  const archive = 'official-screenshots/edge/' + 'a'.repeat(64) + '.png';
  card.media.push({...image, archive_path:archive});
  const capture = context.boardCapture(card);
  assert.ok(capture.includes(`src="${archive}"`));
  assert.doesNotMatch(capture, /example.org/);
  card.related_sources = [];
  card.media = [{type:'image', url:'http://example.org', archive_path:'../bad.png'}];
  assert.doesNotMatch(context.boardCapture(card), /<img/);
  assert.match(context.boardCapture(card), /class="board-icon"/);
});

test('daily captures render with personal provenance and retain separate release and test versions', () => {
  const {sources} = JSON.parse(fs.readFileSync('dashboard/catalog.json', 'utf8'));
  const id = 'daily-2026-12-13-feature-2e41ee79267da218cda33578';
  const card = {id, ...sources[id], browser:'edge', day:'2026-12-13', title:'마지막 탭을 닫아도 Edge 창 유지',
    record:'data/browser-status/daily/example.json', stage:'정식판', version:'159.0.4402.55',
    platform:['플랫폼 미확인'], sources:[], collection_kind:'기능 변경'};
  const context = loadDaily([card], new Map(), {}, {source:{sha:'1'.repeat(40)}});
  const nodes = {};
  context.document.getElementById = key => nodes[key] ||= {open:true,querySelectorAll:()=>[]};
  context.showDetails(card);
  const html = nodes['detail-body'].innerHTML;
  assert.match(html, /버전<\/dt><dd>159\.0\.4402\.55<\/dd>/);
  assert.match(html, /실기 검증<\/dt><dd>사용자 직접 확인 · Edge 159\.0\.4402\.72 정식 arm64/);
  assert.match(html, /example\.com[^]*새 탭[^]*Cmd-W[^]*꺼짐 상태로 복원/);
  assert.doesNotMatch(html, /공식 제품 자료|실기 확인 기록 없음/);
  assert.equal((html.match(/사용자 직접 캡처/g)||[]).length, 2);
  assert.match(html, /<img src="[^"]+window-off\.png"[^]*<img src="[^"]+window-on\.png"/);
  assert.match(context.boardCapture(card), /window-off\.png/);
});
