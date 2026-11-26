// Exercise the generated copy buttons when the shared sender switch changes.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const html = fs.readFileSync(path.join(__dirname, '../docs/guide.html'), 'utf8');
const script = html.match(/<script>([\s\S]*?)<\/script>/)[1];
new vm.Script(script);
const context = vm.createContext({localStorage: {getItem: () => null}});
vm.runInContext(script.slice(0, script.indexOf('function render(){')), context);
const run = text => vm.runInContext(text, context);
run("state.step=2; state.source='one'");
const single = run('kickoff()');
assert.match(single, /единственный агент-отправитель/);
assert.doesNotMatch(single, /главный|несколько агентов|остальных агентов|ожидаемых частей/);
assert.match(single, /Сам веди диалог/);
assert.match(single, /подборку полезных работ/);
assert(run('launchBody()').includes(run('esc(kickoff())')));
assert(!run('launchBody()').includes(run('esc(contributorKickoff())')));
run("state.source='many'");
assert.match(run('kickoff()'), /ты — главный/);
assert.match(run('kickoff()'), /всех ожидаемых частей/);
assert(run('launchBody()').includes(run('esc(kickoff())')));
assert(run('launchBody()').includes(run('esc(contributorKickoff())')));
run("state.source='one'");
assert.equal(run('kickoff()'), single);
for (const source of ['one', 'many']) {
  for (const target of [null, 'giga', 'pro']) {
    for (let step = 0; step < 8; step++) {
      run(`state.source=${JSON.stringify(source)};state.target=${JSON.stringify(target)};state.step=${step};shortCard()`);
    }
  }
}
const userSource = html.replace(/const ASSETS\s*=\s*\{.*?\};/s, '').replace(/<meta\b[^>]*>/g, '');
assert.doesNotMatch(userSource, /(?:Версия|версии)\s+\d+\.\d+/);
assert.match(userSource, /releases\/latest\/download\/gigaagent-memory-transfer\.zip/);
console.log('Guide: role-specific copy buttons, 48 routes and version-free labels passed.');
