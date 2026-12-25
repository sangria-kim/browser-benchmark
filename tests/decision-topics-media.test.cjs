// PR-only build check for the decision example and existing dashboard media.
const test = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { createHash } = require('node:crypto');
const { join } = require('node:path');
const read = file => readFileSync(join(__dirname, '..', 'dist', file), 'utf8');
const sha = data => createHash('sha256').update(data).digest('hex');

test('decision-topics.html matches the synthetic fixture and uses local styling only', () => {
  const html = read('decision-topics.html');
  assert.equal(sha(html), 'bb464b7c09f0bd53dc90e036274d4b93ee0ad106ac7e974c44d6d3a94b5f4d3b');
  assert.match(html, /합성 예시 · 실제 수집기 미연결/);
  assert.match(html, /@media \(max-width:30rem\)/);
  assert.doesNotMatch(html, /<(script|iframe|img|audio|video|form|input)\b|https?:|url\(/i);
  assert.equal(html.match(/전환 감지/g).length, 1);
  assert.equal(html.match(/제외 ·/g).length, 4);
});

test('preserve board cards, details and media references from the pinned base', () => {
  const html = read('index.html');
  const data = JSON.parse(html.split('id="daily-data">')[1].split('</script>')[0]);
  // Branch and commit metadata differ on the preview branch.
  delete data.source;
  assert.equal(data.cards.length, 505);
  assert.equal(sha(JSON.stringify(data)), '5221ed304da865d529a8258f64754583ab4a6af965aa110675ae31fe1577aa3e');
  assert.ok(read('research.html').includes('src="app.js"'));
});

test('published decision example returns the exact reviewed HTML', async () => {
  const response = await fetch('https://sangria-kim.github.io/browser-benchmark/decision-topics.html',
    { redirect: 'error', credentials: 'omit', signal: AbortSignal.timeout(20000) });
  assert.equal(response.status, 200);
  assert.match(response.headers.get('content-type') || '', /^text\/html\b/i);
  assert.equal(sha(await response.text()), sha(read('decision-topics.html')));
});
