'use strict';
const assert = require('node:assert/strict');
const workflow = require('../automations/n8n/6ixo-casaos-discovery.json');
const params = name => workflow.nodes.find(node => node.name === name).parameters;
const run = (name, input, prior) => new Function('$input', '$', params(name).jsCode)(
  {first: () => ({json: input})}, () => ({first: () => ({json: prior})})
)[0].json;
function body(name, input) {
  const expression = params(name).jsonBody.slice(3, -2);
  assert.ok(!expression.includes('}}'), 'nested closing braces end an n8n expression early');
  return new Function('$json', 'return (' + expression + ')')(input);
}
assert.equal(params('Every four hours UTC').rule.interval[0].expression, '0 10 0,4,8,12,16,20 * * *');
const plan = run('Select fresh catalogues');
assert.equal(plan.urls.length, 8);
assert.deepEqual(body('Read public catalogues on CasaOS', plan).urls, plan.urls);
const path = '/v-cars-trucks/toronto/honda/1234567890';
const ad = {url: 'https://www.kijiji.ca' + path, title: 'Honda', id: '1234567890', imageUrls: ['photo']};
const data = {props: {pageProps: {__APOLLO_STATE__: {ad}}}};
const page = {success: true, status_code: 200, url: plan.urls[0],
  html: '<script id="__NEXT_DATA__">' + JSON.stringify(data) + '</script>'};
const extract = results => run('Keep only public ad paths and titles', {results}, plan);
const report = extract([page, page]);
assert.deepEqual(report, {requested: 8, readable: 1, candidates: [[path, ad.title]]});
for (const change of [{url:'https://example.com'}, {status_code:403}, {redirected_url:'https://example.com'}, {html:'captcha'}]) {
  assert.equal(extract([{...page, ...change}]).readable, 0);
}
const send = body('Start verified 6ixo refresh', report);
assert.deepEqual(send, {ref:'main', inputs:{casaos_candidates: JSON.stringify(report)}});
assert.equal(run('Report server coverage', {statusCode:204}, report).links, 1);
assert.throws(() => run('Report server coverage', {statusCode:204}, extract([])));
assert.throws(() => run('Report server coverage', {statusCode:401}, report));
console.log('CasaOS discovery and dispatch checks passed');
