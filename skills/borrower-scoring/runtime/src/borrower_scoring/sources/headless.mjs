// One request on stdin, one JSON report on stdout. No profile, credentials,
// persistent session, browser window, automatic installation or CAPTCHA solving.
import {createRequire} from 'node:module';
import {homedir} from 'node:os';
import {join} from 'node:path';

const require = createRequire(import.meta.url);
class SourceError extends Error {
  constructor(code) { super(code); this.code = code; }
}
const report = {pages: [], files: [], attempted_queries: []};
let browser;
let timer;
let deadline;
let request;
const remaining = () => Math.max(1, deadline - Date.now());
const safeUrl = value => value.replace(/\/(search-result|vyp-request|vyp-status|vyp-download)\/[^?]+/, '/$1/[request]').split('?')[0];
const redact = value => Array.isArray(value) ? value.map(redact) : value && typeof value === 'object'
  ? Object.fromEntries(Object.entries(value).filter(([key]) => !/token|password|cookie|authorization|secret|^t$|session/i.test(key)).map(([key, v]) => [key, redact(v)])) : value;

function loadPlaywright() {
  for (const candidate of [request.playwright_path, 'playwright', join(homedir(), '.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright')].filter(Boolean)) {
    try { return require(candidate); } catch { /* No installation, try the next local runtime. */ }
  }
  throw new SourceError('DEPENDENCY_MISSING');
}
function codeFor(error) {
  if (error instanceof SourceError) return error.code;
  const text = String(error?.message ?? '');
  if (/ERR_CERT_|CERTIFICATE|certificate/i.test(text)) return 'TLS_ERROR';
  if (/timeout|Timeout/i.test(text)) return 'TIMEOUT';
  if (/EPERM|EACCES|Operation not permitted|Permission denied|Target page, context or browser has been closed/i.test(text)) return 'LOCAL_ACCESS_REQUIRED';
  if (/ERR_|Failed to fetch|fetch failed|NetworkError/i.test(text)) return 'NETWORK_ERROR';
  return 'TRANSPORT_FAILED';
}
function checkHttp(status) {
  if ([401, 403, 429, 451].includes(status)) throw new SourceError(status === 401 ? 'ACCESS_DENIED' : `HTTP_${status}`);
  if (status < 200 || status >= 300) throw new SourceError('NETWORK_ERROR');
}
async function gate(page) {
  if (/showcaptcha|checkcaptcha/.test(new URL(page.url()).pathname)) throw new SourceError('CAPTCHA');
  // Hidden CAPTCHA templates on ordinary pages do not establish a challenge.
  for (const selector of ['#captcha-input', '#captcha-popup', '#captchaDialog', '.g-recaptcha', 'iframe[src*="captcha"]', 'form[action*="checkcaptcha"]', '.CheckboxCaptcha']) {
    if (await page.locator(selector).first().isVisible().catch(() => false)) throw new SourceError('CAPTCHA');
  }
}
async function open(context, url, allowedOrigins) {
  const page = await context.newPage();
  await page.route('**/*', route => {
    const req = route.request();
    if (req.isNavigationRequest() && req.frame() === page.mainFrame() && !allowedOrigins.includes(new URL(req.url()).origin)) return route.abort('blockedbyclient');
    return route.continue();
  });
  const response = await page.goto(url, {waitUntil: 'domcontentloaded', timeout: remaining()});
  await gate(page);
  checkHttp(response?.status() ?? 0);
  return page;
}
async function fetchInPage(page, path, {method = 'GET', body, json = false, binary = false} = {}) {
  const url = new URL(path, page.url());
  if (url.origin !== new URL(page.url()).origin) throw new SourceError('ACCESS_DENIED');
  const result = await page.evaluate(async ({url, method, body, json, binary, timeout}) => {
    const response = await fetch(url, {method, credentials: 'same-origin', redirect: 'error', signal: AbortSignal.timeout(timeout),
      ...(body !== undefined ? {body: json ? JSON.stringify(body) : new URLSearchParams(body), headers: {'Content-Type': json ? 'application/json' : 'application/x-www-form-urlencoded; charset=UTF-8', 'X-Requested-With': 'XMLHttpRequest'}} : {})});
    const contentType = response.headers.get('content-type') ?? '';
    if (binary && response.ok && contentType.includes('pdf')) {
      const bytes = new Uint8Array(await response.arrayBuffer());
      let raw = '';
      for (let i = 0; i < bytes.length; i += 32768) raw += String.fromCharCode(...bytes.subarray(i, i + 32768));
      return {status: response.status, contentType, base64: btoa(raw)};
    }
    const text = await response.text();
    let data;
    try { data = JSON.parse(text); } catch { data = null; }
    return {status: response.status, contentType, data, text};
  }, {url: url.toString(), method, body, json, binary, timeout: remaining()});
  if (result.data?.captchaRequired === true || result.data?.ERRORS?.captchaSearch || result.data?.ERRORS?.captchaVyp || /id=["']captcha-input["']|id=["']captcha-popup["']|id=["']capchaVisualImage["']/.test(result.text ?? '')) throw new SourceError('CAPTCHA');
  checkHttp(result.status);
  return result;
}
async function pause() {
  if (remaining() < 1050) throw new SourceError('TIMEOUT');
  await new Promise(resolve => setTimeout(resolve, 1000));
}
async function poll(page, path, ready) {
  while (true) {
    const result = await fetchInPage(page, path);
    if (!result.data || typeof result.data !== 'object') throw new SourceError('RESPONSE_SCHEMA');
    if (ready(result.data)) return result.data;
    if (result.data.status === 'error') throw new SourceError('RESPONSE_SCHEMA');
    await pause();
  }
}
async function egrul(context) {
  const page = await open(context, 'https://egrul.nalog.ru/index.html', ['https://egrul.nalog.ru']);
  const query = request.query.query;
  if (!/^\d{10,15}$/.test(query)) throw new SourceError('RESPONSE_SCHEMA');
  let totalPages = 1;
  for (let number = 1; number <= totalPages && number <= request.limits.max_pages; number++) {
    report.attempted_queries.push({query, page: number});
    const response = await fetchInPage(page, '/', {method: 'POST', body: {query, page: number === 1 ? '' : String(number), region: '', vyp3CaptchaToken: '', PreventChromeAutocomplete: ''}});
    if (typeof response.data?.t !== 'string') throw new SourceError('RESPONSE_SCHEMA');
    const data = await poll(page, '/search-result/' + encodeURIComponent(response.data.t), value => value.status !== 'wait');
    report.pages.push({url: 'https://egrul.nalog.ru/search-result/[request]', status: 200, data: redact(data)});
    if (!Array.isArray(data.rows) || !data.rows.length) throw new SourceError('RESPONSE_SCHEMA');
    const count = Number(data.rows[0].cnt);
    if (!Number.isSafeInteger(count) || count < 0) throw new SourceError('RESPONSE_SCHEMA');
    totalPages = Math.max(1, Math.ceil(count / 20));
    for (const row of data.rows) {
      if (typeof row.t !== 'string') throw new SourceError('RESPONSE_SCHEMA');
      const token = encodeURIComponent(row.t);
      await fetchInPage(page, '/vyp-request/' + token);
      await poll(page, '/vyp-status/' + token, value => value.status === 'ready');
      const pdf = await fetchInPage(page, '/vyp-download/' + token, {binary: true});
      if (!pdf.base64) throw new SourceError('RESPONSE_SCHEMA');
      report.files.push({url: 'https://egrul.nalog.ru/vyp-download/[request]', content_type: 'application/pdf', base64: pdf.base64});
    }
  }
  // Python checks the reported count against actually retrieved records. A limit
  // returns those records with incomplete coverage, rather than a negative result.
}
async function disqualified(context) {
  const page = await open(context, 'https://service.nalog.ru/disqualified.do', ['https://service.nalog.ru']);
  let count = 1;
  for (let number = 1; number <= count && number <= request.limits.max_pages; number++) {
    report.attempted_queries.push({query: request.query.query, page: number});
    const response = await fetchInPage(page, '/disqualified-proc.json', {method: 'POST', body: {query: request.query.query, page: String(number), pageSize: '25'}});
    if (!Array.isArray(response.data?.data) || !Number.isSafeInteger(response.data?.pageCount)) throw new SourceError('RESPONSE_SCHEMA');
    report.pages.push({url: 'https://service.nalog.ru/disqualified-proc.json', status: response.status, data: redact(response.data)});
    count = response.data.pageCount;
  }
}
async function website(context) {
  for (const url of request.query.urls.slice(0, request.limits.max_pages)) {
    let parsed;
    try { parsed = new URL(url); } catch { throw new SourceError('ACCESS_DENIED'); }
    if (parsed.protocol !== 'https:' || parsed.username || parsed.password) throw new SourceError('ACCESS_DENIED');
    report.attempted_queries.push({url: parsed.toString()});
    const page = await open(context, parsed.toString(), [parsed.origin]);
    const data = await page.evaluate(() => ({title: document.title, text: document.querySelector('main')?.innerText || document.body.innerText,
      links: [...new Set([...document.querySelectorAll('a[href]')].map(a => a.href).filter(x => /^https?:/.test(x)))]}));
    // Do not preserve HTML: it can contain hidden session tokens or script state.
    report.pages.push({url: safeUrl(page.url()), status: 200, data});
    const screenshot = await page.screenshot({type: 'png', fullPage: false, timeout: remaining()});
    report.files.push({kind: 'screenshot', url: safeUrl(page.url()), base64: screenshot.toString('base64')});
    await page.close();
  }
}
async function web(context) {
  for (const query of request.query.queries.slice(0, request.limits.max_pages)) {
    const url = 'https://yandex.ru/search/?text=' + encodeURIComponent(query);
    report.attempted_queries.push({query, page: 1});
    const page = await open(context, url, ['https://yandex.ru']);
    const data = await page.evaluate(query => ({query, title: document.title, text: document.body.innerText,
      links: [...new Set([...document.querySelectorAll('a[href]')].map(a => a.href).filter(x => /^https?:/.test(x)))],
      candidates: [...document.querySelectorAll('.serp-item')].map(item => ({
        text: item.innerText, url: item.querySelector('h2 a[href]')?.href ?? null,
      })).filter(item => item.text)}), query);
    report.pages.push({url: 'https://yandex.ru/search/', status: 200, data});
    const screenshot = await page.screenshot({type: 'png', fullPage: false, timeout: remaining()});
    report.files.push({kind: 'screenshot', url: 'https://yandex.ru/search/', base64: screenshot.toString('base64')});
    await page.close();
  }
}

async function probe(context) {
  const urls = {rfm: 'https://www.fedsfm.ru/documents/terr-list', fedresurs: 'https://fedresurs.ru/', kad: 'https://kad.arbitr.ru/Kad', fssp: 'https://fssp.gov.ru/iss/ip/'};
  const page = await open(context, urls[request.key], [new URL(urls[request.key]).origin, ...(request.key === 'fssp' ? ['https://is-go.fssp.gov.ru'] : [])]);
  if (request.key === 'kad') {
    report.attempted_queries.push({...request.query, page: 1});
    const response = await fetchInPage(page, '/Kad/SearchInstances', {method: 'POST', json: true,
      body: {Page: 1, Count: 25, Courts: [], DateFrom: null, DateTo: null, Sides: [{Name: request.query.query, Type: -1, ExactMatch: true}], Judges: [], CaseType: '', CaseNumbers: [], WithVKSInstances: false}});
    report.pages.push({url: 'https://kad.arbitr.ru/Kad/SearchInstances', status: response.status,
      data: {text: response.text, parsed: false}});
  } else if (request.key === 'fssp') {
    // The observed official INN search supports legal entities. No person/name
    // query is invented for participants lacking this confirmed scenario.
    if (request.participant.kind !== 'legal' || !/^\d{10}$/.test(request.participant.inn ?? '')) throw new SourceError('UNIMPLEMENTED');
    await page.locator('#r5').check({timeout: remaining()});
    await page.locator('#input10').fill(request.participant.inn, {timeout: remaining()});
    // Do not broaden the confirmed region scope. The INN route itself searches
    // all regions; it is not sent when an explicit limited scope was requested.
    if (request.participant.regions?.length) throw new SourceError('UNIMPLEMENTED');
    report.attempted_queries.push({inn: request.participant.inn, region: '-1', variant: '5'});
    await page.locator('#region_id').selectOption('-1', {force: true, timeout: remaining()});
    const pending = page.waitForResponse(r => r.url().startsWith('https://is-go.fssp.gov.ru/ajax_search'), {timeout: remaining()});
    pending.catch(() => {});
    await page.locator('#btn-sbm').click({timeout: remaining()});
    const response = await pending;
    checkHttp(response.status());
    const text = await response.text();
    if (/captcha-popup|capchaVisualImage/.test(text)) throw new SourceError('CAPTCHA');
    report.pages.push({url: 'https://is-go.fssp.gov.ru/ajax_search', status: response.status(), data: {text, parsed: false}});
  }
  throw new SourceError('UNIMPLEMENTED');
}
try {
  let input = '';
  for await (const chunk of process.stdin) input += chunk;
  request = JSON.parse(input);
  deadline = Date.now() + request.limits.timeout_seconds * 1000;
  const pw = loadPlaywright();
  try { browser = await pw.chromium.launch({channel: 'chrome', headless: true, timeout: remaining()}); }
  catch (error) { throw new SourceError(/EPERM|EACCES|Target page, context or browser has been closed/.test(String(error)) ? 'LOCAL_ACCESS_REQUIRED' : 'DEPENDENCY_MISSING'); }
  const context = await browser.newContext({acceptDownloads: false, serviceWorkers: 'block'});
  const operation = request.key === 'disqualified' ? disqualified : ['egrul', 'egrip'].includes(request.key) ? egrul : ['website', 'maps'].includes(request.key) ? website : request.key === 'web' ? web : probe;
  await Promise.race([operation(context), new Promise((_, reject) => { timer = setTimeout(() => reject(new SourceError('TIMEOUT')), remaining()); })]);
} catch (error) {
  report.error = {code: codeFor(error)};
} finally {
  clearTimeout(timer);
  await browser?.close().catch(() => {});
}
process.stdout.write(JSON.stringify(report));
