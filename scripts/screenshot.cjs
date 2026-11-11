// Screenshot key pages for visual verification.
const { chromium } = require('playwright');

(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  const base = 'http://127.0.0.1:8000';
  const shots = [
    ['/', 'dash'],
    ['/projects', 'projects'],
  ];
  for (const [path, name] of shots) {
    await page.goto(base + path, { waitUntil: 'networkidle', timeout: 30000 });
    await page.waitForTimeout(1200);
    await page.screenshot({ path: `/tmp/render_${name}.png` });
    console.log('shot', name);
  }
  // workspace of the completed LLM task (SSE keeps connections open, so avoid networkidle)
  const tasks = await (await fetch(base + '/api/tasks')).json();
  const done = tasks.find(t => t.task_status === 'completed');
  if (done) {
    await page.goto(base + `/workspace?task=${done.id}`, { waitUntil: 'domcontentloaded', timeout: 30000 });
    await page.waitForSelector('.tabs button', { timeout: 20000 });
    await page.waitForTimeout(2000);
    await page.screenshot({ path: '/tmp/render_ws_overview.png' });
    await page.click('.tabs button:has-text("Agent Trace")');
    await page.waitForTimeout(1000);
    await page.screenshot({ path: '/tmp/render_ws_trace.png' });
    await page.click('.tabs button:has-text("图表")');
    await page.waitForTimeout(2000);
    await page.screenshot({ path: '/tmp/render_ws_plots.png' });
    await page.click('.tabs button:has-text("证据中心")');
    await page.waitForTimeout(1000);
    await page.screenshot({ path: '/tmp/render_ws_evidence.png' });
    await page.click('.tabs button:has-text("报告")');
    await page.waitForTimeout(1200);
    await page.screenshot({ path: '/tmp/render_ws_report.png' });
    console.log('shot workspace tabs');
  }
  await browser.close();
})();
