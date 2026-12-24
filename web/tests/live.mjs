// Regression tests for the production entry. Network and all commands are intercepted.
import { chromium } from 'playwright-core'
import assert from 'node:assert/strict'
import { readFileSync, existsSync } from 'node:fs'
const html = readFileSync(new URL('../dist/live/index.html', import.meta.url), 'utf8').replace(
  "connect-src 'none'",
  "connect-src 'self'",
)
const demo = readFileSync(new URL('../dist/index.html', import.meta.url), 'utf8')
assert.ok(
  !demo.includes('X-Sentinel') && !demo.includes('/api/session') && demo.includes("connect-src 'none'"),
)
assert.ok(
  html.includes('/api/session') &&
    !html.includes('YD-650') &&
    !html.includes('重置演示数据') &&
    !html.includes('模拟回读'),
)
const exe = [
  'C:/Program Files/Google/Chrome/Application/chrome.exe',
  'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',
].find(existsSync)
const browser = await chromium.launch({
  executablePath: exe,
  headless: true,
  args: ['--disable-background-networking', '--no-first-run'],
})
const origin = 'http://127.0.0.1:50124',
  ticket = 'x'.repeat(43),
  key = 'b'.repeat(43)
const row = {
  id: 'a1',
  hasScreenshot: true,
  name: '报表导出_测试一',
  robot: 'bot-01',
  state: '异常',
  currentState: '异常',
  mark: '待处理',
  attention: true,
  live: true,
  hasIssue: true,
  revision: 'a',
  summary: '定位导出按钮超时，未找到元素',
  ai: '检查加载顺序',
  time: Date.now() - 70000,
  failureTime: Date.now() - 5000,
  duration: 65,
}
const data = [
  row,
  {
    ...row,
    id: 'a2',
    hasIssue: false,
    name: '已完成的导出',
    state: '完成',
    currentState: '完成',
    summary: '',
    failureTime: 0,
  },
]
const state = {
  next: '2026-12-22 09:00',
  last: new Date().toISOString(),
  landing: '运行看板',
  job: '',
  serial: 0,
  paused: false,
  roster: true,
  frequency: 10,
  configured: true,
  problem: '',
  message: '',
  events: [],
  seconds: 133,
  memory: 27,
  cpu: 0.2,
}
let scheduleRows = []
const events = [],
  problems = []
try {
  const page = await browser.newPage({
    offline: true,
    locale: 'zh-CN',
    timezoneId: 'Asia/Shanghai',
    viewport: { width: 1154, height: 724 },
  })
  page.setDefaultTimeout(4000)
  page.on('pageerror', (e) => problems.push(e.message))
  await page.route('**/*', async (route) => {
    const req = route.request(),
      url = new URL(req.url())
    if (url.origin !== origin) {
      problems.push('external request')
      return route.abort()
    }
    if (req.method() === 'GET' && url.pathname === '/')
      return route.fulfill({ body: html, contentType: 'text/html; charset=utf-8' })
    const endpoint = url.pathname.split('/').at(-1),
      body = req.postDataJSON()
    if (req.method() !== 'POST' || req.headers()['x-sentinel'] !== (endpoint === 'session' ? ticket : key))
      problems.push('bad handshake')
    events.push({ endpoint, body })
    const send = (json) => route.fulfill({ json })
    switch (endpoint) {
      case 'session':
        return send({ key })
      case 'status':
        return send(state)
      case 'overview':
        return send({ rows: data, retries: [], pending: 1 })
      case 'pause':
        state.paused = body.paused
        return send(state)
      case 'mark':
        if (body.revision !== row.revision) problems.push('stale revision')
        row.revision += '1'
        row.mark = body.mark
        return send(row)
      case 'screenshot':
        return send({
          image: 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/pZkAAAAASUVORK5CYII=',
        })
      case 'records':
        return send({
          rows: body.q === 'abc' ? [] : body.view === 'runs' ? data : [row],
          total: body.q === 'abc' ? 0 : body.view === 'runs' ? 2 : 1,
          robots: ['bot-01'],
        })
      case 'plans':
        return send({
          rows: [
            {
              name: '本地草稿',
              field: '执行上限',
              enabled: true,
              samples: 8,
              formula: 18,
              ai: null,
              current: 16,
              note: '等待分析',
            },
          ],
        })
      case 'desktop':
        return send({ opened: true })
      case 'schedules':
        return send({ items: scheduleRows })
      case 'schedule':
        return send({ state: 'waiting', message: '已添加' })
      case 'scan':
        state.serial++
        state.message = '巡检完成'
        return send({ started: true })
      default:
        problems.push(endpoint)
        return route.abort()
    }
  })
  const loc = (s) => page.locator(s),
    nav = async (n) => {
      const link = loc('nav [aria-label="' + n + '"]')
      if (!(await link.isVisible())) await page.getByTitle('展开或收起导航').click()
      await link.click()
      if (page.viewportSize().width < 550) await link.waitFor({ state: 'hidden' })
    },
    btn = (n) => page.getByRole('button', { name: n, exact: true }),
    shot = async (name) => {
      if (process.env.CAPTURE) await page.screenshot({ path: 'dist/live-' + name + '.png' })
    }
  await page.goto(origin)
  await loc('.live-boot').waitFor()
  assert.equal(events.length, 0)
  await page.goto(origin + '/?start#sentinel=' + ticket)
  await loc('.metric').first().waitFor()
  assert.equal(new URL(page.url()).hash, '')
  assert.equal(await loc('.metric b').first().innerText(), '2')
  assert.equal(events[0].endpoint, 'session')
  assert.ok(!(await page.evaluate(() => JSON.stringify([sessionStorage, localStorage]).includes('报表导出'))))
  await btn('暂停巡检').click()
  await btn('继续巡检').click()
  await btn('暂停巡检').waitFor()
  await btn('立即巡检').click()
  await page.waitForTimeout(350)
  assert.equal(events.filter((x) => x.endpoint === 'scan').length, 1)
  await nav('异常管理')
  const record = loc('[data-execution=a1]')
  await record.waitFor()
  await shot('errors')
  // Visibility alone does not prove that a native modal receives pointer input.
  const viewer = loc('dialog[open]:has(> section > .live-zoom)')
  const detailDialog = loc('dialog[open]:has(> section > .live-detail)')
  const assertFront = async () => {
    await viewer.locator('img').waitFor()
    assert.equal(await loc('dialog[open]').count(), 2)
    assert.ok(await viewer.evaluate((el) => el.contains(document.activeElement)))
    assert.ok(
      await viewer.evaluate((el) => el.contains(document.elementFromPoint(innerWidth / 2, innerHeight / 2))),
      'The enlarged screenshot must be above execution details',
    )
  }
  const direct = record.getByTitle('查看异常截图')
  for (const [width, height] of [[1908, 918], [1475, 724], [1154, 724], [390, 724]]) {
    await page.setViewportSize({ width, height })
    const from = events.length
    await direct.click()
    await assertFront()
    if (width === 1908 || width === 1154) await viewer.getByTitle('关闭').click()
    else await page.keyboard.press('Escape')
    await viewer.waitFor({ state: 'detached' })
    await detailDialog.locator('img').first().waitFor()
    assert.ok(await detailDialog.evaluate((el) => el.contains(document.activeElement)))
    assert.equal(events.slice(from).filter((e) => e.endpoint === 'screenshot').length, 1)
    await page.keyboard.press('Escape')
    await detailDialog.waitFor({ state: 'detached' })
    assert.ok(await direct.evaluate((el) => el === document.activeElement))
  }
  await page.setViewportSize({ width: 1154, height: 724 })
  const retryOrder = ['立即重试', '空闲后重试', '定时重试']
  const options = loc('dialog[open] .schedule-kinds button')
  await record.getByText('重试', { exact: true }).click()
  assert.deepEqual(await options.allTextContents(), retryOrder)
  assert.equal(await options.first().getAttribute('aria-pressed'), 'true')
  await btn('取消').click()
  await record.getByRole('button', { name: '定时重试', exact: true }).click()
  assert.deepEqual(await options.allTextContents(), retryOrder)
  assert.equal(await options.nth(1).getAttribute('aria-pressed'), 'true')
  assert.equal(await loc('.schedule-submit').innerText(), '添加空闲后重试')
  assert.equal(await page.getByLabel('延迟分钟', { exact: true }).count(), 0)
  await options.last().click()
  await page.getByLabel('延迟分钟', { exact: true }).fill('22')
  await btn('取消').click()
  assert.ok(!events.some((x) => x.endpoint === 'schedule'))
  await record.getByRole('button', { name: '定时重试', exact: true }).click()
  await btn('添加空闲后重试').click()
  await loc('dialog[open]').waitFor({ state: 'hidden' })
  const idle = events.find((x) => x.endpoint === 'schedule').body
  assert.ok(idle.id === row.id && idle.confirmed && idle.kind === 'idle' && !idle.time)
  await record.getByText('已解决', { exact: true }).click()
  await loc('.live-muted .badge').waitFor()
  await page.keyboard.press('Control+z')
  await record.locator('.badge').getByText('待处理', { exact: true }).waitFor()
  await record.getByText('详情', { exact: true }).click()
  await loc('.live-detail img').waitFor()
  assert.deepEqual(events.findLast((e) => e.endpoint === 'screenshot').body, { id: 'a1' })
  await loc('.live-detail img').click()
  await assertFront()
  await page.keyboard.press('Escape')
  await loc('.live-zoom').waitFor({ state: 'hidden' })
  assert.ok((await loc('dialog[open]').innerText()).includes('定位导出'))
  await page.keyboard.press('Escape')
  await btn('显示列').click()
  assert.equal(await loc('.column-option').count(), 4)
  await btn('完成').click()
  await nav('执行记录')
  await record.waitFor()
  await shot('runs')
  await record.getByText('异常重试').click()
  await btn('取消').click()
  assert.ok(!events.some((x) => x.endpoint === 'action'))
  const scheduleCount = events.filter((e) => ['action', 'schedule'].includes(e.endpoint)).length
  const created = Date.now() - 120000
  const executionItem = (ticket, status, active = false) => ({
    ticket,
    uid: row.id,
    kind: 'idle',
    name: row.name,
    machine: row.robot,
    state: 'accepted',
    created,
    due: created,
    note: '请同步核对结果',
    execution: { status, active, sent: created, start: created + 1000, end: active ? 0 : created + 62000 },
  })
  scheduleRows = [executionItem('newer', '运行中', true), executionItem('older', '运行失败')]
  await btn('定时管理').click()
  const cards = loc('dialog[open] .schedule-item')
  await cards.first().getByText('运行中', { exact: true }).waitFor()
  assert.equal(await cards.getByText('已受理', { exact: true }).count(), 2)
  assert.ok((await cards.last().innerText()).includes('运行失败'))
  assert.ok(!(await cards.last().innerText()).includes('请同步核对结果'))
  for (const width of [1475, 1154, 960, 390]) {
    await page.setViewportSize({ width, height: 724 })
    assert.ok(await cards.first().evaluate((el) => el.scrollWidth <= el.clientWidth + 1))
  }
  await page.setViewportSize({ width: 1154, height: 724 })
  scheduleRows[0] = executionItem('newer', '运行成功')
  await btn('刷新运行状态').click()
  await cards.first().getByText('运行成功', { exact: true }).waitFor()
  assert.ok((await cards.first().innerText()).includes('耗时 1 分 1 秒'))
  assert.ok((await cards.last().innerText()).includes('运行失败'))
  assert.ok(events.some((e) => e.endpoint === 'schedules' && e.body.refresh))
  assert.equal(events.filter((e) => ['action', 'schedule'].includes(e.endpoint)).length, scheduleCount)
  await page.keyboard.press('Escape')
  scheduleRows = []
  await record.getByText('定时', { exact: true }).click()
  assert.deepEqual(await options.allTextContents(), ['定时重试', '空闲后重试', '定时再次执行'])
  assert.equal(await options.nth(1).getAttribute('aria-pressed'), 'true')
  await btn('定时重试').click()
  await page.getByLabel('延迟分钟', { exact: true }).fill('20')
  await loc('.schedule-submit').click()
  await loc('dialog[open]').waitFor({ state: 'hidden' })
  assert.ok(
    events.some(
      (x) =>
        x.endpoint === 'schedule' &&
        x.body.id === 'a1' &&
        x.body.time?.delay === '20' &&
        x.body.kind === 'retry' &&
        x.body.confirmed,
    ),
  )
  await page.getByLabel('记录搜索').fill('abc')
  await loc('.live-empty').waitFor()
  await nav('计划超时建议')
  await page.getByText('本地草稿', { exact: true }).waitFor()
  await btn('打开计划工具').click()
  await nav('系统监控')
  assert.ok((await loc('main').innerText()).includes('27 MB'))
  await shot('health')
  for (const width of [1475, 1154, 960, 390]) {
    await page.setViewportSize({ width, height: 724 })
    for (const n of ['运行看板', '执行记录', '异常管理', '计划超时建议', '系统监控']) {
      await nav(n)
      await page.waitForTimeout(220)
      assert.ok(await loc('main').evaluate((e) => e.scrollWidth <= e.clientWidth + 1), n + ' at ' + width)
      if (width >= 1154 && (n === '执行记录' || n === '异常管理')) {
        assert.ok(
          await loc('.live-scroll').evaluate((e) => e.scrollWidth <= e.clientWidth + 1),
          n + ' overflow ' + width,
        )
        assert.ok(
          await loc('.live-ops')
            .first()
            .evaluate((e) => e.scrollWidth <= e.clientWidth + 1),
          n + ' actions ' + width,
        )
      }
    }
  }
  assert.deepEqual(problems, [])
  assert.equal(events.filter((x) => x.endpoint === 'session').length, 1)
  console.log(
    'PASS 本机正式构建、演示隔离、握手、启动、暂停、巡检、处置与撤销、定时重试、计划草稿、资源面板、4 档布局。全部为拦截测试。',
  )
} finally {
  await browser.close()
}
