const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const { parseHTML } = require('linkedom');

test('expanded step results survive a status/version poll but reset for a new plan', () => {
  const html = fs.readFileSync(require('node:path').join(__dirname, '../index.html'), 'utf8');
  const { document } = parseHTML('<section id="plan-section"></section><ol id="plan-steps"></ol><p id="plan-summary"></p><div id="plan-actions"></div>');
  const context = vm.createContext({
    document, CSS: { escape: s => s }, AGENT: {}, sky: { focus() {} },
    renderRequirements() {}, measureTrack() {},
    $: id => document.getElementById(id),
    el: (tag, text = '', cls = '') => {
      const node = document.createElement(tag); node.textContent = text; node.className = cls; return node;
    },
  });
  const start = html.indexOf('function runningStep(');
  const end = html.indexOf('// What the requirement agent', start);
  vm.runInContext('let planKey = null;\n' + html.slice(start, end), context);
  context.plan = { id: 'first', version: 1, summary: 'Original', requirements: {}, steps: [
    { step_key: 'research', tool: 'agent.research', summary: 'Research', depends_on: [], status: 'PENDING', arguments: {}, result: null },
  ] };
  context.run = { status: 'EXECUTING' };
  vm.runInContext('renderPlan(plan, run)', context);
  const details = document.querySelector('details');
  details.setAttribute('open', '');
  context.plan.version++;
  context.plan.summary = 'Updated';
  context.plan.steps[0].status = 'COMPLETED';
  context.plan.steps[0].result = { candidates: ['Sony WH-1000XM5'] };
  vm.runInContext('renderPlan(plan, run)', context);
  assert.ok(document.querySelector('details') === details, 'poll replaced an expanded disclosure');
  assert.ok(details.hasAttribute('open'));
  assert.match(details.querySelector('pre').textContent, /Sony WH-1000XM5/);
  assert.equal(document.querySelector('.chip').textContent, 'Done');
  assert.equal(document.getElementById('plan-summary').textContent, 'Updated');
  context.plan.id = 'second';
  vm.runInContext('renderPlan(plan, run)', context);
  assert.ok(document.querySelector('details') !== details);
  assert.ok(!document.querySelector('details').hasAttribute('open'));
});
