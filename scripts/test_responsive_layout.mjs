#!/usr/bin/env node
/**
 * @file End-to-end Chrome/Chromium BiDi layout audit verifying zero horizontal
 * overflow and single-line Navbar layout across desktop, tablet, and mobile viewports.
 */
import { spawn } from 'node:child_process';
import fs from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import assert from 'node:assert/strict';

const BASE_URL = 'http://localhost';
const VIEWPORTS = [
  { name: 'desktop-1440', width: 1440, height: 900 },
  { name: 'laptop-1280', width: 1280, height: 800 },
  { name: 'tablet-1024', width: 1024, height: 768 },
  { name: 'tablet-768', width: 768, height: 1024 },
  { name: 'mobile-390', width: 390, height: 844 },
];

const ROUTES = [
  '/',
  '/problems',
  '/problem/aplusb',
  '/liveide',
  '/submissions',
  '/status',
  '/contests',
  '/contest/tyyoj-round-1',
  '/contests/create',
  '/rankings',
  '/organizations',
  '/blog',
  '/settings',
  '/admin',
];

function extractBiDiValue(val) {
  if (!val || typeof val !== 'object') return val;
  if (val.type === 'undefined' || val.type === 'null') return null;
  if (val.type === 'string' || val.type === 'number' || val.type === 'boolean') return val.value;
  if (val.type === 'array') return (val.value || []).map(extractBiDiValue);
  if (val.type === 'object') {
    const out = {};
    for (const [k, v] of val.value || []) {
      out[k] = extractBiDiValue(v);
    }
    return out;
  }
  return val.value ?? null;
}

class BiDiClient {
  constructor(wsUrl) {
    this.ws = new WebSocket(wsUrl);
    this.nextId = 1;
    this.pending = new Map();
    this.consoleErrors = [];
  }

  async connect() {
    await new Promise((resolve, reject) => {
      this.ws.addEventListener('open', resolve, { once: true });
      this.ws.addEventListener('error', reject, { once: true });
    });
    this.ws.addEventListener('message', (evt) => {
      const msg = JSON.parse(evt.data);
      if (msg.id && this.pending.has(msg.id)) {
        const { resolve, reject } = this.pending.get(msg.id);
        this.pending.delete(msg.id);
        if (msg.type === 'error') {
          reject(new Error(`${msg.error}: ${msg.message}`));
        } else {
          resolve(msg.result);
        }
      } else if (msg.method === 'log.entryAdded') {
        const entry = msg.params;
        if (entry && entry.level === 'error') {
          const text = entry.text || '';
          // Ignore deliberate API probe logs if any, flag unexpected UI runtime errors
          if (!text.includes('401')) {
            this.consoleErrors.push(text);
          }
        }
      }
    });
  }

  send(method, params = {}) {
    const id = this.nextId++;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pending.delete(id);
        reject(new Error(`BiDi timeout on ${method}`));
      }, 20000);
      this.pending.set(id, {
        resolve: (res) => {
          clearTimeout(timer);
          resolve(res);
        },
        reject: (err) => {
          clearTimeout(timer);
          reject(err);
        },
      });
      this.ws.send(JSON.stringify({ id, method, params }));
    });
  }

  async evalJs(context, fnOrExpr) {
    const res = await this.send('script.evaluate', {
      expression: fnOrExpr,
      target: { context },
      awaitPromise: true,
    });
    if (res.type === 'exception') {
      throw new Error(`Page JS exception: ${res.exceptionDetails?.text}`);
    }
    return extractBiDiValue(res.result);
  }

  close() {
    try {
      this.ws.close();
    } catch {
      // ignore close errors
    }
  }
}

async function startFirefoxBiDi() {
  const port = 9300 + Math.floor(Math.random() * 500);
  const profileDir = await fs.mkdtemp(path.join(os.tmpdir(), 'tyyoj-ff-'));
  const proc = spawn(
    'firefox',
    ['--headless', '--no-remote', '-profile', profileDir, '--remote-debugging-port', String(port), 'about:blank'],
    { stdio: ['ignore', 'pipe', 'pipe'] }
  );

  let wsUrl = null;
  await new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error('Firefox WebDriver BiDi startup timeout')), 15000);
    const onData = (chunk) => {
      const s = chunk.toString('utf8');
      const m = s.match(/ws:\/\/127\.0\.0\.1:\d+/);
      if (m) {
        wsUrl = `${m[0]}/session`;
        clearTimeout(timer);
        resolve();
      }
    };
    proc.stdout.on('data', onData);
    proc.stderr.on('data', onData);
    proc.on('exit', (code) => {
      clearTimeout(timer);
      reject(new Error(`Firefox exited early with code ${code}`));
    });
  });

  return { proc, profileDir, wsUrl };
}

async function loginAdmin() {
  const res = await fetch(`${BASE_URL}/api/auth/login`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ username: 'admin', password: 'admin' }),
  });
  assert.equal(res.status, 200, `Admin login expected 200, got ${res.status}`);
  const data = await res.json();
  assert.ok(data.token, 'Expected admin session token');
  return data.token;
}

async function main() {
  console.log('==========================================================');
  console.log('   TYYOJ HEADLESS VIEWPORT & OVERFLOW VERIFICATION SUITE   ');
  console.log('==========================================================');

  const adminToken = await loginAdmin();
  const { proc, profileDir, wsUrl } = await startFirefoxBiDi();
  const bidi = new BiDiClient(wsUrl);

  try {
    await bidi.connect();
    await bidi.send('session.new', { capabilities: {} });
    await bidi.send('session.subscribe', { events: ['log.entryAdded'] });

    const tree = await bidi.send('browsingContext.getTree', {});
    const ctx = tree.contexts[0].context;

    // Seed session token and Vietnamese locale (wider strings) on origin first
    await bidi.send('browsingContext.setViewport', { context: ctx, viewport: { width: 1440, height: 900 } });
    await bidi.send('browsingContext.navigate', { context: ctx, url: `${BASE_URL}/`, wait: 'complete' });
    await bidi.evalJs(
      ctx,
      `(() => {
        localStorage.setItem('tyyoj_token', ${JSON.stringify(adminToken)});
        localStorage.setItem('tyyoj-lang', 'vi');
        return true;
      })()`
    );

    // Reload so AuthContext + I18nContext initialize authenticated state
    await bidi.send('browsingContext.navigate', { context: ctx, url: `${BASE_URL}/`, wait: 'complete' });
    await bidi.evalJs(ctx, `new Promise((r) => setTimeout(r, 700))`);

    for (const lang of ['vi', 'en']) {
      await bidi.evalJs(ctx, `(() => { localStorage.setItem('tyyoj-lang', '${lang}'); return true; })()`);

      for (const vp of VIEWPORTS) {
        await bidi.send('browsingContext.setViewport', {
          context: ctx,
          viewport: { width: vp.width, height: vp.height },
        });

        for (const route of ROUTES) {
          // Run full 12 routes for 'vi' (longest text) and key layout routes for 'en'
          if (lang === 'en' && !['/', '/admin', '/problems', '/settings'].includes(route)) {
            continue;
          }
          await bidi.send('browsingContext.navigate', {
            context: ctx,
            url: `${BASE_URL}${route}`,
            wait: 'complete',
          });
          // Wait briefly for lazy routes, font loads, and fetch rendering
          await bidi.evalJs(
            ctx,
            `new Promise((r) => setTimeout(r, 450)).then(() => document.fonts ? document.fonts.ready : true)`
          );

          const metrics = await bidi.evalJs(
            ctx,
            `(() => {
              const docSw = document.documentElement.scrollWidth;
              const innerW = window.innerWidth;
              const bodyTextLen = (document.body.innerText || '').trim().length;

              // Check visible nav items inside header <nav>
              const navItems = Array.from(document.querySelectorAll('header nav a, header nav button')).filter((el) => {
                const r = el.getBoundingClientRect();
                const cs = getComputedStyle(el);
                return r.width > 0 && r.height > 0 && cs.visibility !== 'hidden' && cs.display !== 'none';
              });

              const wrappedNavItems = [];
              const navRowTops = [];
              const clippedNavItems = [];
              for (const el of navItems) {
                const r = el.getBoundingClientRect();
                navRowTops.push(Math.round(r.top));
                if (r.height > 44) {
                  wrappedNavItems.push({ text: el.textContent.trim(), height: r.height });
                }
                if (r.right > innerW + 1 || r.left < -1) {
                  clippedNavItems.push({ text: el.textContent.trim(), left: r.left, right: r.right });
                }
              }

              // Check right-side user controls didn't wrap or clip
              const rightControls = Array.from(document.querySelectorAll('header > div > div:last-child a, header > div > div:last-child button')).filter((el) => {
                const r = el.getBoundingClientRect();
                return r.width > 0 && r.height > 0;
              });
              const clippedRight = rightControls
                .filter((el) => el.getBoundingClientRect().right > innerW + 1)
                .map((el) => el.textContent.trim() || el.getAttribute('aria-label') || 'btn');

              // Check /admin tabs clipping if on /admin
              const adminTabButtons = Array.from(document.querySelectorAll('main button')).filter((el) => {
                const r = el.getBoundingClientRect();
                const parent = el.parentElement;
                return r.width > 0 && parent && parent.className.includes('border-b') && parent.className.includes('flex');
              });
              const clippedAdminTabs = adminTabButtons
                .filter((el) => {
                  const r = el.getBoundingClientRect();
                  return r.right > innerW + 1 || r.left < -1;
                })
                .map((el) => el.textContent.trim());

              return {
                docSw,
                innerW,
                bodyTextLen,
                navCount: navItems.length,
                wrappedNavItems,
                clippedNavItems,
                navDistinctTops: [...new Set(navRowTops)],
                clippedRight,
                adminTabCount: adminTabButtons.length,
                clippedAdminTabs,
              };
            })()`
          );

          assert.ok(metrics.bodyTextLen > 0, `${lang} ${vp.name} ${route}: empty body`);
          assert.ok(
            metrics.docSw <= metrics.innerW,
            `${lang} ${vp.name} ${route}: horizontal overflow scrollWidth=${metrics.docSw} > innerWidth=${metrics.innerW}`
          );
          assert.equal(
            metrics.wrappedNavItems.length,
            0,
            `${lang} ${vp.name} ${route}: wrapped nav items: ${JSON.stringify(metrics.wrappedNavItems)}`
          );
          assert.equal(
            metrics.clippedNavItems.length,
            0,
            `${lang} ${vp.name} ${route}: clipped nav items: ${JSON.stringify(metrics.clippedNavItems)}`
          );
          assert.equal(
            metrics.clippedRight.length,
            0,
            `${lang} ${vp.name} ${route}: clipped right controls: ${JSON.stringify(metrics.clippedRight)}`
          );

          if (vp.width >= 1024) {
            const topSpread =
              metrics.navDistinctTops.length > 0
                ? Math.max(...metrics.navDistinctTops) - Math.min(...metrics.navDistinctTops)
                : 0;
            assert.ok(
              topSpread <= 8,
              `${lang} ${vp.name} ${route}: navbar wrapped onto multiple rows (tops=${JSON.stringify(metrics.navDistinctTops)})`
            );
          }
          if (vp.width >= 1280) {
            assert.ok(
              metrics.navCount >= 9,
              `${lang} ${vp.name} ${route}: expected all 9 primary links visible at >=1280px, got ${metrics.navCount}`
            );
          }
          if (route === '/admin') {
            assert.ok(
              metrics.adminTabCount >= 9,
              `${lang} ${vp.name} /admin: expected admin tabs rendered, got ${metrics.adminTabCount}`
            );
            assert.equal(
              metrics.clippedAdminTabs.length,
              0,
              `${lang} ${vp.name} /admin: clipped admin tabs: ${JSON.stringify(metrics.clippedAdminTabs)}`
            );
          }
        }
        console.log(`  [PASS] Viewport ${vp.width}x${vp.height} (${lang}) zero overflow & single-line header verified.`);
      }
    }

    // Interactive check: "More" dropdown at 1024x768 and slide-down mobile drawer at 390x844
    await bidi.send('browsingContext.setViewport', { context: ctx, viewport: { width: 1024, height: 768 } });
    await bidi.send('browsingContext.navigate', { context: ctx, url: `${BASE_URL}/`, wait: 'complete' });
    await bidi.evalJs(ctx, `new Promise((r) => setTimeout(r, 350))`);
    const moreResult = await bidi.evalJs(
      ctx,
      `new Promise((resolve) => {
        const moreBtn = Array.from(document.querySelectorAll('header nav button')).find((b) =>
          /^(More|Thêm)$/i.test((b.textContent || '').trim())
        );
        if (!moreBtn) { resolve({ ok: false, reason: 'More button missing at 1024px' }); return; }
        moreBtn.click();
        setTimeout(() => {
          const links = Array.from(document.querySelectorAll('header nav .relative a')).map((a) => a.getAttribute('href'));
          const overflow = document.documentElement.scrollWidth > window.innerWidth;
          resolve({ ok: links.includes('/organizations') && links.includes('/blog') && links.includes('/about') && !overflow, links, overflow });
        }, 80);
      })`
    );
    assert.ok(moreResult.ok, `1024px More dropdown check failed: ${JSON.stringify(moreResult)}`);

    await bidi.send('browsingContext.setViewport', { context: ctx, viewport: { width: 390, height: 844 } });
    await bidi.evalJs(ctx, `new Promise((r) => setTimeout(r, 250))`);
    const drawerResult = await bidi.evalJs(
      ctx,
      `new Promise((resolve) => {
        const menuBtn = Array.from(document.querySelectorAll('header button')).find((b) =>
          /Navigation|Điều hướng/i.test(b.getAttribute('aria-label') || '')
        );
        if (!menuBtn) { resolve({ ok: false, reason: 'Mobile menu toggle missing at 390px' }); return; }
        menuBtn.click();
        setTimeout(() => {
          const drawerLinks = Array.from(document.querySelectorAll('header > div:last-child a')).map((a) => a.getAttribute('href'));
          const overflow = document.documentElement.scrollWidth > window.innerWidth;
          resolve({ ok: drawerLinks.includes('/organizations') && drawerLinks.includes('/admin') && !overflow, drawerLinks, overflow });
        }, 80);
      })`
    );
    assert.ok(drawerResult.ok, `390px mobile drawer check failed: ${JSON.stringify(drawerResult)}`);
    console.log('  [PASS] Interactive "More" dropdown (1024px) & mobile slide-down drawer (390px) verified.');

    assert.equal(
      bidi.consoleErrors.length,
      0,
      `Unexpected browser runtime errors: ${JSON.stringify(bidi.consoleErrors)}`
    );
    console.log('  [PASS] Zero browser console/runtime errors across all routes & viewports.');
    console.log('\nALL HEADLESS VIEWPORT & OVERFLOW CHECKS PASSED ON PORT 80!');
  } finally {
    bidi.close();
    try {
      proc.kill('SIGKILL');
    } catch {
      // ignore
    }
    await fs.rm(profileDir, { recursive: true, force: true }).catch(() => {});
  }
}

main().catch((err) => {
  console.error('RESPONSIVE LAYOUT TEST FAILED:', err);
  process.exit(1);
});
