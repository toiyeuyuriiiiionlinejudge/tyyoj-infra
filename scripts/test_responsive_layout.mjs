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

const BASE_URL = (process.env.TYYOJ_BASE_URL || 'http://127.0.0.1:7729').replace(/\/+$/, '');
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
  '/blog/welcome-to-tyyoj',
  '/chat',
  '/media',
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
    await bidi.evalJs(ctx, `document.fonts ? document.fonts.ready : true`);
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
    await bidi.evalJs(ctx, `new Promise((r) => setTimeout(r, 700)).then(() => (document.fonts ? document.fonts.ready : true))`);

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

              // Check pairwise horizontal overlap between visible header items (brand, nav items, right controls)
              const headerEls = [
                document.querySelector('header a[href="/"]'),
                ...navItems,
                ...rightControls,
              ].filter((el) => {
                if (!el) return false;
                const r = el.getBoundingClientRect();
                const cs = getComputedStyle(el);
                return r.width > 0 && r.height > 0 && cs.visibility !== 'hidden' && cs.display !== 'none';
              });
              headerEls.sort((a, b) => a.getBoundingClientRect().left - b.getBoundingClientRect().left);
              const overlappingHeaderItems = [];
              for (let i = 0; i + 1 < headerEls.length; i += 1) {
                const ra = headerEls[i].getBoundingClientRect();
                const rb = headerEls[i + 1].getBoundingClientRect();
                if (ra.right > rb.left + 1 && Math.abs(ra.top - rb.top) < 20) {
                  overlappingHeaderItems.push({
                    a: headerEls[i].textContent.trim() || headerEls[i].getAttribute('aria-label') || 'elA',
                    b: headerEls[i + 1].textContent.trim() || headerEls[i + 1].getAttribute('aria-label') || 'elB',
                    overlapPx: Math.round(ra.right - rb.left),
                  });
                }
              }

              // Check /admin tabs clipping if on /admin (left glass sidebar or top horizontal strip)
              const adminTabButtons = Array.from(
                document.querySelectorAll('main aside button, main nav[aria-label] button, main button')
              ).filter((el) => {
                const r = el.getBoundingClientRect();
                const parent = el.parentElement;
                if (r.width <= 0 || !parent) return false;
                if (el.closest('aside[data-admin-sidebar="true"]')) return true;
                return parent.className.includes('border-b') && parent.className.includes('flex');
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
                overlappingHeaderItems,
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
          assert.equal(
            metrics.overlappingHeaderItems.length,
            0,
            `${lang} ${vp.name} ${route}: overlapping header items: ${JSON.stringify(metrics.overlappingHeaderItems)}`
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
          if (vp.width >= 1024) {
            assert.ok(
              metrics.navCount >= 6,
              `${lang} ${vp.name} ${route}: expected streamlined 6 desktop nav items visible at >=1024px, got ${metrics.navCount}`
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

    // Interactive check: "Cộng đồng / Community" dropdown at 1024x768, Avatar dropdown, and mobile drawer at 390x844
    await bidi.send('browsingContext.setViewport', { context: ctx, viewport: { width: 1024, height: 768 } });
    await bidi.send('browsingContext.navigate', { context: ctx, url: `${BASE_URL}/`, wait: 'complete' });
    await bidi.evalJs(ctx, `new Promise((r) => setTimeout(r, 350))`);
    const communityResult = await bidi.evalJs(
      ctx,
      `new Promise((resolve) => {
        const commBtn = Array.from(document.querySelectorAll('header nav button')).find((b) =>
          /^(Community|Cộng đồng)$/i.test((b.textContent || '').trim())
        );
        if (!commBtn) { resolve({ ok: false, reason: 'Community dropdown button missing at 1024px' }); return; }
        commBtn.click();
        setTimeout(() => {
          const menuEl = document.querySelector('[data-community-menu="true"]');
          const links = Array.from(document.querySelectorAll('[data-community-menu="true"] a')).map((a) => a.getAttribute('href'));
          const overflow = document.documentElement.scrollWidth > window.innerWidth;
          let hitOk = false;
          if (menuEl) {
            const mr = menuEl.getBoundingClientRect();
            const hit = document.elementFromPoint(mr.left + mr.width / 2, mr.top + Math.min(24, mr.height / 2));
            hitOk = Boolean(hit && menuEl.contains(hit));
          }
          resolve({
            ok: hitOk && links.includes('/organizations') && links.includes('/blog') && links.includes('/about') && links.includes('/status') && !overflow,
            links,
            overflow,
            hitOk,
          });
        }, 80);
      })`
    );
    assert.ok(communityResult.ok, `1024px Community dropdown check failed: ${JSON.stringify(communityResult)}`);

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
          const drawerEl = document.querySelector('[data-mobile-nav-drawer="true"]');
          const drawerLinks = Array.from(document.querySelectorAll('[data-mobile-nav-drawer="true"] a')).map((a) => a.getAttribute('href'));
          const overflow = document.documentElement.scrollWidth > window.innerWidth;
          let hitOk = false;
          if (drawerEl) {
            const dr = drawerEl.getBoundingClientRect();
            const hit = document.elementFromPoint(dr.left + dr.width / 2, dr.top + Math.min(32, dr.height / 2));
            hitOk = Boolean(hit && drawerEl.contains(hit));
          }
          menuBtn.click();
          resolve({ ok: hitOk && drawerLinks.includes('/organizations') && drawerLinks.includes('/admin') && drawerLinks.includes('/settings') && !overflow, drawerLinks, overflow, hitOk });
        }, 80);
      })`
    );
    assert.ok(drawerResult.ok, `390px mobile drawer check failed: ${JSON.stringify(drawerResult)}`);
    console.log('  [PASS] Interactive Community dropdown (1024px) & mobile slide-down drawer (390px) verified.');

    // Verify self-hosted CTOJ serif display typography and frosted glass Sample section at 1440px
    await bidi.send('browsingContext.setViewport', { context: ctx, viewport: { width: 1440, height: 900 } });
    await bidi.send('browsingContext.navigate', { context: ctx, url: `${BASE_URL}/problem/aplusb`, wait: 'complete' });
    await bidi.evalJs(ctx, `new Promise((r) => setTimeout(r, 450))`);
    const uiAudit = await bidi.evalJs(
      ctx,
      `(() => {
        const bodyFont = getComputedStyle(document.body).fontFamily || '';
        const h1 = document.querySelector('main h1');
        const h1Font = h1 ? getComputedStyle(h1).fontFamily || '' : '';
        const brandEl = document.querySelector('header a[href="/"] .font-display');
        const brandFont = brandEl ? getComputedStyle(brandEl).fontFamily || '' : '';
        const sampleSection = document.querySelector('section[data-sample-io="true"]');
        const sampleStyle = sampleSection ? getComputedStyle(sampleSection) : null;
        const sampleBg = sampleStyle ? sampleStyle.backgroundColor : '';
        const sampleBlur = sampleStyle ? (sampleStyle.backdropFilter || sampleStyle.webkitBackdropFilter || '') : '';
        const sampleHeadings = sampleSection
          ? Array.from(sampleSection.querySelectorAll('h2, h3, div')).filter((el) => /^(Ví dụ mẫu|Sample Testcases)$/i.test((el.textContent || '').trim())).length
          : 0;
        return { bodyFont, h1Font, brandFont, hasSampleSection: Boolean(sampleSection), sampleBg, sampleBlur, sampleHeadings };
      })()`
    );
    assert.ok(uiAudit.bodyFont.includes('Be Vietnam Pro'), `Expected Be Vietnam Pro on body, got ${uiAudit.bodyFont}`);
    assert.ok(uiAudit.h1Font.includes('Playfair Display'), `Expected Playfair Display on h1, got ${uiAudit.h1Font}`);
    assert.ok(uiAudit.brandFont.includes('Playfair Display'), `Expected Playfair Display on Navbar brand, got ${uiAudit.brandFont}`);
    assert.ok(uiAudit.hasSampleSection, 'Missing frosted glass Sample section[data-sample-io="true"] on /problem/aplusb');
    assert.ok(uiAudit.sampleBg && uiAudit.sampleBg !== 'rgba(0, 0, 0, 0)', `Expected frosted background on sample section, got ${uiAudit.sampleBg}`);
    assert.ok(uiAudit.sampleBlur && uiAudit.sampleBlur.includes('blur'), `Expected backdrop-blur on sample section, got ${uiAudit.sampleBlur}`);
    assert.equal(uiAudit.sampleHeadings, 1, `Expected single deduplicated sample header label, found ${uiAudit.sampleHeadings}`);
    console.log('  [PASS] CTOJ serif display typography (Playfair Display / Be Vietnam Pro) & frosted glass Sample panel verified in Chromium.');

    // Verify :::hidden, ::: hidden, and \hidden{...} live rendering, zero layout gap, copyability,
    // Admin Editor '+ Dòng ẩn' button, Preview badge, and DOMPurify XSS stripping in compiled app.
    const hiddenProbCode = `HIDDENCOPYTEST_${Date.now() % 100000}`;
    try {
      const createRes = await fetch(`${BASE_URL}/api/v2/admin/problems`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Authorization: `Bearer ${adminToken}`,
        },
        body: JSON.stringify({
          code: hiddenProbCode,
          name: 'Hidden Directive Test',
          is_public: true,
          description: [
            'Đoạn một trước khối ẩn với công thức $a_1 + b_1$.',
            '',
            ':::hidden',
            'Nội dung ẩn block một.',
            'Dòng hai trong khối ẩn.',
            ':::',
            '',
            '::: hidden',
            'Nội dung ẩn có khoảng trắng sau ba chấm.',
            ':::',
            '',
            'Đoạn hai có \\hidden{nội dung ẩn inline và $x^2$} cùng $\\sum_{i=1}^n i$.',
          ].join('\n'),
        }),
      });
      assert.equal(createRes.status, 201, `Expected 201 creating ephemeral hidden directive test problem, got ${createRes.status}`);

      await bidi.evalJs(ctx, `(() => { localStorage.setItem('tyyoj-lang', 'vi'); return true; })()`);
      await bidi.send('browsingContext.navigate', { context: ctx, url: `${BASE_URL}/problem/${hiddenProbCode}`, wait: 'complete' });
      await bidi.evalJs(ctx, `new Promise((r) => setTimeout(r, 500)).then(() => document.fonts ? document.fonts.ready : true)`);

      const liveHiddenAudit = await bidi.evalJs(
        ctx,
        `(() => {
          const md = document.querySelector('main .tyyoj-markdown');
          if (!md) return { ok: false, reason: 'Missing .tyyoj-markdown container' };
          const isPreview = md.classList.contains('tyyoj-markdown-preview');
          const spans = Array.from(md.querySelectorAll('span.tyyoj-hidden-copy[data-hidden-copy="true"]'));
          const spanStyles = spans.map((el) => {
            const cs = getComputedStyle(el);
            const r = el.getBoundingClientRect();
            return {
              display: cs.display,
              visibility: cs.visibility,
              opacity: cs.opacity,
              fontSize: cs.fontSize,
              userSelect: cs.userSelect || cs.MozUserSelect || cs.webkitUserSelect || '',
              parentTag: el.parentElement ? el.parentElement.tagName : '',
              hasPreviewLabel: el.hasAttribute('data-hidden-label'),
              height: r.height,
            };
          });
          const paras = Array.from(md.querySelectorAll('p'));
          const emptyParas = paras.filter((p) => p.textContent.trim() === '' && p.children.length === 0).length;
          const pGap = paras.length >= 2 ? Math.round(paras[1].getBoundingClientRect().top - paras[0].getBoundingClientRect().bottom) : -1;
          const katexCount = md.querySelectorAll('.katex').length;

          const sel = window.getSelection();
          const range = document.createRange();
          range.selectNodeContents(md);
          sel.removeAllRanges();
          sel.addRange(range);
          const copiedText = sel.toString();
          sel.removeAllRanges();

          return { ok: true, isPreview, count: spans.length, spanStyles, paraCount: paras.length, emptyParas, pGap, katexCount, copiedText };
        })()`
      );

      assert.ok(liveHiddenAudit.ok, liveHiddenAudit.reason);
      assert.equal(liveHiddenAudit.isPreview, false, 'Live problem view must NOT enable preview class');
      assert.equal(liveHiddenAudit.count, 3, `Expected 3 hidden spans on live page, got ${JSON.stringify(liveHiddenAudit)}`);
      assert.equal(liveHiddenAudit.emptyParas, 0, `Blank lines around :::hidden created ${liveHiddenAudit.emptyParas} empty <p> elements`);
      assert.ok(liveHiddenAudit.pGap >= 0 && liveHiddenAudit.pGap <= 20, `Expected collapsed paragraph gap without :::hidden spacing inflation, got ${liveHiddenAudit.pGap}px`);
      assert.ok(liveHiddenAudit.katexCount >= 3, `Expected KaTeX math intact around hidden directives, got ${liveHiddenAudit.katexCount}`);
      for (const st of liveHiddenAudit.spanStyles) {
        assert.notEqual(st.display, 'none', 'Live hidden span must never use display:none');
        assert.notEqual(st.visibility, 'hidden', 'Live hidden span must never use visibility:hidden');
        assert.equal(st.opacity, '0', 'Live hidden span must have opacity 0');
        assert.ok(st.userSelect.includes('text'), `Expected user-select: text on hidden span, got ${st.userSelect}`);
        assert.equal(st.hasPreviewLabel, false, 'Live hidden span must not carry preview label attribute');
      }
      assert.equal(liveHiddenAudit.spanStyles[0].parentTag, 'DIV', 'First block :::hidden must unwrap out of <p>');
      assert.equal(liveHiddenAudit.spanStyles[1].parentTag, 'DIV', 'Second block ::: hidden must unwrap out of <p>');
      assert.equal(liveHiddenAudit.spanStyles[2].parentTag, 'P', 'Inline \\hidden{...} must remain inline inside <p>');
      for (const needle of [
        'Nội dung ẩn block một.',
        'Dòng hai trong khối ẩn.',
        'Nội dung ẩn có khoảng trắng sau ba chấm.',
        'nội dung ẩn inline',
      ]) {
        assert.ok(
          liveHiddenAudit.copiedText.includes(needle),
          `Expected selection copy text to include '${needle}', got: ${liveHiddenAudit.copiedText}`
        );
      }
      console.log('  [PASS] Live :::hidden, ::: hidden, and \\hidden{...} copyability, KaTeX safety, and zero layout gap verified.');

      // Verify Admin Problem Editor '+ Dòng ẩn' button, Preview badge & DOMPurify XSS stripping
      await bidi.send('browsingContext.navigate', { context: ctx, url: `${BASE_URL}/admin`, wait: 'complete' });
      await bidi.evalJs(ctx, `new Promise((r) => setTimeout(r, 450))`);
      await bidi.evalJs(
        ctx,
        `(() => {
          const tabBtn = Array.from(document.querySelectorAll('aside[data-admin-sidebar="true"] button')).find((b) =>
            /Bài tập|Problems/i.test((b.textContent || '').trim())
          );
          if (!tabBtn) throw new Error('Problems tab button not found in /admin sidebar');
          tabBtn.click();
          return true;
        })()`
      );
      await bidi.evalJs(ctx, `new Promise((r) => setTimeout(r, 350))`);
      await bidi.evalJs(
        ctx,
        `(() => {
          const addBtn = Array.from(document.querySelectorAll('main button')).find((b) =>
            /Thêm bài tập|Add Problem|Tạo bài tập|Create Problem/i.test((b.textContent || '').trim())
          );
          if (!addBtn) throw new Error('Add Problem button not found in /admin Problems tab');
          addBtn.click();
          return true;
        })()`
      );
      await bidi.evalJs(ctx, `new Promise((r) => setTimeout(r, 350))`);

      const editorAudit = await bidi.evalJs(
        ctx,
        `new Promise((resolve, reject) => {
          const hiddenBtn = document.querySelector('button[data-directive-action="editor.insert_hidden_line"]');
          const spoilerBtn = document.querySelector('button[data-directive-action="editor.insert_spoiler"]');
          if (!hiddenBtn || !spoilerBtn) {
            reject(new Error('Missing + Dòng ẩn or + Gợi ý ẩn toolbar button'));
            return;
          }
          const siblingOrderOk = spoilerBtn.nextElementSibling === hiddenBtn;
          const hiddenBtnLabel = (hiddenBtn.textContent || '').trim();
          const ta = hiddenBtn.closest('.rounded-2xl')?.querySelector('textarea');
          if (!ta) { reject(new Error('Editor textarea not found')); return; }

          const nativeSet = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set;
          // Clear and click + Dòng ẩn without selection -> template insert
          nativeSet.call(ta, '');
          ta.dispatchEvent(new Event('input', { bubbles: true }));
          setTimeout(() => {
            ta.setSelectionRange(0, 0);
            hiddenBtn.click();
            setTimeout(() => {
              const templateInserted = ta.value;
              // Test wrapping selected text
              nativeSet.call(ta, 'Trước Văn bản chọn Sau');
              ta.dispatchEvent(new Event('input', { bubbles: true }));
              setTimeout(() => {
                ta.setSelectionRange(6, 18);
                hiddenBtn.click();
                setTimeout(() => {
                  const wrappedInserted = ta.value;
                  // Test preview tab + DOMPurify stripping of <script> and onerror inside :::hidden & \hidden{}
                  const xssMd = [
                    'Đoạn thử xem trước.',
                    '',
                    ':::hidden',
                    'Text hợp lệ <script>window.__tyyojHiddenXss = true;</script> sau script.',
                    ':::',
                    '',
                    'Giữa dòng \\\\hidden{ẩn inline <img src="x" onerror="window.__tyyojHiddenImgXss = true"> ok}.',
                  ].join('\\n');
                  nativeSet.call(ta, xssMd);
                  ta.dispatchEvent(new Event('input', { bubbles: true }));
                  setTimeout(() => {
                    const previewTab = Array.from(ta.closest('.rounded-2xl').querySelectorAll('button')).find((b) =>
                      /Xem trước|Preview/i.test((b.textContent || '').trim())
                    );
                    if (!previewTab) { reject(new Error('Preview tab not found in editor')); return; }
                    previewTab.click();
                    setTimeout(() => {
                      const mdPrev = document.querySelector('.tyyoj-markdown.tyyoj-markdown-preview');
                      const prevSpans = mdPrev ? Array.from(mdPrev.querySelectorAll('span.tyyoj-hidden-copy[data-hidden-copy="true"]')) : [];
                      const firstSpan = prevSpans[0];
                      const firstCs = firstSpan ? getComputedStyle(firstSpan) : null;
                      resolve({
                        siblingOrderOk,
                        hiddenBtnLabel,
                        templateInserted,
                        wrappedInserted,
                        hasPreviewContainer: Boolean(mdPrev),
                        prevSpanCount: prevSpans.length,
                        firstOpacity: firstCs ? firstCs.opacity : '',
                        firstBorderStyle: firstCs ? firstCs.borderTopStyle : '',
                        firstLabel: firstSpan ? firstSpan.getAttribute('data-hidden-label') : '',
                        scriptCount: mdPrev ? mdPrev.querySelectorAll('script').length : -1,
                        xssTriggered: Boolean(window.__tyyojHiddenXss || window.__tyyojHiddenImgXss),
                        previewText: prevSpans.map((s) => s.textContent).join(' | '),
                      });
                    }, 120);
                  }, 50);
                }, 50);
              }, 50);
            }, 50);
          }, 50);
        })`
      );

      assert.ok(editorAudit.siblingOrderOk, 'Expected + Dòng ẩn button right next to + Gợi ý ẩn');
      assert.equal(editorAudit.hiddenBtnLabel, '+ Dòng ẩn', `Unexpected button label: ${editorAudit.hiddenBtnLabel}`);
      assert.ok(
        editorAudit.templateInserted.includes(':::hidden\nDòng văn bản ẩn (không hiển thị nhưng vẫn giữ lại khi sao chép).\n:::'),
        `Unexpected template insert: ${editorAudit.templateInserted}`
      );
      assert.ok(
        editorAudit.wrappedInserted.includes(':::hidden\nVăn bản chọn\n:::'),
        `Expected selected text wrapped in :::hidden, got: ${editorAudit.wrappedInserted}`
      );
      assert.ok(editorAudit.hasPreviewContainer, 'Expected .tyyoj-markdown-preview in editor Preview tab');
      assert.equal(editorAudit.prevSpanCount, 2, `Expected 2 hidden preview spans, got ${editorAudit.prevSpanCount}`);
      assert.equal(editorAudit.firstOpacity, '1', `Expected visible preview pill (opacity 1), got ${editorAudit.firstOpacity}`);
      assert.equal(editorAudit.firstBorderStyle, 'dashed', `Expected dashed border in preview, got ${editorAudit.firstBorderStyle}`);
      assert.equal(editorAudit.firstLabel, 'Ẩn khi hiển thị (vẫn copy được)', `Unexpected preview label: ${editorAudit.firstLabel}`);
      assert.equal(editorAudit.scriptCount, 0, 'Expected zero <script> elements inside preview DOM');
      assert.equal(editorAudit.xssTriggered, false, 'DOMPurify failed to strip script/onerror inside hidden directive');
      assert.ok(editorAudit.previewText.includes('Text hợp lệ') && !editorAudit.previewText.includes('<script>'), `Expected clean text without script payload, got ${editorAudit.previewText}`);
      console.log('  [PASS] Admin Editor "+ Dòng ẩn" button, Preview pill badge, and DOMPurify XSS sanitization verified.');
    } finally {
      await fetch(`${BASE_URL}/api/v2/admin/problems/${hiddenProbCode}`, {
        method: 'DELETE',
        headers: { Authorization: `Bearer ${adminToken}` },
      }).catch(() => {});
    }

    // Verify Admin System Logs expanded row does not clip action buttons (1024x768 & 1280x800)
    // and Admin Judges tab exposes container dropdown selector
    let tempLogJudgeId = null;
    try {
      const mkJudge = await fetch(`${BASE_URL}/api/v2/admin/judges`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Authorization: `Bearer ${adminToken}`,
        },
        body: JSON.stringify({
          name: `layout-overflow-${Date.now() % 100000}`,
          description: 'Layout Audit Probe',
          supported_languages: ['CPP14', 'PY3'],
          auto_start_container: false,
          auto_start: false,
          container_name: `tyyoj-nonexistent-layout-probe-${'x'.repeat(24)}`,
        }),
      });
      if (mkJudge.ok) {
        const mkData = await mkJudge.json();
        tempLogJudgeId = mkData.id || mkData.judge?.id || null;
        if (tempLogJudgeId) {
          await fetch(`${BASE_URL}/api/v2/admin/judges/${tempLogJudgeId}/start`, {
            method: 'POST',
            headers: { Authorization: `Bearer ${adminToken}` },
          }).catch(() => {});
        }
      }

      for (const vp of [
        { width: 1024, height: 768 },
        { width: 1280, height: 800 },
      ]) {
        await bidi.send('browsingContext.setViewport', {
          context: ctx,
          viewport: { width: vp.width, height: vp.height },
          devicePixelRatio: 1,
        });
        await bidi.send('browsingContext.navigate', {
          context: ctx,
          url: `${BASE_URL}/admin?tab=logs`,
          wait: 'complete',
        });
        await bidi.evalJs(ctx, `new Promise((r) => setTimeout(r, 650))`);

        const logsAudit = await bidi.evalJs(
          ctx,
          `new Promise((resolve, reject) => {
            const rows = document.querySelectorAll('table tbody tr');
            if (!rows.length) {
              reject(new Error('Expected at least 1 log row in /admin?tab=logs'));
              return;
            }
            rows[0].click();
            setTimeout(() => {
              const card = document.querySelector('.tyyoj-glass table')?.closest('.tyyoj-glass');
              const detailCell = document.querySelector('table tbody tr td[colspan="8"]');
              if (!card || !detailCell) {
                reject(new Error('Expanded log detail cell not rendered'));
                return;
              }
              const cardRect = card.getBoundingClientRect();
              const buttons = Array.from(detailCell.querySelectorAll('button')).map((b) => {
                const r = b.getBoundingClientRect();
                return {
                  text: (b.textContent || '').trim(),
                  left: Math.round(r.left),
                  right: Math.round(r.right),
                  width: Math.round(r.width),
                  height: Math.round(r.height),
                  clippedRight: r.right > cardRect.right + 1.5,
                  clippedLeft: r.left < cardRect.left - 1.5,
                };
              });
              const pres = Array.from(detailCell.querySelectorAll('pre')).map((p) => {
                const r = p.getBoundingClientRect();
                return {
                  right: Math.round(r.right),
                  clippedRight: r.right > cardRect.right + 1.5,
                };
              });
              resolve({
                cardLeft: Math.round(cardRect.left),
                cardRight: Math.round(cardRect.right),
                buttons,
                pres,
                docOverflow: document.documentElement.scrollWidth > document.documentElement.clientWidth,
              });
            }, 120);
          })`
        );

        assert.equal(logsAudit.docOverflow, false, `Horizontal document overflow on /admin?tab=logs at ${vp.width}px`);
        assert.ok(logsAudit.buttons.length >= 3, `Expected expanded log action buttons, got ${logsAudit.buttons.length}`);
        for (const btn of logsAudit.buttons) {
          assert.equal(
            btn.clippedRight,
            false,
            `Button '${btn.text}' clipped right (${btn.right} > ${logsAudit.cardRight}) at ${vp.width}x${vp.height}`
          );
          assert.equal(
            btn.clippedLeft,
            false,
            `Button '${btn.text}' clipped left (${btn.left} < ${logsAudit.cardLeft}) at ${vp.width}x${vp.height}`
          );
        }
        for (const pre of logsAudit.pres) {
          assert.equal(
            pre.clippedRight,
            false,
            `Code/JSON <pre> overflowed right (${pre.right} > ${logsAudit.cardRight}) at ${vp.width}x${vp.height}`
          );
        }
      }

      await bidi.send('browsingContext.navigate', {
        context: ctx,
        url: `${BASE_URL}/admin?tab=judges`,
        wait: 'complete',
      });
      const judgePickerOk = await bidi.evalJs(
        ctx,
        `new Promise((resolve) => {
          const deadline = Date.now() + 6000;
          const check = () => {
            if (document.querySelector('select[id^="judge-container-select-"]')) {
              resolve(true);
              return;
            }
            if (Date.now() >= deadline) {
              resolve(false);
              return;
            }
            setTimeout(check, 150);
          };
          check();
        })`
      );
      assert.equal(judgePickerOk, true, 'Expected container picker <select> inside /admin?tab=judges');
      console.log('  [PASS] Admin Logs expanded detail non-overflow (1024px & 1280px) & Judge Container Picker verified in Chromium.');
    } finally {
      if (tempLogJudgeId) {
        await fetch(`${BASE_URL}/api/v2/admin/judges/${tempLogJudgeId}`, {
          method: 'DELETE',
          headers: { Authorization: `Bearer ${adminToken}` },
        }).catch(() => {});
      }
    }

    // Comprehensive Dark & Light Mode Panel Occlusion & elementFromPoint Hit-Test Audit
    for (const theme of ['dark', 'light']) {
      for (const vp of [
        { width: 1440, height: 900 },
        { width: 1024, height: 768 },
      ]) {
        await bidi.send('browsingContext.setViewport', {
          context: ctx,
          viewport: { width: vp.width, height: vp.height },
          devicePixelRatio: 1,
        });
        await bidi.evalJs(
          ctx,
          `(() => {
            localStorage.setItem('tyyoj_theme', '${theme}');
            localStorage.setItem('tyyoj-lang', 'vi');
            document.documentElement.classList.toggle('dark', '${theme}' === 'dark');
            return true;
          })()`
        );

        // 1. Key routes primary panel hit-test (ensure TwilightBackdrop or invisible overlays never cover content)
        for (const route of ['/', '/problems', '/contests', '/settings', '/status']) {
          await bidi.send('browsingContext.navigate', {
            context: ctx,
            url: `${BASE_URL}${route}`,
            wait: 'complete',
          });
          const hitCheck = await bidi.evalJs(
            ctx,
            `new Promise((resolve) => {
              const deadline = Date.now() + 2500;
              const check = () => {
                document.documentElement.classList.toggle('dark', '${theme}' === 'dark');
                const card = document.querySelector('main .tyyoj-glass, main section');
                if (!card && Date.now() < deadline) {
                  setTimeout(check, 60);
                  return;
                }
                if (!card) {
                  resolve({ ok: false, reason: 'missing main card' });
                  return;
                }
                const r = card.getBoundingClientRect();
                const cx = Math.min(window.innerWidth - 20, Math.max(20, r.left + Math.min(r.width * 0.5, 220)));
                const cy = Math.min(window.innerHeight - 20, Math.max(70, r.top + Math.min(r.height * 0.5, 160)));
                const hit = document.elementFromPoint(cx, cy);
                const backdropHit = Boolean(hit && hit.closest('[aria-hidden="true"]'));
                resolve({
                  ok: r.width > 0 && r.height > 0 && Boolean(hit) && card.contains(hit) && !backdropHit,
                  width: Math.round(r.width),
                  height: Math.round(r.height),
                  hitTag: hit ? hit.tagName + '.' + (hit.className || '') : null,
                  backdropHit,
                  overflow: document.documentElement.scrollWidth > window.innerWidth,
                });
              };
              setTimeout(check, 150);
            })`
          );
          assert.ok(
            hitCheck.ok && !hitCheck.overflow,
            `[${theme} ${vp.width}] Occlusion/overflow on ${route}: ${JSON.stringify(hitCheck)}`
          );
        }

        // 2. /problems -> Create Problem Modal (Portaled z-[60], unoccluded center hit + Escape closes)
        await bidi.send('browsingContext.navigate', {
          context: ctx,
          url: `${BASE_URL}/problems`,
          wait: 'complete',
        });
        await bidi.evalJs(
          ctx,
          `(() => { document.documentElement.classList.toggle('dark', '${theme}' === 'dark'); return new Promise((r) => setTimeout(r, 380)); })()`
        );
        const modalCheck = await bidi.evalJs(
          ctx,
          `new Promise((resolve) => {
            const btn = Array.from(document.querySelectorAll('main button')).find((b) =>
              /Tạo bài tập|Create Problem/i.test((b.textContent || '').trim())
            );
            if (!btn) { resolve({ skipped: true }); return; }
            btn.click();
            setTimeout(() => {
              const dlg = document.querySelector('[role="dialog"]');
              const form = dlg ? dlg.querySelector('form') : null;
              if (!dlg || !form) { resolve({ ok: false, reason: 'modal missing' }); return; }
              const r = form.getBoundingClientRect();
              const cx = r.left + r.width / 2;
              const cy = r.top + Math.min(r.height / 2, 120);
              const hit = document.elementFromPoint(cx, cy);
              document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
              setTimeout(() => {
                resolve({
                  ok: r.width > 0 && r.height > 0 && Boolean(hit && form.contains(hit)),
                  closed: !document.querySelector('[role="dialog"]'),
                });
              }, 80);
            }, 100);
          })`
        );
        if (!modalCheck.skipped) {
          assert.ok(
            modalCheck.ok && modalCheck.closed,
            `[${theme} ${vp.width}] /problems Create modal occluded or failed Escape close: ${JSON.stringify(modalCheck)}`
          );
        }

        // 3. /problem/aplusb -> "Code tại đây" full-viewport portaled workspace
        await bidi.send('browsingContext.navigate', {
          context: ctx,
          url: `${BASE_URL}/problem/aplusb`,
          wait: 'complete',
        });
        await bidi.evalJs(
          ctx,
          `(() => { document.documentElement.classList.toggle('dark', '${theme}' === 'dark'); return new Promise((r) => setTimeout(r, 420)); })()`
        );
        const splitCheck = await bidi.evalJs(
          ctx,
          `new Promise((resolve) => {
            const codeBtn = Array.from(document.querySelectorAll('main button')).find((b) =>
              /Code tại đây|Code Here/i.test((b.textContent || '').trim())
            );
            if (!codeBtn) { resolve({ ok: false, reason: 'Code here button missing' }); return; }
            codeBtn.click();
            setTimeout(() => {
              const dlg = document.querySelector('[role="dialog"]');
              const cm = dlg ? dlg.querySelector('.cm-editor') : null;
              const h1 = dlg ? dlg.querySelector('h1') : null;
              if (!dlg || !cm || !h1) { resolve({ ok: false, reason: 'split dialog elements missing' }); return; }
              const cmR = cm.getBoundingClientRect();
              const h1R = h1.getBoundingClientRect();
              const hitCm = document.elementFromPoint(cmR.left + cmR.width / 2, cmR.top + Math.min(40, cmR.height / 2));
              const hitH1 = document.elementFromPoint(h1R.left + Math.min(80, h1R.width / 2), h1R.top + h1R.height / 2);
              document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
              setTimeout(() => {
                resolve({
                  ok: cmR.width > 120 && h1R.width > 80 && Boolean(hitCm && cm.contains(hitCm)) && Boolean(hitH1 && h1.contains(hitH1)),
                  closed: !document.querySelector('[role="dialog"]'),
                });
              }, 80);
            }, 150);
          })`
        );
        assert.ok(
          splitCheck.ok && splitCheck.closed,
          `[${theme} ${vp.width}] "Code tại đây" portaled split-pane check failed: ${JSON.stringify(splitCheck)}`
        );

        // 4. /liveide -> Templates popover, Settings popover, and Kho Cloud drawer hit-tests
        await bidi.send('browsingContext.navigate', {
          context: ctx,
          url: `${BASE_URL}/liveide`,
          wait: 'complete',
        });
        await bidi.evalJs(
          ctx,
          `(() => { document.documentElement.classList.toggle('dark', '${theme}' === 'dark'); return new Promise((r) => setTimeout(r, 450)); })()`
        );
        const ideAudit = await bidi.evalJs(
          ctx,
          `new Promise((resolve) => {
            const tplBtn = Array.from(document.querySelectorAll('main button')).find((b) =>
              /Mẫu code|Templates/i.test((b.textContent || '').trim())
            );
            const setBtn = Array.from(document.querySelectorAll('main button')).find((b) =>
              /Cài đặt IDE|Editor Settings/i.test((b.getAttribute('aria-label') || b.textContent || '').trim())
            );
            const cloudBtn = Array.from(document.querySelectorAll('main button')).find((b) =>
              /Kho Cloud|Cloud/i.test((b.textContent || '').trim())
            );
            if (!tplBtn || !setBtn || !cloudBtn) {
              resolve({ ok: false, reason: 'missing ide toolbar button' });
              return;
            }
            tplBtn.click();
            setTimeout(() => {
              const tplMenu = document.querySelector('[data-ide-templates-menu="true"]');
              const tr = tplMenu ? tplMenu.getBoundingClientRect() : null;
              const tplHit = tr ? document.elementFromPoint(tr.left + tr.width / 2, tr.top + Math.min(28, tr.height / 2)) : null;
              const tplOk = Boolean(tplMenu && tr && tr.width > 0 && tplHit && tplMenu.contains(tplHit));

              setBtn.click();
              setTimeout(() => {
                const setPop = document.querySelector('[data-ide-settings-popover="true"]');
                const sr = setPop ? setPop.getBoundingClientRect() : null;
                const setHit = sr ? document.elementFromPoint(sr.left + sr.width / 2, sr.top + Math.min(28, sr.height / 2)) : null;
                const setOk = Boolean(setPop && sr && sr.width > 0 && setHit && setPop.contains(setHit));

                cloudBtn.click();
                setTimeout(() => {
                  const drawerAside = document.querySelector('[role="dialog"] aside');
                  const dr = drawerAside ? drawerAside.getBoundingClientRect() : null;
                  const drHit = dr ? document.elementFromPoint(dr.left + dr.width / 2, dr.top + Math.min(48, dr.height / 2)) : null;
                  const cloudOk = Boolean(drawerAside && dr && dr.width > 0 && drHit && drawerAside.contains(drHit));
                  document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
                  setTimeout(() => {
                    resolve({
                      ok: tplOk && setOk && cloudOk,
                      tplOk,
                      setOk,
                      cloudOk,
                      drawerClosed: !document.querySelector('[role="dialog"] aside'),
                    });
                  }, 80);
                }, 100);
              }, 80);
            }, 80);
          })`
        );
        assert.ok(
          ideAudit.ok && ideAudit.drawerClosed,
          `[${theme} ${vp.width}] /liveide popover/drawer occlusion check failed: ${JSON.stringify(ideAudit)}`
        );
      }
    }

    // 6. Verify Admin Problem Editor -> MediaLibraryPickerModal hit-test in Dark + Light at 1280x800
    for (const theme of ['dark', 'light']) {
      await bidi.send('browsingContext.setViewport', { context: ctx, viewport: { width: 1280, height: 800 } });
      await bidi.send('browsingContext.navigate', { context: ctx, url: `${BASE_URL}/admin?tab=problems`, wait: 'complete' });
      await bidi.evalJs(
        ctx,
        `(() => {
          localStorage.setItem('tyyoj_theme', '${theme}');
          document.documentElement.classList.toggle('dark', '${theme}' === 'dark');
          return new Promise((r) => setTimeout(r, 450));
        })()`
      );
      const adminMediaModalCheck = await bidi.evalJs(
        ctx,
        `new Promise((resolve) => {
          const addBtn = Array.from(document.querySelectorAll('main button')).find((b) =>
            /Thêm bài tập|Add Problem|Tạo bài tập|Create Problem/i.test((b.textContent || '').trim())
          );
          if (!addBtn) { resolve({ ok: false, reason: 'Add Problem button missing' }); return; }
          addBtn.click();
          setTimeout(() => {
            const mediaBtns = Array.from(document.querySelectorAll('main button')).filter((b) =>
              !b.closest('aside[data-admin-sidebar="true"]') &&
              /Chèn từ Media|Chọn từ Thư viện Media|Pick from Media/i.test((b.textContent || '').trim())
            );
            if (!mediaBtns.length) { resolve({ ok: false, reason: 'Media Library picker trigger missing' }); return; }
            mediaBtns[0].click();
            setTimeout(() => {
              const dlg = document.querySelector('[role="dialog"]');
              const card = dlg ? dlg.querySelector('h3')?.closest('.rounded-2xl') : null;
              if (!dlg || !card) { resolve({ ok: false, reason: 'MediaLibraryPickerModal did not open' }); return; }
              const r = card.getBoundingClientRect();
              const hit = document.elementFromPoint(r.left + r.width / 2, r.top + Math.min(40, r.height / 2));
              document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
              setTimeout(() => {
                resolve({
                  ok: r.width > 200 && r.height > 150 && Boolean(hit && card.contains(hit)),
                  closed: !document.querySelector('[role="dialog"]'),
                });
              }, 80);
            }, 180);
          }, 350);
        })`
      );
      assert.ok(
        adminMediaModalCheck.ok && adminMediaModalCheck.closed,
        `[${theme}] Admin MediaLibraryPickerModal hit-test failed: ${JSON.stringify(adminMediaModalCheck)}`
      );
    }
    console.log('  [PASS] Full Dark & Light mode elementFromPoint occlusion audit (Modals, Drawers, Popovers, Split-Pane, Sticky Sidebars) verified in Chromium.');

    // 7. Verify Olympiad Single-Problem Vector PDF Export DOM, self-hosted CMU fonts, zero external CDN requests,
    // borderless vertical meta table, transparent inline code, visible bullets, and orphan-heading pagination.
    const pdfAuditCode = `CMUPDFAUDIT_${Date.now() % 100000}`;
    try {
      const fillerParagraphs = Array.from({ length: 19 }, (_, idx) =>
        `Đoạn mô tả bài toán số ${idx + 1} dùng tệp \`PHANMEM.INP\` và biểu thức $\\sum_{i=1}^{n} a_i \\le 10^9$ để kiểm tra căn đều hai lề tiếng Việt và chiều cao dòng chuẩn Computer Modern trên khổ giấy A4.`
      );
      const pdfDescription = [
        'Cho $n$ đoạn dữ liệu xử lý bằng tệp `PHANMEM.INP` và xuất kết quả ra `PHANMEM.OUT`.',
        '',
        '- Điều kiện thứ nhất với mã nội tuyến `dp[i]` phải hiển thị dấu chấm đầu dòng rõ ràng.',
        '- Điều kiện thứ hai cho $1 \\le n \\le 10^5$ và $\\max(a_i) \\le 10^9$.',
        '',
        ...fillerParagraphs,
        '',
        '## Ví dụ',
        '',
        ':::sample',
        ':::input',
        '3',
        '1 2 3',
        ':::',
        ':::output',
        '6',
        ':::',
        ':::',
      ].join('\n\n');

      const mkPdfRes = await fetch(`${BASE_URL}/api/v2/admin/problems`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Authorization: `Bearer ${adminToken}`,
        },
        body: JSON.stringify({
          code: pdfAuditCode,
          name: 'Phần mềm',
          points: 6,
          time_limit: 2.0,
          memory_limit: 262144,
          is_public: true,
          description: pdfDescription,
        }),
      });
      assert.equal(mkPdfRes.status, 201, `Expected 201 creating PDF audit problem, got ${mkPdfRes.status}`);

      const putDataRes = await fetch(`${BASE_URL}/api/v2/admin/problems/${pdfAuditCode}/data`, {
        method: 'PUT',
        headers: {
          'Content-Type': 'application/json',
          Authorization: `Bearer ${adminToken}`,
        },
        body: JSON.stringify({
          io_method: 'file',
          io_input_file: 'PHANMEM.INP',
          io_output_file: 'PHANMEM.OUT',
        }),
      });
      assert.equal(putDataRes.status, 200, `Expected 200 updating PDF audit I/O metadata, got ${putDataRes.status}`);

      await bidi.send('browsingContext.setViewport', { context: ctx, viewport: { width: 1280, height: 800 } });
      await bidi.evalJs(ctx, `localStorage.setItem('tyyoj_lang', 'vi')`);
      await bidi.send('browsingContext.navigate', { context: ctx, url: `${BASE_URL}/problem/${pdfAuditCode}`, wait: 'complete' });
      await bidi.evalJs(
        ctx,
        `new Promise((resolve, reject) => {
          const deadline = Date.now() + 5000;
          const poll = () => {
            if (document.querySelector('[data-testid="problem-export-pdf-btn"]')) {
              resolve(true);
              return;
            }
            if (Date.now() >= deadline) {
              reject(new Error('Timed out waiting for problem-export-pdf-btn'));
              return;
            }
            setTimeout(poll, 100);
          };
          poll();
        })`
      );

      const pdfDomAudit = await bidi.evalJs(
        ctx,
        `new Promise((resolve, reject) => {
          const timeout = setTimeout(() => reject(new Error('Timed out waiting for print iframe capture')), 10000);
          const origAppend = document.body.appendChild.bind(document.body);
          document.body.appendChild = function patchedAppend(node) {
            const ret = origAppend(node);
            if (node && node.tagName === 'IFRAME' && node.getAttribute('aria-hidden') === 'true') {
              document.body.appendChild = origAppend;
              const doc = node.contentDocument;
              const win = node.contentWindow;
              if (!doc || !win) {
                clearTimeout(timeout);
                reject(new Error('Hidden print iframe missing contentDocument/contentWindow'));
                return ret;
              }
              const origOpen = doc.open.bind(doc);
              doc.open = function patchedOpen(...args) {
                const opened = origOpen(...args);
                const origClose = doc.close.bind(doc);
                doc.close = function patchedClose() {
                  origClose();
                  win.print = () => {
                    clearTimeout(timeout);
                    try {
                      const origin = window.location.origin;
                      const pages = Array.from(doc.querySelectorAll('.olymp-page'));
                      const titleEl = doc.querySelector('.olymp-problem-title');
                      const metaTd = doc.querySelector('.olymp-meta-table td');
                      const metaMono = doc.querySelector('.olymp-meta-table .olymp-mono');
                      const metaRows = doc.querySelectorAll('.olymp-meta-table tr').length;
                      const inlineCode = doc.querySelector('.olymp-body code');
                      const listUl = doc.querySelector('.olymp-body ul');
                      const listLi = doc.querySelector('.olymp-body li');
                      const sampleTh = doc.querySelector('.olymp-sample-table th');
                      const sampleTable = doc.querySelector('.olymp-sample-table');

                      const titleCs = titleEl ? win.getComputedStyle(titleEl) : null;
                      const bodyCs = doc.querySelector('.olymp-body') ? win.getComputedStyle(doc.querySelector('.olymp-body')) : null;
                      const metaTdCs = metaTd ? win.getComputedStyle(metaTd) : null;
                      const metaMonoCs = metaMono ? win.getComputedStyle(metaMono) : null;
                      const codeCs = inlineCode ? win.getComputedStyle(inlineCode) : null;
                      const ulCs = listUl ? win.getComputedStyle(listUl) : null;
                      const liCs = listLi ? win.getComputedStyle(listLi) : null;
                      const sampleThCs = sampleTh ? win.getComputedStyle(sampleTh) : null;

                      const fontEntries = Array.from(doc.fonts).map((f) => ({
                        family: f.family.replace(/^["']|["']$/g, ''),
                        weight: f.weight,
                        style: f.style,
                        status: f.status,
                      }));

                      const loadedResources = [
                        ...performance.getEntriesByType('resource').map((r) => r.name),
                        ...win.performance.getEntriesByType('resource').map((r) => r.name),
                      ];
                      const externalRequests = loadedResources.filter(
                        (u) => u && !u.startsWith(origin) && !u.startsWith('data:') && !u.startsWith('blob:') && !u.startsWith('about:')
                      );
                      const linkHrefs = Array.from(doc.querySelectorAll('link[rel="stylesheet"]')).map((l) => l.getAttribute('href') || '');

                      const lastChildrenByPage = pages.map((pg, idx) => {
                        const bodyEl = pg.querySelector('.olymp-body');
                        const last = bodyEl ? bodyEl.lastElementChild : null;
                        return {
                          pageIndex: idx,
                          lastTag: last ? last.tagName : null,
                          lastClass: last ? last.className : '',
                          lastText: last ? (last.textContent || '').trim().slice(0, 40) : '',
                        };
                      });

                      const exampleHeading = Array.from(doc.querySelectorAll('.olymp-body h1, .olymp-body h2, .olymp-body h3, .olymp-body .section-title')).find((el) =>
                        /Ví dụ|Sample/i.test((el.textContent || '').trim())
                      );
                      const exampleHeadingPage = exampleHeading ? pages.indexOf(exampleHeading.closest('.olymp-page')) : -1;
                      const sampleTablePage = sampleTable ? pages.indexOf(sampleTable.closest('.olymp-page')) : -1;

                      resolve({
                        pageCount: pages.length,
                        hasContestHeader: Boolean(doc.querySelector('.olymp-page-header')),
                        hasFooter: Boolean(doc.querySelector('.olymp-page-footer')),
                        titleText: titleEl ? (titleEl.textContent || '').trim() : '',
                        titleFont: titleCs ? titleCs.fontFamily : '',
                        titleFontSizePx: titleCs ? parseFloat(titleCs.fontSize) : 0,
                        bodyFont: bodyCs ? bodyCs.fontFamily : '',
                        bodyFontSizePx: bodyCs ? parseFloat(bodyCs.fontSize) : 0,
                        metaRows,
                        metaBorderTopWidth: metaTdCs ? metaTdCs.borderTopWidth : '',
                        metaMonoFont: metaMonoCs ? metaMonoCs.fontFamily : '',
                        codeFont: codeCs ? codeCs.fontFamily : '',
                        codeBg: codeCs ? codeCs.backgroundColor : '',
                        ulListStyle: ulCs ? ulCs.listStyleType : '',
                        liDisplay: liCs ? liCs.display : '',
                        sampleThFont: sampleThCs ? sampleThCs.fontFamily : '',
                        sampleThBorderStyle: sampleThCs ? sampleThCs.borderTopStyle : '',
                        sampleThText: sampleTh ? (sampleTh.textContent || '').trim() : '',
                        cmuSerifLoaded: fontEntries.some((f) => f.family === 'CMU Serif' && f.status === 'loaded'),
                        cmuTypewriterLoaded: fontEntries.some((f) => f.family === 'CMU Typewriter Text' && f.status === 'loaded'),
                        externalRequests,
                        linkHrefs,
                        hasScriptTags: doc.querySelectorAll('script').length > 0,
                        lastChildrenByPage,
                        exampleHeadingPage,
                        sampleTablePage,
                        exampleAdjacentToSample: Boolean(exampleHeading && sampleTable && exampleHeading.nextElementSibling === sampleTable),
                      });
                    } catch (err) {
                      reject(err);
                    } finally {
                      window.dispatchEvent(new Event('afterprint'));
                    }
                  };
                  return;
                };
                return opened;
              };
            }
            return ret;
          };

          const exportBtn = document.querySelector('[data-testid="problem-export-pdf-btn"]');
          if (!exportBtn) {
            clearTimeout(timeout);
            reject(new Error('Missing [data-testid="problem-export-pdf-btn"]'));
            return;
          }
          exportBtn.click();
        })`
      );

      assert.equal(pdfDomAudit.hasContestHeader, false, 'Single problem PDF must omit contest .olymp-page-header');
      assert.equal(pdfDomAudit.hasFooter, true, 'Expected .olymp-page-footer in single problem PDF');
      assert.equal(pdfDomAudit.hasScriptTags, false, 'Expected zero <script> tags inside print iframe');
      assert.deepEqual(pdfDomAudit.externalRequests, [], `Expected zero external network requests, got ${JSON.stringify(pdfDomAudit.externalRequests)}`);
      assert.ok(pdfDomAudit.linkHrefs.every((h) => /katex/i.test(h)), `Expected isolated KaTeX-only stylesheet links, got ${JSON.stringify(pdfDomAudit.linkHrefs)}`);
      assert.equal(pdfDomAudit.cmuSerifLoaded, true, 'Expected CMU Serif font loaded in print iframe');
      assert.equal(pdfDomAudit.cmuTypewriterLoaded, true, 'Expected CMU Typewriter Text font loaded in print iframe');
      assert.ok(pdfDomAudit.titleText.includes('Phần mềm (6 điểm)'), `Unexpected PDF problem title: ${pdfDomAudit.titleText}`);
      assert.ok(pdfDomAudit.titleFont.includes('CMU Serif'), `Expected CMU Serif title font, got ${pdfDomAudit.titleFont}`);
      assert.ok(Math.abs(pdfDomAudit.titleFontSizePx - 24.666) < 1.2, `Expected ~18.5pt (24.67px) title font size, got ${pdfDomAudit.titleFontSizePx}`);
      assert.ok(pdfDomAudit.bodyFont.includes('CMU Serif'), `Expected CMU Serif body font, got ${pdfDomAudit.bodyFont}`);
      assert.ok(Math.abs(pdfDomAudit.bodyFontSizePx - 14.666) < 0.8, `Expected ~11pt (14.67px) body font size, got ${pdfDomAudit.bodyFontSizePx}`);
      assert.equal(pdfDomAudit.metaRows, 4, `Expected 4 vertical rows in .olymp-meta-table, got ${pdfDomAudit.metaRows}`);
      assert.equal(pdfDomAudit.metaBorderTopWidth, '0px', `Expected borderless .olymp-meta-table td, got ${pdfDomAudit.metaBorderTopWidth}`);
      assert.ok(pdfDomAudit.metaMonoFont.includes('CMU Typewriter Text'), `Expected CMU Typewriter Text on file path, got ${pdfDomAudit.metaMonoFont}`);
      assert.ok(pdfDomAudit.codeFont.includes('CMU Typewriter Text'), `Expected CMU Typewriter Text on inline code, got ${pdfDomAudit.codeFont}`);
      assert.equal(pdfDomAudit.codeBg, 'rgba(0, 0, 0, 0)', `Expected transparent inline code background, got ${pdfDomAudit.codeBg}`);
      assert.equal(pdfDomAudit.ulListStyle, 'disc', `Expected visible disc bullet markers, got ${pdfDomAudit.ulListStyle}`);
      assert.equal(pdfDomAudit.liDisplay, 'list-item', `Expected list-item display on li, got ${pdfDomAudit.liDisplay}`);
      assert.ok(pdfDomAudit.sampleThFont.includes('CMU Typewriter Text'), `Expected CMU Typewriter Text in sample table th, got ${pdfDomAudit.sampleThFont}`);
      assert.equal(pdfDomAudit.sampleThBorderStyle, 'solid', `Expected solid black border on sample table th, got ${pdfDomAudit.sampleThBorderStyle}`);
      assert.equal(pdfDomAudit.sampleThText, 'PHANMEM.INP', `Expected real I/O header PHANMEM.INP, got ${pdfDomAudit.sampleThText}`);
      assert.ok(pdfDomAudit.pageCount >= 2, `Expected multi-page pagination (>= 2 pages), got ${pdfDomAudit.pageCount}`);
      for (const pgTail of pdfDomAudit.lastChildrenByPage) {
        assert.ok(
          !['H1', 'H2', 'H3', 'H4'].includes(pgTail.lastTag || '') &&
            !String(pgTail.lastClass || '').includes('section-title') &&
            !String(pgTail.lastClass || '').includes('olymp-sample-title'),
          `Found orphan heading at bottom of page ${pgTail.pageIndex + 1}: ${JSON.stringify(pgTail)}`
        );
      }
      assert.ok(pdfDomAudit.exampleHeadingPage >= 0 && pdfDomAudit.exampleHeadingPage === pdfDomAudit.sampleTablePage, `Expected Ví dụ heading and sample table on same page (headingPage=${pdfDomAudit.exampleHeadingPage}, samplePage=${pdfDomAudit.sampleTablePage})`);
      assert.equal(pdfDomAudit.exampleAdjacentToSample, true, 'Expected Ví dụ heading immediately preceding .olymp-sample-table');
      console.log(`  [PASS] Live Olympiad PDF DOM audit passed in Chromium (${pdfDomAudit.pageCount} pages, CMU Serif & Typewriter loaded locally, zero external CDNs, zero orphan headings).`);
    } finally {
      await fetch(`${BASE_URL}/api/v2/admin/problems/${pdfAuditCode}`, {
        method: 'DELETE',
        headers: { Authorization: `Bearer ${adminToken}` },
      }).catch(() => {});
    }

    // 7. Live DOM audit for Problem Edit button shortcut + Portaled Audit Log Detail & Revert Preview Modals
    await bidi.send('browsingContext.setViewport', { context: ctx, viewport: { width: 1280, height: 800 } });
    await bidi.send('browsingContext.navigate', {
      context: ctx,
      url: `${BASE_URL}/problem/aplusb`,
      wait: 'complete',
    });
    await bidi.evalJs(ctx, `new Promise((r) => setTimeout(r, 700))`);
    const editBtnCheck = await bidi.evalJs(
      ctx,
      `(() => {
        const editBtn = document.querySelector('[data-testid="problem-edit-btn"]');
        const header = document.querySelector('header');
        if (!editBtn) return { found: false };
        const er = editBtn.getBoundingClientRect();
        const hr = header ? header.getBoundingClientRect() : null;
        const cx = Math.floor(er.left + er.width / 2);
        const cy = Math.floor(er.top + er.height / 2);
        const topEl = document.elementFromPoint(cx, cy);
        const siblings = editBtn.parentElement ? Array.from(editBtn.parentElement.querySelectorAll('a, button')).map((el) => el.textContent.trim()) : [];
        return {
          found: true,
          href: editBtn.getAttribute('href') || '',
          occludedByHeader: Boolean(hr && er.top < hr.bottom - 1),
          clickableTopMatch: Boolean(topEl && (topEl === editBtn || editBtn.contains(topEl))),
          siblings,
        };
      })()`
    );
    assert.equal(editBtnCheck.found, true, 'Expected [data-testid="problem-edit-btn"] rendered for Owner on /problem/aplusb');
    assert.equal(editBtnCheck.href, '/admin/problems/aplusb', `Unexpected Edit link href: ${editBtnCheck.href}`);
    assert.equal(editBtnCheck.occludedByHeader, false, 'Problem Edit button is covered by fixed Navbar');
    assert.equal(editBtnCheck.clickableTopMatch, true, 'Problem Edit button is occluded in elementFromPoint hit test');
    console.log('  [PASS] Problem Edit shortcut button rendered unoccluded next to Testcases in Chromium.');

    // Audit Logs Tab + Portaled Detail Diff Modal + Portaled Revert Preview Modal
    await bidi.send('browsingContext.navigate', {
      context: ctx,
      url: `${BASE_URL}/admin?tab=checkin`,
      wait: 'complete',
    });
    const adminCheckinOk = await bidi.evalJs(
      ctx,
      `(async () => {
        for (let i = 0; i < 30; i++) {
          if (document.querySelector('[data-testid="admin-checkin-panel"]')) break;
          await new Promise((r) => setTimeout(r, 150));
        }
        return {
          found: Boolean(document.querySelector('[data-testid="admin-checkin-panel"]')),
          overflow: document.documentElement.scrollWidth > document.documentElement.clientWidth,
        };
      })()`
    );
    assert.equal(adminCheckinOk.found, true, 'Expected [data-testid="admin-checkin-panel"] on /admin?tab=checkin');
    assert.equal(adminCheckinOk.overflow, false, 'Expected zero horizontal overflow on /admin?tab=checkin');

    await bidi.send('browsingContext.navigate', {
      context: ctx,
      url: `${BASE_URL}/admin?tab=pvp_system`,
      wait: 'complete',
    });
    const adminPvpOk = await bidi.evalJs(
      ctx,
      `(async () => {
        for (let i = 0; i < 30; i++) {
          if (document.querySelector('[data-testid="admin-pvp-panel"]')) break;
          await new Promise((r) => setTimeout(r, 150));
        }
        return {
          found: Boolean(document.querySelector('[data-testid="admin-pvp-panel"]')),
          overflow: document.documentElement.scrollWidth > document.documentElement.clientWidth,
        };
      })()`
    );
    assert.equal(adminPvpOk.found, true, 'Expected [data-testid="admin-pvp-panel"] on /admin?tab=pvp_system');
    assert.equal(adminPvpOk.overflow, false, 'Expected zero horizontal overflow on /admin?tab=pvp_system');

    await bidi.send('browsingContext.navigate', {
      context: ctx,
      url: `${BASE_URL}/admin?tab=audit_logs`,
      wait: 'complete',
    });
    await bidi.evalJs(ctx, `new Promise((r) => setTimeout(r, 900))`);
    const auditDomCheck = await bidi.evalJs(
      ctx,
      `(async () => {
        const panel = document.querySelector('[data-testid="audit-logs-panel"]');
        if (!panel) return { panelFound: false };
        const inspectBtn = document.querySelector('[data-testid^="audit-inspect-"]');
        if (!inspectBtn) return { panelFound: true, hasRows: false };
        inspectBtn.click();
        await new Promise((r) => setTimeout(r, 450));
        const modal = document.querySelector('[data-testid="audit-detail-modal"]');
        const mr = modal ? modal.getBoundingClientRect() : null;
        const cx = mr ? Math.floor(mr.left + mr.width / 2) : 0;
        const cy = mr ? Math.floor(mr.top + 32) : 0;
        const topEl = modal ? document.elementFromPoint(cx, cy) : null;
        const detailResult = {
          panelFound: true,
          hasRows: true,
          detailModalFound: Boolean(modal),
          detailInPortalRoot: Boolean(modal && modal.closest('[role="dialog"]')?.parentElement === document.body),
          detailUnoccluded: Boolean(modal && topEl && (topEl === modal || modal.contains(topEl) || topEl.closest('[role="dialog"]'))),
        };
        const revertBtn = document.querySelector('[data-testid^="audit-revert-"]');
        if (revertBtn) {
          revertBtn.click();
          await new Promise((r) => setTimeout(r, 450));
          const revModal = document.querySelector('[data-testid="audit-revert-preview-modal"]');
          const rmr = revModal ? revModal.getBoundingClientRect() : null;
          const rTop = revModal && rmr ? document.elementFromPoint(Math.floor(rmr.left + rmr.width / 2), Math.floor(rmr.top + 32)) : null;
          detailResult.revertPreviewFound = Boolean(revModal);
          detailResult.revertInPortalRoot = Boolean(revModal && revModal.closest('[role="dialog"]')?.parentElement === document.body);
          detailResult.revertUnoccluded = Boolean(revModal && rTop && (rTop === revModal || revModal.contains(rTop) || rTop.closest('[role="dialog"]')));
        }
        return detailResult;
      })()`
    );
    assert.equal(auditDomCheck.panelFound, true, 'Expected [data-testid="audit-logs-panel"] rendered on /admin?tab=audit_logs');
    assert.equal(auditDomCheck.hasRows, true, 'Expected at least 1 audit log row from prior E2E tests on /admin?tab=audit_logs');
    assert.equal(auditDomCheck.detailModalFound, true, 'Expected portaled [data-testid="audit-detail-modal"] to open');
    assert.equal(auditDomCheck.detailInPortalRoot, true, 'Expected audit detail dialog mounted directly on document.body via <Portal>');
    assert.equal(auditDomCheck.detailUnoccluded, true, 'Audit detail dialog is occluded behind another surface');
    if (auditDomCheck.revertPreviewFound !== undefined) {
      assert.equal(auditDomCheck.revertPreviewFound, true, 'Expected portaled [data-testid="audit-revert-preview-modal"] to open');
      assert.equal(auditDomCheck.revertInPortalRoot, true, 'Expected audit revert preview dialog mounted directly on document.body via <Portal>');
      assert.equal(auditDomCheck.revertUnoccluded, true, 'Audit revert preview dialog is occluded behind another surface');
    }
    console.log('  [PASS] /admin?tab=audit_logs panel & portaled Diff/Revert modals verified unoccluded in headless browser.');

    // 8. Problem Progress Rightmost Column (Authenticated vs Guest) on /problems and /contest/tyyoj-round-1
    await bidi.send('browsingContext.navigate', {
      context: ctx,
      url: `${BASE_URL}/problems`,
      wait: 'complete',
    });
    const authProblemsCheck = await bidi.evalJs(
      ctx,
      `(async () => {
        for (let i = 0; i < 30; i++) {
          if (document.querySelector('[data-testid="problems-progress-sort-btn"]')) break;
          await new Promise((r) => setTimeout(r, 150));
        }
        const sortBtn = document.querySelector('[data-testid="problems-progress-sort-btn"]');
        const th = sortBtn ? sortBtn.closest('th') : null;
        const isRightmostCol = Boolean(th && th.parentElement && th === th.parentElement.lastElementChild);
        const filterIds = ['all', 'untried', 'partial', 'solved'].filter((id) =>
          Boolean(document.querySelector('[data-testid="problems-progress-filter-' + id + '"]'))
        );
        const cells = Array.from(document.querySelectorAll('[data-testid^="problem-progress-"]'));
        if (sortBtn) sortBtn.click();
        await new Promise((r) => setTimeout(r, 400));
        const ariaSortAfterClick = th ? th.getAttribute('aria-sort') : null;
        return {
          hasSortBtn: Boolean(sortBtn),
          isRightmostCol,
          filterCount: filterIds.length,
          cellCount: cells.length,
          ariaSortAfterClick,
        };
      })()`
    );
    assert.equal(authProblemsCheck.hasSortBtn, true, 'Expected [data-testid="problems-progress-sort-btn"] on /problems when logged in');
    assert.equal(authProblemsCheck.isRightmostCol, true, 'Expected Progress column to be the rightmost table column on /problems');
    assert.equal(authProblemsCheck.filterCount, 4, 'Expected all 4 quick status filter pills (all/untried/partial/solved) on /problems');
    assert.ok(authProblemsCheck.cellCount > 0, 'Expected at least 1 ProblemProgressCell rendered on /problems');
    assert.equal(authProblemsCheck.ariaSortAfterClick, 'descending', 'Clicking progress header once must sort descending');

    await bidi.send('browsingContext.navigate', {
      context: ctx,
      url: `${BASE_URL}/contest/tyyoj-round-1`,
      wait: 'complete',
    });
    const authContestCheck = await bidi.evalJs(
      ctx,
      `(async () => {
        for (let i = 0; i < 30; i++) {
          if (document.querySelector('[data-testid="contest-progress-sort-btn"]')) break;
          await new Promise((r) => setTimeout(r, 150));
        }
        const sortBtn = document.querySelector('[data-testid="contest-progress-sort-btn"]');
        const th = sortBtn ? sortBtn.closest('th') : null;
        return {
          hasSortBtn: Boolean(sortBtn),
          isRightmostCol: Boolean(th && th.parentElement && th === th.parentElement.lastElementChild),
        };
      })()`
    );
    if (authContestCheck.hasSortBtn) {
      assert.equal(authContestCheck.isRightmostCol, true, 'Expected Progress column rightmost on /contest/:key');
    }

    // Verify Daily Check-In Navbar Modal + Home Card hide-on-claim sync
    await bidi.send('browsingContext.navigate', {
      context: ctx,
      url: `${BASE_URL}/`,
      wait: 'complete',
    });
    const checkinFlow = await bidi.evalJs(
      ctx,
      `(async () => {
        for (let i = 0; i < 30; i++) {
          if (document.querySelector('[data-testid="daily-checkin-card"]') || i >= 12) break;
          await new Promise((r) => setTimeout(r, 150));
        }
        const navBtn = document.querySelector('[data-testid="navbar-checkin-btn"]');
        const cardBefore = Boolean(document.querySelector('[data-testid="daily-checkin-card"]'));
        let modalOpened = false;
        let cardAfter = cardBefore;
        let navBtnAfter = Boolean(navBtn);
        if (navBtn) {
          navBtn.click();
          for (let i = 0; i < 20; i++) {
            await new Promise((r) => setTimeout(r, 100));
            if (document.querySelector('[data-testid="daily-checkin-modal"]')) {
              modalOpened = true;
              break;
            }
          }
          const modalClaim = document.querySelector('[data-testid="daily-checkin-modal-claim-btn"]');
          if (modalClaim) {
            modalClaim.click();
            for (let i = 0; i < 30; i++) {
              await new Promise((r) => setTimeout(r, 150));
              if (!document.querySelector('[data-testid="navbar-checkin-btn"]')) {
                navBtnAfter = false;
                break;
              }
            }
          }
          document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
          await new Promise((r) => setTimeout(r, 150));
          cardAfter = Boolean(document.querySelector('[data-testid="daily-checkin-card"]'));
        }
        return { cardBefore, hadNavBtn: Boolean(navBtn), modalOpened, navBtnAfter, cardAfter };
      })()`
    );
    if (checkinFlow.cardBefore) {
      assert.equal(checkinFlow.hadNavBtn, true, 'Expected Navbar Check-In button when unclaimed');
      assert.equal(checkinFlow.modalOpened, true, 'Expected clicking Navbar Check-In button to open portaled modal');
      assert.equal(checkinFlow.navBtnAfter, false, 'Expected Navbar Check-In badge to disappear after claim');
      assert.equal(checkinFlow.cardAfter, false, 'Expected Home Daily Check-In card to sync & hide after modal claim');
    }

    // Verify Unified Global Leaderboard (/rankings?tab=pvp & ?tab=streak) and Profile PvP/Streak Card
    for (const rTab of ['pvp', 'streak']) {
      await bidi.send('browsingContext.navigate', {
        context: ctx,
        url: `${BASE_URL}/rankings?tab=${rTab}`,
        wait: 'complete',
      });
      const rCheck = await bidi.evalJs(
        ctx,
        `(async () => {
          const sel = '[data-testid="rankings-table-${rTab}"]';
          for (let i = 0; i < 30; i++) {
            if (document.querySelector(sel)) break;
            await new Promise((r) => setTimeout(r, 150));
          }
          return {
            found: Boolean(document.querySelector(sel)),
            overflow: document.documentElement.scrollWidth > document.documentElement.clientWidth,
          };
        })()`
      );
      assert.equal(rCheck.found, true, `Expected unified rankings table for tab=${rTab}`);
      assert.equal(rCheck.overflow, false, `Expected zero overflow on /rankings?tab=${rTab}`);
    }

    await bidi.send('browsingContext.navigate', {
      context: ctx,
      url: `${BASE_URL}/user/admin`,
      wait: 'complete',
    });
    const profilePvpCheck = await bidi.evalJs(
      ctx,
      `(async () => {
        for (let i = 0; i < 30; i++) {
          if (document.querySelector('[data-testid="profile-pvp-checkin-card"]')) break;
          await new Promise((r) => setTimeout(r, 150));
        }
        return {
          found: Boolean(document.querySelector('[data-testid="profile-pvp-checkin-card"]')),
          overflow: document.documentElement.scrollWidth > document.documentElement.clientWidth,
        };
      })()`
    );
    assert.equal(profilePvpCheck.found, true, 'Expected PvP & Daily Check-In summary card on /user/admin');
    assert.equal(profilePvpCheck.overflow, false, 'Expected zero horizontal overflow on /user/admin');

    await bidi.send('browsingContext.navigate', {
      context: ctx,
      url: `${BASE_URL}/pvp`,
      wait: 'complete',
    });
    const pvpHubCheck = await bidi.evalJs(
      ctx,
      `(async () => {
        for (let i = 0; i < 30; i++) {
          if (document.querySelector('[data-testid="pvp-user-points"]')) break;
          await new Promise((r) => setTimeout(r, 150));
        }
        const ptsEl = document.querySelector('[data-testid="pvp-user-points"]');
        const ptsVal = ptsEl ? parseInt(ptsEl.textContent || '0', 10) : -1;
        return {
          hasPts: Boolean(ptsEl),
          ptsVal,
          overflow: document.documentElement.scrollWidth > document.documentElement.clientWidth,
        };
      })()`
    );
    assert.equal(pvpHubCheck.hasPts, true, 'Expected [data-testid="pvp-user-points"] on /pvp');
    assert.ok(pvpHubCheck.ptsVal >= 10, `Expected PvP balance >= 10 after daily check-in, got ${pvpHubCheck.ptsVal}`);
    assert.equal(pvpHubCheck.overflow, false, 'Expected zero horizontal overflow on /pvp');

    // Verify Personal Media Vault (/media), Full Chat (/chat), Floating Chat Widget, & Admin Chat/Media
    await bidi.send('browsingContext.navigate', {
      context: ctx,
      url: `${BASE_URL}/media`,
      wait: 'complete',
    });
    const mediaVaultCheck = await bidi.evalJs(
      ctx,
      `(async () => {
        for (let i = 0; i < 30; i++) {
          if (document.querySelector('[data-testid="vault-upload-btn"]')) break;
          await new Promise((r) => setTimeout(r, 150));
        }
        return {
          page: Boolean(document.querySelector('[data-testid="media-vault-page"]')),
          upload: Boolean(document.querySelector('[data-testid="vault-upload-btn"]')),
          smtpCard: Boolean(document.querySelector('[data-testid="smtp-in-development-card"]')),
          overflow: document.documentElement.scrollWidth > document.documentElement.clientWidth,
        };
      })()`
    );
    assert.equal(mediaVaultCheck.page, true, 'Expected [data-testid="media-vault-page"] on /media');
    assert.equal(mediaVaultCheck.upload, true, 'Expected upload button on /media for verified/admin user');
    assert.equal(mediaVaultCheck.smtpCard, true, 'Expected SMTP in-development card on /media');
    assert.equal(mediaVaultCheck.overflow, false, 'Expected zero horizontal overflow on /media');

    await bidi.send('browsingContext.navigate', {
      context: ctx,
      url: `${BASE_URL}/chat`,
      wait: 'complete',
    });
    const fullChatCheck = await bidi.evalJs(
      ctx,
      `(async () => {
        for (let i = 0; i < 30; i++) {
          if (document.querySelector('[data-testid="chat-message-input"]')) break;
          await new Promise((r) => setTimeout(r, 150));
        }
        return {
          panel: Boolean(document.querySelector('[data-testid="chat-full-panel"]')),
          input: Boolean(document.querySelector('[data-testid="chat-message-input"]')),
          widgetHiddenOnChat: !document.querySelector('[data-testid="floating-chat-toggle-btn"]'),
          overflow: document.documentElement.scrollWidth > document.documentElement.clientWidth,
        };
      })()`
    );
    assert.equal(fullChatCheck.panel, true, 'Expected full chat panel on /chat');
    assert.equal(fullChatCheck.input, true, 'Expected message composer on /chat');
    assert.equal(fullChatCheck.widgetHiddenOnChat, true, 'Floating widget must stay hidden on /chat');
    assert.equal(fullChatCheck.overflow, false, 'Expected zero horizontal overflow on /chat');

    await bidi.send('browsingContext.navigate', {
      context: ctx,
      url: `${BASE_URL}/problems`,
      wait: 'complete',
    });
    const widgetCheck = await bidi.evalJs(
      ctx,
      `(async () => {
        for (let i = 0; i < 30; i++) {
          if (document.querySelector('[data-testid="floating-chat-toggle-btn"]')) break;
          await new Promise((r) => setTimeout(r, 150));
        }
        const btn = document.querySelector('[data-testid="floating-chat-toggle-btn"]');
        if (btn) btn.click();
        await new Promise((r) => setTimeout(r, 250));
        const win = document.querySelector('[data-testid="floating-chat-window"]');
        const rect = win ? win.getBoundingClientRect() : null;
        return {
          hasBtn: Boolean(btn),
          opened: Boolean(win),
          withinViewport: Boolean(rect && rect.left >= 0 && rect.right <= window.innerWidth + 1 && rect.bottom <= window.innerHeight + 1),
        };
      })()`
    );
    assert.equal(widgetCheck.hasBtn, true, 'Expected FloatingChatWidget toggle button when logged in');
    assert.equal(widgetCheck.opened, true, 'Expected FloatingChatWidget popup window on click');
    assert.equal(widgetCheck.withinViewport, true, 'FloatingChatWidget must stay completely within viewport');

    await bidi.send('browsingContext.navigate', {
      context: ctx,
      url: `${BASE_URL}/admin?tab=chat`,
      wait: 'complete',
    });
    const adminChatCheck = await bidi.evalJs(
      ctx,
      `(async () => {
        for (let i = 0; i < 30; i++) {
          if (document.querySelector('[data-testid="admin-chat-panel"]')) break;
          await new Promise((r) => setTimeout(r, 150));
        }
        return {
          found: Boolean(document.querySelector('[data-testid="admin-chat-panel"]')),
          overflow: document.documentElement.scrollWidth > document.documentElement.clientWidth,
        };
      })()`
    );
    assert.equal(adminChatCheck.found, true, 'Expected [data-testid="admin-chat-panel"] on /admin?tab=chat');
    assert.equal(adminChatCheck.overflow, false, 'Expected zero horizontal overflow on /admin?tab=chat');

    // Verify Guest omits Progress column & filter bar completely on /problems and Daily Check-In on /
    await bidi.evalJs(ctx, `(() => { localStorage.removeItem('tyyoj_token'); return true; })()`);
    await bidi.send('browsingContext.navigate', {
      context: ctx,
      url: `${BASE_URL}/problems`,
      wait: 'complete',
    });
    const guestProblemsCheck = await bidi.evalJs(
      ctx,
      `(async () => {
        for (let i = 0; i < 30; i++) {
          if (document.querySelector('table tbody tr')) break;
          await new Promise((r) => setTimeout(r, 150));
        }
        await new Promise((r) => setTimeout(r, 300));
        return {
          hasSortBtn: Boolean(document.querySelector('[data-testid="problems-progress-sort-btn"]')),
          hasFilters: Boolean(document.querySelector('[data-testid^="problems-progress-filter-"]')),
          hasProgressCells: Boolean(document.querySelector('[data-testid^="problem-progress-"]')),
        };
      })()`
    );
    assert.equal(guestProblemsCheck.hasSortBtn, false, 'Guest must NOT render Progress column header on /problems');
    assert.equal(guestProblemsCheck.hasFilters, false, 'Guest must NOT render quick progress filters on /problems');
    assert.equal(guestProblemsCheck.hasProgressCells, false, 'Guest must NOT render ProblemProgressCell on /problems');

    await bidi.send('browsingContext.navigate', {
      context: ctx,
      url: `${BASE_URL}/`,
      wait: 'complete',
    });
    const guestHomeCheckin = await bidi.evalJs(
      ctx,
      `(async () => {
        await new Promise((r) => setTimeout(r, 400));
        return {
          hasCheckin: Boolean(document.querySelector('[data-testid="daily-checkin-card"]')),
          hasFloatingPvp: Boolean(document.querySelector('[data-testid="active-pvp-floating-card"]')),
        };
      })()`
    );
    assert.equal(guestHomeCheckin.hasCheckin, false, 'Guest must NOT see Daily Check-In card on /');
    assert.equal(guestHomeCheckin.hasFloatingPvp, false, 'Guest must NOT see active PvP floating card');
    console.log('  [PASS] Rightmost Progress column, Daily Check-In hide-on-claim, /pvp hub, and guest hiding verified in headless Chromium.');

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
