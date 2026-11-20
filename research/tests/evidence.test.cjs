const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const { parseHTML } = require('linkedom');

test('evidence is readable, labels missing timestamps, and never executes source markup', () => {
  const html = fs.readFileSync(require('node:path').join(__dirname, '../index.html'), 'utf8');
  const { document } = parseHTML('<main></main>');
  const context = vm.createContext({ document,
    isWeb: s => /^https?:\/\//.test(s),
    el: (tag, text = '', cls = '') => {
      const node = document.createElement(tag); node.textContent = text; node.className = cls; return node;
    },
  });
  const start = html.indexOf('function renderEvidence(');
  assert.ok(start >= 0, 'source evidence component missing');
  vm.runInContext(html.slice(start, html.indexOf('// The decision agent', start)), context);
  context.choice = { evidence: [{ claim: '30 hours', source_url: 'https://source.example/specs',
    evidence_quote: '<img src=x onerror=alert(1)>', source_kind: 'snippet', retrieved_at: '2026-11-12T00:00:00Z' },
    { claim: 'unsafe', source_url: 'javascript:alert(1)', evidence_quote: 'no', retrieved_at: null }] };
  const result = vm.runInContext('renderEvidence(choice)', context);
  assert.equal(result.querySelectorAll('a').length, 1);
  assert.equal(result.querySelectorAll('img').length, 0);
  assert.match(result.textContent, /<img/);
  assert.match(result.textContent, /Search snippet/);
  assert.match(result.textContent, /Retrieval time unavailable/);
  context.choice = {};
  assert.match(vm.runInContext('renderEvidence(choice).textContent', context), /No saved source excerpts/);
});

test('expanding evidence requests a deck height recalculation', () => {
  const html = fs.readFileSync(require('node:path').join(__dirname, '../index.html'), 'utf8');
  const { document, Event } = parseHTML('<main></main>');
  let refits = 0;
  const context = vm.createContext({ document, refit: () => refits++, isWeb: () => true,
    el: (tag, text = '') => { const node = document.createElement(tag); node.textContent = text; return node; } });
  const start = html.indexOf('function renderEvidence(');
  vm.runInContext(html.slice(start, html.indexOf('// The decision agent', start)), context);
  const details = vm.runInContext('renderEvidence({}, refit)', context);
  details.dispatchEvent(new Event('toggle'));
  assert.equal(refits, 1);
});
