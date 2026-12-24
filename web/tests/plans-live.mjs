// Real component, in-memory API and disposable browser. No service or business traffic.
import { build } from 'esbuild'
import { chromium } from 'playwright-core'
import assert from 'node:assert/strict'
import { existsSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
const entry = `
import {createRoot} from 'react-dom/client'
import {LivePlans} from './src/LivePlans'
import './src/style.css'
const root=createRoot(document.getElementById('root'))
root.render(<LivePlans notify={s=>window.notice=s}/>)
`
const bundle = await build({
  stdin: { contents: entry, loader: 'tsx', resolveDir: fileURLToPath(new URL('../', import.meta.url)) },
  bundle: true,
  write: false,
  outdir: 'out',
  jsx: 'automatic',
  define: { 'process.env.NODE_ENV': '"production"' },
})
const executablePath = [
  'C:/Program Files/Google/Chrome/Application/chrome.exe',
  'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',
].find(existsSync)
assert.ok(executablePath, '需要本机 Chrome 或 Edge')
const browser = await chromium.launch({
  headless: true,
  executablePath,
  args: ['--disable-background-networking', '--no-first-run'],
})
try {
  const context = await browser.newContext({
    offline: true,
    serviceWorkers: 'block',
    locale: 'zh-CN',
    timezoneId: 'Asia/Shanghai',
  })
  const page = await context.newPage()
  page.setDefaultTimeout(5000)
  const issues = [],
    calls = []
  page.on('pageerror', (e) => issues.push(e.message))
  const plan = '每日_测试_第一个计划'
  const fields = ['最大等待', '最大执行 · 应用甲'].map((name, id) => ({
    id,
    name,
    valid: true,
    checked: true,
    minutes: 12,
    current: '12 分钟',
    draft: '20',
    source: '公式',
    formula: 20,
    ai: 25,
    category: 1,
    wait: id === 0,
    changed: true,
    count: 24,
    days: 30,
    reason: '测试依据',
    note: '公式就绪',
  }))
  const state = {
    groups: [
      { id: 'a', name: plan, enabled: true, fields },
      { id: 'b', name: '停用乙', enabled: false, fields: fields.map((f) => ({ ...f, checked: false })) },
    ],
    advanced: [{ id: 'c', name: '高级丙' }],
    status: {
      connection: '测试授权',
      plan: '2 个计划',
      history: '已核对',
      formula: '已完成',
      ai: '复核完成',
    },
    version: '1',
    idle: true,
    valid: true,
    writable: true,
    connected: true,
    canCalculate: true,
    salvage: true,
  }
  const change = { plan, field: '最大执行', wait: false, before: '12 分钟', after: '25 分钟', source: 'AI' }
  await page.route('**/*', (r) => {
    const url = new URL(r.request().url())
    assert.equal(url.hostname, '127.0.0.1')
    if (url.pathname === '/')
      return r.fulfill({ body: '<meta charset="utf-8"><div id="root"></div>', contentType: 'text/html' })
    const req = r.request().postDataJSON()
    const send = (json) => r.fulfill({ json })
    if (url.pathname === '/api/session') return send({ key: 'y'.repeat(43) })
    if (url.pathname === '/api/plans') return send(state)
    calls.push(req)
    if (req.action === 'salvage')
      return send({
        summary: '历史测试',
        rows: [
          {
            plan,
            field: '等待',
            count: 7,
            days: 30,
            wait: true,
            formula: 25,
            matched: true,
            ai: null,
            reason: '待人工复核',
          },
          {
            plan: '其他计划',
            field: '执行',
            count: 2,
            days: 90,
            wait: false,
            formula: null,
            matched: false,
            ai: null,
            reason: '',
          },
        ],
      })
    if (req.action === 'advanced') return send({ advanced: state.advanced })
    if (req.action === 'samples') return send({ text: '偏长记录 · 25 分钟' })
    if (req.action === 'ledger')
      return send({ batches: [{ id: 'test', at: '2026-11-28T09:00:00', undo: '' }] })
    if (req.action === 'batch') return send({ changes: [change], text: '已确认' })
    if (req.action === 'preview' || req.action === 'undo')
      state.preview = {
        token: req.action === 'undo' ? 'undo-preview' : 'test-preview',
        omitted: 1,
        skipped: [],
        undo: req.action === 'undo' ? 'test' : '',
        changes: [change],
      }
    if (req.action === 'dismiss' || req.action === 'confirm') state.preview = null
    if (req.action === 'check') fields[req.fields[0][1]].checked = req.checked
    if (req.action === 'adopt')
      for (const f of fields)
        if (f.checked) {
          f.adopted = true
          f.draft = '25'
        }
    return send(state)
  })
  await page.goto('http://127.0.0.1:53177/#sentinel=' + 'x'.repeat(43))
  await page.addStyleTag({ content: bundle.outputFiles.find((f) => f.path.endsWith('css')).text })
  await page.addScriptTag({ content: bundle.outputFiles.find((f) => f.path.endsWith('js')).text })
  const btn = (name) => page.getByRole('button', { name, exact: true })
  const box = page.locator('.pl-list input[type=checkbox]').first()
  await box.waitFor()
  for (const width of [1475, 1154, 390]) {
    await page.setViewportSize({ width, height: 724 })
    await btn('一键采纳').waitFor()
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false)
    assert.deepEqual(
      await page
        .locator('.live-pl button:visible')
        .evaluateAll((els) => els.filter((b) => !b.title).map((b) => b.textContent)),
      [],
    )
  }
  await page.setViewportSize({ width: 1154, height: 724 })
  await btn('查看恢复记录').click()
  await page.locator('.lp-history-list').waitFor()
  assert.equal(await page.locator('.lp-history-list article').count(), 2)
  await page.getByLabel('恢复结果').selectOption('review')
  assert.equal(await page.locator('.lp-history-list article').count(), 1)
  await page.getByLabel('搜索历史计划或应用').fill('其他')
  await page.getByText('没有匹配的恢复记录').waitFor()
  await page.getByLabel('恢复结果').selectOption('short')
  await page.getByText('样本不足 5 条').waitFor()
  await page.getByTitle('关闭窗口').click()
  assert.equal(calls.at(-1).action, 'salvage')
  await box.click()
  await page.locator('.pl-list input[type=checkbox]:not(:checked)').first().waitFor()
  await btn('一键采纳').click()
  await btn('撤销采纳').waitFor()
  assert.equal(await box.isChecked(), false)
  assert.equal(fields[0].draft, '20')
  await page.locator('.pl-tools select').first().selectOption('1')
  await btn('预览写入 (1)').click()
  await btn('确认写入').waitFor()
  assert.equal(calls.at(-1).kind, 1)
  assert.equal(
    calls.some((c) => c.action === 'confirm'),
    false,
  )
  await btn('确认写入').click()
  await page.locator('dialog').waitFor({ state: 'hidden' })
  assert.equal(calls.at(-1).token, 'test-preview')
  await btn('编辑').click()
  assert.equal(await btn('无（不限制等待）').count(), 0)
  await btn('取消').click()
  await page.locator('.pl-tools select').first().selectOption('2')
  await btn('编辑').click()
  await btn('无（不限制等待）').click()
  await btn('保存草稿').click()
  await page.locator('dialog').waitFor({ state: 'hidden' })
  assert.equal(calls.at(-1).text, '无')
  assert.equal(calls.at(-1).version, '1')
  state.pairing = true
  await btn('编辑').click()
  await btn('取消').click()
  await box.click()
  await btn('编辑').click()
  state.version = '2'
  await page.getByText('计划或草稿已更新，请取消并重新选择字段。').waitFor()
  assert.ok(await btn('保存草稿').isDisabled())
  await btn('取消').click()
  state.pairing = false
  await btn('写入批次').click()
  await page.locator('.lp-batch').click()
  await btn('仅执行').click()
  await btn('核对并预览 (1)').click()
  await btn('确认撤回').waitFor()
  assert.deepEqual(calls.at(-1).indices, [0])
  await btn('取消').click()
  await page.locator('.pl-tabs button').last().click()
  await page.getByText('高级丙').waitFor()
  assert.equal(await page.locator('.pl-list input').count(), 0)
  assert.equal(await btn('一键采纳').count(), 0)
  assert.deepEqual(issues, [])
  console.log('Web 计划复核通过，含响应式布局、提示、勾选、手填、预览、确认、撤回及只读分区。')
} finally {
  await browser.close()
}
