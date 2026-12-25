// Regression tests for the production entry. Network and all commands are intercepted.
import { chromium } from 'playwright-core'
import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'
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
  failureCount: 3,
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
    failureCount: 0,
  },
]
const state = {
  connection: 'fallback',
  lastSource: 'fallback',
  lastSourceAt: Date.now() - 60000,
  activeSource: '',
  plugin: {
    state: 'online',
    version: '1.6.3',
    patrol: false,
    checkedAt: new Date().toISOString(),
  },
  next: '2026-12-22 09:00',
  last: new Date().toISOString(),
  landing: '运行看板',
  job: '',
  serial: 0,
  scanSerial: 0,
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
let traceMode = 'ok'
let failImage = false
let batchRows = null
const replies = []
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
      return route.fulfill({
        body: html,
        contentType: 'text/html; charset=utf-8',
      })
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
      case 'plugin-version':
        return send({
          version: state.plugin.version,
          patrol: state.plugin.patrol,
        })
      case 'overview':
        return send({
          rows: data,
          retries: [{ ...row, retrying: true, retryState: '运行中' }],
          pending: 0,
        })
      case 'pause':
        state.paused = body.paused
        return send(state)
      case 'mark':
        if (batchRows) {
          assert.equal(body.id, 'a4')
          assert.equal(body.revision, batchRows[2].revision + 'x')
          return send({
            id: body.id,
            revision: body.revision + '1',
            mark: body.mark,
          })
        }
        if (body.revision !== row.revision) problems.push('stale revision')
        row.revision += '1'
        row.mark = body.mark
        return send(row)
      case 'batch-mark':
        return send({
          items: body.items.map((item) => ({
            ...item,
            revision: item.revision + 'x',
            mark: body.mark,
          })),
        })
      case 'action': {
        const state = replies.shift()
        assert.ok(state)
        if (state === 'slow') await new Promise((resolve) => setTimeout(resolve, 800))
        return send({
          state: state === 'slow' ? 'accepted' : state,
          message: '模拟回执',
        })
      }
      case 'timeline':
        if (traceMode === 'error') return route.fulfill({ status: 400, json: { error: '模拟不可读' } })
        if (traceMode === 'empty') return send({ events: [] })
        if (row.failureCount === 1)
          return send({ events: [{ id: row.id, time: row.time, summary: row.summary, picture: 'original' }] })
        return send({
          events: [
            {
              id: 'a1',
              time: row.time,
              timeKind: 'end',
              robot: 'bot-01',
              summary: '定位导出按钮超时，未找到元素',
              picture: 'original',
            },
            {
              id: 'a1',
              time: row.time + 20000,
              timeKind: 'end',
              robot: 'bot-01',
              summary: '点击导出后等待下载超时',
              otherSummaries: ['稍后返回的详细说明'.repeat(30)],
            },
            {
              id: 'a3',
              time: row.time + 40000,
              timeKind: 'end',
              robot: 'bot-02',
              summary: '导出的文件未生成，未能完成本轮数据校验',
              picture: 'c'.repeat(24),
            },
          ],
          recovery: row.mark === '已解决' ? { time: row.time + 60000, id: 'a3' } : null,
        })
      case 'screenshot':
        if (failImage) {
          failImage = false
          return route.fulfill({ status: 400, json: { error: '模拟图片读取失败' } })
        }
        if (body.id === 'a3' || row.failureCount === 1)
          return send({
            image:
              'data:image/svg+xml,%3Csvg xmlns=%22http://www.w3.org/2000/svg%22 width=%22900%22 height=%22500%22/%3E',
          })
        return send({
          image:
            'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/pZkAAAAASUVORK5CYII=',
        })
      case 'records':
        if (batchRows) {
          const rows = body.q === 'abc' ? [] : batchRows
          return send({
            rows: rows.slice(body.offset, body.offset + body.limit),
            total: rows.length,
            robots: ['bot-01'],
          })
        }
        return send({
          rows: body.q === 'abc' ? [] : body.view === 'runs' ? data : [row],
          total: body.q === 'abc' ? 0 : body.view === 'runs' ? 2 : 1,
          robots: ['bot-01'],
        })
      case 'ui-pref':
        assert.ok(body.name && 'value' in body)
        return send({ saved: true })
      case 'plans':
        return send({
          version: 'one',
          advanced: [],
          idle: true,
          valid: true,
          connected: false,
          writable: false,
          status: {
            connection: '未连接',
            plan: '读取计划',
            history: '核对历史',
            formula: '计算公式',
            ai: 'AI 分析',
          },
          groups: [
            {
              id: 'stored',
              name: '本地草稿',
              enabled: true,
              fields: [
                {
                  id: 0,
                  name: '执行上限',
                  wait: false,
                  valid: true,
                  count: 8,
                  days: 30,
                  formula: 18,
                  ai: null,
                  minutes: 16,
                  current: '16 分钟',
                  note: '等待分析',
                  source: '公式',
                  draft: '18',
                  checked: true,
                  category: 1,
                },
              ],
            },
          ],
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
      case 'resource-history': {
        const hours = body.hours
        const end = Math.floor(Date.now() / 1000)
        const start = end - 3600 * hours
        const step = { 1: 30, 6: 150, 24: 600, 168: 3600 }[hours]
        assert.ok(step)
        const series = (scale) => {
          const points = Array.from({ length: (end - start) / step }, (_, bucket) => {
            const first = start + bucket * step + 1
            const last = first + step - 30
            const average =
              scale *
              (0.43 +
                Math.pow(Math.sin(bucket / 9), 6) * 0.22 +
                Math.pow(Math.cos(bucket / 4), 4) * 0.11 +
                (bucket % 7) * 0.021)
            return {
              bucket,
              first,
              last,
              count: step / 30,
              average,
              peak: average + (step > 30 ? scale * 0.11 : 0),
            }
          }).filter((p) => p.bucket < 32 || p.bucket > 37)
          const peak = points[Math.floor(points.length * 0.65)]
          peak.peak = scale
          if (step === 30) peak.average = scale
          return {
            count: (points.length * step) / 30,
            peak: scale,
            peakAt: peak.first,
            average: scale * 0.6,
            points,
          }
        }
        const empty = { count: 0, points: [] }
        return send({
          start,
          end,
          step,
          memory: hours === 6 ? empty : series(hours === 1 ? 40 : 60),
          cpu: hours === 6 ? empty : series(0.75),
        })
      }
      case 'schedule':
        return send({ state: 'waiting', message: '已添加' })
      case 'scan':
        state.serial++
        state.scanSerial++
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
  const indicator = loc('.yd-status')
  assert.ok(events.find((e) => e.endpoint === 'status').body.checkPlugin)
  assert.match(await indicator.innerText(), /插件已连 · 未授权/)
  assert.match(await indicator.innerText(), /上次 备用 API/)
  await indicator.click()
  await loc('.yd-detail').waitFor()
  assert.ok((await loc('.yd-detail').innerText()).includes('v1.6.3'))
  await shot('link')
  state.plugin.patrol = true
  state.activeSource = 'plugin'
  await btn('重新检测').click()
  await indicator.getByText('本轮 插件').waitFor()
  assert.match(await indicator.innerText(), /插件已连接/)
  await page.keyboard.press('Escape')
  state.plugin = { state: 'offline' }
  state.activeSource = 'fallback'
  await btn('暂停巡检').click()
  await indicator.getByText('插件未连接').waitFor()
  await indicator.getByText('本轮 备用 API').waitFor()
  state.activeSource = ''
  state.connection = 'key'
  state.lastSource = 'key'
  await btn('继续巡检').click()
  await btn('暂停巡检').waitFor()
  await indicator.getByText('上次 API').waitFor()
  state.lastSource = ''
  state.connection = 'fallback'
  await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')))
  await indicator.getByText('预计备用 API').waitFor()
  state.plugin = {
    state: 'online',
    version: '1.6.3',
    patrol: false,
    checkedAt: new Date().toISOString(),
  }
  state.connection = 'fallback'
  state.lastSource = 'fallback'
  await btn('立即巡检').click()
  await page.waitForTimeout(350)
  assert.equal(events.filter((x) => x.endpoint === 'scan').length, 1)
  await loc('.live-entry .trace-link').click()
  await loc('.live-trace').waitFor()
  await loc('.trace-latest').waitFor()
  await page.keyboard.press('Escape')
  row.hasScreenshot = true
  row.failureCount = 1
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
  const direct = record.getByTitle('查看首次异常截图')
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
  row.hasScreenshot = false
  row.failureCount = 3
  const scheduleRequests = () => events.filter((x) => x.endpoint === 'schedule')
  const modalRetry = loc('dialog[open]')
  const retryOrder = ['立即重试', '空闲后重试', '定时重试']
  const options = loc('dialog[open] .schedule-kinds button')
  await record.getByText('重试', { exact: true }).click()
  assert.equal(await btn('立即重试').getAttribute('aria-pressed'), 'true')
  assert.deepEqual(await options.allTextContents(), retryOrder)
  await modalRetry.getByRole('button', { name: '定时重试', exact: true }).click()
  const delay = page.getByLabel('延迟分钟', { exact: true })
  await delay.fill('0')
  assert.ok(await loc('.schedule-submit').isDisabled())
  await delay.fill('45')
  await loc('.schedule-target').filter({ hasText: '45 分钟' }).waitFor()
  await btn('明天').click()
  await page.getByLabel('执行时间', { exact: true }).fill('14:37')
  assert.ok(Number(await delay.inputValue()) > 45)
  assert.equal(await btn('明天').getAttribute('aria-pressed'), 'true')
  for (const width of [390, 960, 1475, 1154]) {
    await page.setViewportSize({ width, height: 724 })
    assert.ok(
      await modalRetry.locator('.schedule-content').evaluate((el) => el.scrollWidth <= el.clientWidth + 1),
    )
  }
  await page.waitForTimeout(180)
  await shot('retry')
  await loc('.schedule-submit').click()
  await modalRetry.waitFor({ state: 'hidden' })
  const booked = scheduleRequests().at(-1).body
  assert.equal(booked.id, row.id)
  assert.equal(booked.revision, row.revision)
  assert.ok(
    booked.confirmed &&
      booked.kind === 'retry' &&
      booked.time.time === '14:37' &&
      booked.time.date &&
      !booked.time.delay,
  )
  await record.getByRole('button', { name: '定时重试', exact: true }).click()
  assert.deepEqual(await options.allTextContents(), retryOrder)
  assert.equal(await options.nth(1).getAttribute('aria-pressed'), 'true')
  assert.equal(await loc('.schedule-submit').innerText(), '添加空闲后重试')
  assert.equal(await page.getByLabel('延迟分钟', { exact: true }).count(), 0)
  await modalRetry.getByRole('button', { name: '定时重试', exact: true }).click()
  await delay.fill('22')
  await loc('.schedule-submit').click()
  await modalRetry.waitFor({ state: 'hidden' })
  assert.deepEqual(scheduleRequests().at(-1).body.time, { delay: '22' })
  await record.getByRole('button', { name: '定时重试', exact: true }).click()
  assert.equal(await options.nth(1).getAttribute('aria-pressed'), 'true')
  assert.equal(await delay.count(), 0)
  await loc('.schedule-submit').click()
  await modalRetry.waitFor({ state: 'hidden' })
  const idle = scheduleRequests().at(-1).body
  assert.ok(idle.confirmed && idle.kind === 'idle' && !idle.time && idle.id === row.id)
  await btn('定时管理').click()
  await loc('.schedule-empty').filter({ hasText: '暂无执行操作' }).waitFor()
  await page.keyboard.press('Escape')
  assert.equal(scheduleRequests().length, 3)
  if (process.env.CAPTURE) await loc('.top').screenshot({ path: 'dist/live-top.png' })
  await record.getByText('已解决', { exact: true }).click()
  await loc('.live-muted .badge').waitFor()
  assert.ok(await record.getByRole('button', { name: '定时重试', exact: true }).isDisabled())
  const beforeImages = events.length
  await record.getByText('详情', { exact: true }).click()
  await loc('.trace-latest').waitFor()
  const previews = loc('.trace-preview img')
  await previews.nth(1).waitFor()
  assert.ok(await previews.evaluateAll((images) => images.every((img) => img.naturalWidth > 0)))
  assert.equal(await previews.count(), 2)
  const requests = () => events.slice(beforeImages).filter((e) => e.endpoint === 'screenshot')
  assert.deepEqual(
    requests()
      .map((e) => e.body)
      .sort((a, b) => a.id.localeCompare(b.id)),
    [
      { id: 'a1', picture: '' },
      { id: 'a3', picture: 'c'.repeat(24) },
    ],
  )
  assert.ok((await loc('dialog[open]').innerText()).includes('定位导出'))
  assert.equal(await loc('.trace-summary').count(), 3)
  assert.ok((await loc('.trace-summary').first().innerText()).includes('文件未生成'))
  assert.equal(await loc('.trace-success').count(), 1)
  for (const width of [1154, 1475, 768, 390]) {
    await page.setViewportSize({ width, height: 724 })
    await shot('timeline-' + width)
    assert.ok(await loc('.live-detail').evaluate((el) => el.scrollWidth <= el.clientWidth + 1))
    assert.ok(await loc('.live-trace').evaluate((el) => el.scrollWidth <= el.clientWidth + 1))
  }
  await page.setViewportSize({ width: 1154, height: 724 })
  await loc('.trace-notes summary').click()
  assert.ok(await loc('.trace-notes p').isVisible())
  assert.ok(await loc('.live-detail').evaluate((el) => el.scrollWidth <= el.clientWidth + 1))
  await loc('.trace-notes summary').click()
  await btn('最新在前').click()
  assert.ok((await loc('.trace-summary').first().innerText()).includes('定位导出'))
  await previews.last().click()
  await assertFront()
  assert.equal(await loc('.live-zoom img').getAttribute('src'), await previews.last().getAttribute('src'))
  assert.equal(requests().length, 2)
  await page.keyboard.press('Escape')
  await loc('.live-zoom').waitFor({ state: 'hidden' })
  assert.ok(await loc('.live-detail').isVisible())
  assert.equal(await loc('dialog[open]').count(), 1)
  await page.keyboard.press('Escape')
  await page.keyboard.press('Control+z')
  await record.locator('.badge').getByText('待处理', { exact: true }).waitFor()
  row.hasScreenshot = true
  traceMode = 'error'
  await record.locator('.trace-link').click()
  await loc('.trace-error').waitFor()
  traceMode = 'empty'
  await btn('重新读取').click()
  await page.getByText('本机暂无可核实的关联异常。').waitFor()
  assert.ok((await loc('.live-detail').innerText()).includes('定位导出'))
  traceMode = 'ok'
  await page.keyboard.press('Escape')
  failImage = true
  await record.locator('.trace-link').click()
  await btn('截图读取失败，重新加载').click()
  await loc('.trace-preview img').nth(1).waitFor()
  await page.keyboard.press('Escape')
  row.hasScreenshot = false
  await btn('显示列').click()
  assert.equal(await loc('.column-option').count(), 4)
  await btn('完成').click()
  await nav('执行记录')
  await record.waitFor()
  await shot('runs')
  await record.locator('.trace-link').click()
  await loc('.trace-latest').waitFor()
  assert.equal(await loc('.trace-summary').count(), 3)
  const firstPreview = loc('.trace-preview').first()
  await firstPreview.click()
  await assertFront()
  await page.keyboard.press('Escape')
  await viewer.waitFor({ state: 'detached' })
  assert.ok(await firstPreview.evaluate((el) => el === document.activeElement))
  await page.keyboard.press('Escape')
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
  scheduleRows = [
    executionItem('newer', '运行中', true),
    { ...executionItem('older', '运行失败'), kind: 'idle_again' },
  ]
  await btn('定时管理').click()
  const cards = loc('dialog[open] .schedule-item')
  await cards.first().getByText('运行中', { exact: true }).waitFor()
  assert.equal(await cards.getByText('已受理', { exact: true }).count(), 2)
  assert.ok((await cards.last().innerText()).includes('运行失败'))
  assert.ok(!(await cards.last().innerText()).includes('请同步核对结果'))
  assert.ok((await cards.last().innerText()).includes('空闲后再次执行'))
  assert.ok(!(await cards.last().innerText()).includes('预约 '))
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
  const completed = loc('[data-execution=a2]')
  await completed.getByText('定时', { exact: true }).click()
  assert.deepEqual(await options.allTextContents(), ['定时再次执行', '空闲后再次执行'])
  await btn('空闲后再次执行').click()
  assert.equal(await loc('dialog[open] .schedule-fields').count(), 0)
  await btn('添加空闲后再次执行').click()
  await loc('dialog[open]').waitFor({ state: 'hidden' })
  const idleAgain = scheduleRequests().at(-1).body
  assert.ok(
    idleAgain.confirmed && idleAgain.kind === 'idle_again' && !idleAgain.time && idleAgain.id === 'a2',
  )
  await completed.getByText('再次执行', { exact: true }).click()
  assert.deepEqual(await options.allTextContents(), ['立即再次执行', '空闲后再次执行', '定时再次执行'])
  assert.equal(await options.first().getAttribute('aria-pressed'), 'true')
  await btn('空闲后再次执行').click()
  assert.equal(await loc('.schedule-submit').innerText(), '添加空闲后再次执行')
  await btn('定时再次执行').click()
  await page.getByLabel('延迟分钟', { exact: true }).fill('15')
  await btn('添加定时再次执行').click()
  await loc('dialog[open]').waitFor({ state: 'hidden' })
  const timedAgain = scheduleRequests().at(-1).body
  assert.ok(timedAgain.kind === 'again' && timedAgain.time.delay === '15' && timedAgain.id === 'a2')
  await completed.getByText('再次执行', { exact: true }).click()
  replies.push('accepted')
  await btn('确认再次执行').click()
  await loc('.la-result').waitFor()
  const directAgain = events.filter((e) => e.endpoint === 'action').at(-1).body
  assert.ok(
    directAgain.confirmed && directAgain.kind === 'again' && !directAgain.time && directAgain.id === 'a2',
  )
  await page.keyboard.press('Escape')
  await record.getByText('定时', { exact: true }).click()
  assert.deepEqual(await options.allTextContents(), [
    '定时重试',
    '空闲后重试',
    '定时再次执行',
    '空闲后再次执行',
  ])
  for (const [width, height] of [
    [1908, 918],
    [1154, 724],
    [390, 724],
  ]) {
    await page.setViewportSize({ width, height })
    assert.ok(
      await options.evaluateAll((buttons) =>
        buttons.every(
          (b) =>
            b.title && b.getBoundingClientRect().right <= innerWidth && b.scrollWidth <= b.clientWidth + 1,
        ),
      ),
    )
  }
  await page.setViewportSize({ width: 1154, height: 724 })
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
  replies.push('accepted')
  await record.getByText('异常重试').click()
  await btn('确认重试').click()
  await loc('.la-result').waitFor()
  const immediate = events.filter((x) => x.endpoint === 'action').at(-1).body
  assert.ok(immediate.kind === 'retry' && immediate.confirmed && immediate.id === 'a1' && !immediate.time)
  await page.keyboard.press('Escape')
  await page.getByLabel('记录搜索').fill('abc')
  await loc('.live-empty').waitFor()
  await nav('计划超时建议')
  await page.getByText('本地草稿', { exact: true }).waitFor()
  // The plan editor now runs directly in the main window.
  assert.equal(await btn('打开计划工具').count(), 0)
  assert.ok(await btn('连接影刀').isVisible())
  assert.ok((await loc('main').innerText()).includes('核对历史'))
  await nav('系统监控')
  const reenter = page.waitForRequest((req) => req.url().endsWith('/api/plans'))
  await nav('计划超时建议')
  await reenter

  await page.getByText('本地草稿', { exact: true }).waitFor()
  assert.ok(events.filter((x) => x.endpoint === 'plans').length >= 2)
  assert.equal(events.filter((x) => x.endpoint === 'desktop' || x.endpoint === 'plan-command').length, 0)
  await nav('系统监控')
  const buildLabel = await loc('main p[title*="构建时"]').innerText()
  assert.match(buildLabel, /^Web 构建 · (?:(?:开发版|v\d+\.\d+\.\d+) · [a-f0-9]{12}(?: · 有本地改动)?|源码包 · 未核实提交)$/)
  if (existsSync(new URL('../../.git', import.meta.url))) {
    const commit = execFileSync('git', ['rev-parse', 'HEAD'], {
      cwd: new URL('../../', import.meta.url), encoding: 'utf8', windowsHide: true,
    }).trim()
    assert.ok(buildLabel.includes(commit.slice(0, 12)), '构建版本应与当前检出的提交一致')
  }
  assert.ok(!demo.includes('当前页面构建时的源码版本'))
  assert.ok((await loc('main').innerText()).includes('27 MiB'))
  await loc('.res-values').filter({ hasText: '40.0 MiB' }).waitFor()
  assert.ok((await loc('.res-grid').innerText()).includes('24.0 MiB'))
  await btn('近 6 小时').click()
  await loc('.res-empty').first().waitFor()
  await btn('近 7 天').click()
  await loc('.res-values').filter({ hasText: '60.0 MiB' }).waitFor()
  assert.ok((await loc('.res-grid').innerText()).includes('0.75%'))
  await loc('.res-plot').first().hover()
  await loc('.res-tip').filter({ hasText: '峰值' }).waitFor()
  await page.mouse.move(2, 2)
  await shot('health')
  for (const width of [1475, 1154, 960, 390]) {
    await page.setViewportSize({ width, height: 724 })
    for (const n of ['运行看板', '执行记录', '异常管理', '计划超时建议', '系统监控']) {
      await nav(n)
      await page.waitForTimeout(220)
      assert.ok(await loc('main').evaluate((e) => e.scrollWidth <= e.clientWidth + 1), n + ' at ' + width)
      if (n === '系统监控') {
        await loc('.res-grid').waitFor()
        assert.equal(await btn('近 7 天').getAttribute('aria-pressed'), 'true')
        assert.ok(
          await loc('.res-chart').evaluateAll((nodes) =>
            nodes.every((e) => e.scrollWidth <= e.clientWidth + 1),
          ),
        )
        await shot('health-' + width)
      }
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
  // Multiple selection is page-local. Use synthetic jobs only and intercept every write.
  await page.setViewportSize({ width: 1154, height: 724 })
  batchRows = [
    row,
    { ...row, id: 'a3', name: '订单复核', robot: 'bot-03', loop: true },
    { ...row, id: 'a4', name: '数据归档', robot: 'bot-04' },
  ]
  const selectedAll = loc('.live-head .live-pick'),
    toolbar = loc('.live-bulk')
  const op = (name) => toolbar.locator('[data-op="' + name + '"]')
  const history = (route) => events.filter((e) => e.endpoint === route).map((e) => e.body)
  const modal = loc('dialog.live-batch[open]')
  const finish = async () => {
    await modal.getByRole('button', { name: '完成', exact: true }).click()
    await modal.waitFor({ state: 'hidden' })
    await toolbar.waitFor({ state: 'hidden' })
  }
  await nav('异常管理')
  await page.getByTitle('筛选记录状态').selectOption({ label: '待处理' })
  await selectedAll.check()
  await shot('selected')
  assert.equal(await loc('.live-entry[data-selected]').count(), 3)
  await loc('[data-execution=a3] .live-pick').uncheck()
  assert.ok(await selectedAll.evaluate((el) => el.indeterminate))
  await op('无需处理').click()
  assert.equal(await modal.locator('.batch-item').count(), 2)
  await btn('取消').click()
  assert.equal(history('batch-mark').length, 0)
  await op('已解决').click()
  assert.ok(await btn('批量处理循环异常').isDisabled())
  await btn('确认标为已解决 2 条').click()
  await finish()
  assert.equal(history('batch-mark').length, 1)
  const marked = history('batch-mark')[0]
  assert.deepEqual(
    marked.items.map((item) => item.id),
    ['a1', 'a4'],
  )
  assert.ok(marked.confirmed && marked.mark === '已解决' && marked.items[0].revision === row.revision)
  assert.equal(history('ignore-loops').length, 0)
  const undoRequest = page.waitForResponse((res) => res.url().endsWith('/api/mark'))
  await page.getByTitle('撤销处理方式 Ctrl+Z').click()
  await undoRequest
  assert.equal(history('mark').at(-1).mark, '待处理')
  await selectedAll.check()
  await op('analyze').click()
  assert.ok((await modal.innerText()).includes('循环任务跳过 AI'))
  await btn('取消').click()
  await page.getByLabel('记录搜索').fill('abc')
  await toolbar.waitFor({ state: 'hidden' })
  await loc('.live-empty').waitFor()
  await page.getByLabel('记录搜索').fill('')
  await selectedAll.check()
  await op('retry').click()
  assert.deepEqual(await options.allTextContents(), retryOrder)
  assert.equal(await options.first().getAttribute('aria-pressed'), 'true')
  await btn('空闲后重试').click()
  const fromSchedule = history('schedule').length
  await btn('确认空闲后重试 3 条').click()
  await finish()
  const scheduled = history('schedule').slice(fromSchedule)
  assert.equal(new Set(scheduled.map((b) => b.ticket)).size, 3)
  assert.ok(scheduled.every((b) => b.confirmed && b.kind === 'idle' && !b.time))
  batchRows = [
    ...batchRows,
    data[1],
    {
      ...row,
      id: 'run',
      name: '正在运行的导出',
      hasIssue: false,
      currentState: '运行中',
      state: '运行中',
    },
    {
      ...row,
      id: 'queue',
      name: '队列任务',
      hasIssue: false,
      currentState: '等待调度',
      state: '等待调度',
    },
    {
      ...row,
      id: 'old',
      name: '已恢复任务',
      currentState: '完成',
      recovered: true,
    },
  ]
  await nav('执行记录')
  await selectedAll.check()
  await op('stop').click()
  assert.equal(await modal.locator('[data-result=待确认]').count(), 2)
  await btn('定时停止').click()
  await page.getByLabel('延迟分钟', { exact: true }).fill('15')
  await btn('确认定时停止 1 条').click()
  await finish()
  const stopped = history('schedule').at(-1)
  assert.ok(stopped.kind === 'stop' && stopped.id === 'run' && stopped.time.delay === '15')
  await selectedAll.check()
  await op('again').click()
  assert.equal(await modal.locator('[data-result=待确认]').count(), 5)
  const beforeRepeats = history('schedule').length
  await btn('空闲后再次执行').click()
  await btn('确认空闲后再次执行 5 条').click()
  await finish()
  const repeats = history('schedule').slice(beforeRepeats)
  assert.equal(new Set(repeats.map((b) => b.ticket)).size, 5)
  assert.ok(repeats.every((b) => b.kind === 'idle_again' && !b.time && b.confirmed))
  await selectedAll.check()
  await op('retry').click()
  assert.equal(await modal.locator('[data-result=已跳过]').count(), 4)
  await shot('batch')
  const before = history('action').length
  replies.push('accepted', 'unknown')
  await btn('确认异常重试 3 条').click()
  await modal.getByRole('button', { name: '完成', exact: true }).waitFor()
  assert.equal(await modal.locator('[data-result=待核实]').count(), 1)
  assert.equal(await modal.locator('[data-result=未执行]').count(), 1)
  assert.equal(await modal.locator('[data-result=已受理]').count(), 1)
  await finish()
  const retries = history('action').slice(before)
  assert.deepEqual(
    retries.map((x) => x.id),
    ['a1', 'a3'],
  )
  assert.ok(
    retries.every((x) => x.kind === 'retry' && x.confirmed && x.state === '异常' && x.batchEpoch === 0),
  )
  assert.notEqual(retries[0].ticket, retries[1].ticket)
  await selectedAll.check()
  await op('again').click()
  replies.push('slow')
  await btn('确认再次执行 5 条').click()
  await btn('停止后续提交').click()
  await finish()
  assert.equal(history('action').length, before + 3)
  assert.equal(history('action').at(-1).kind, 'again')
  await selectedAll.check()
  await op('stop').click()
  replies.push('skipped', 'accepted')
  await btn('确认停止任务 2 条').click()
  await finish()
  assert.deepEqual(
    history('action')
      .slice(-2)
      .map((x) => x.id),
    ['run', 'queue'],
  )
  assert.equal(history('analyze').length, 0)
  for (const width of [1475, 1154, 960, 390]) {
    await page.setViewportSize({ width, height: 724 })
    await selectedAll.check()
    assert.ok(await loc('main').evaluate((e) => e.scrollWidth <= e.clientWidth + 1))
    await op('retry').click()
    await btn('定时重试').click()
    assert.ok(await modal.evaluate((e) => e.scrollWidth <= e.clientWidth + 1))
    assert.ok(await modal.locator('.schedule-content').evaluate((e) => e.scrollWidth <= e.clientWidth + 1))
    await btn('取消').click()
    await btn('清空选择').click()
  }
  assert.equal(replies.length, 0)
  for (const width of [1475, 1154, 1141, 1024, 981, 960, 821, 750, 681, 611, 560, 390, 360, 320]) {
    await page.setViewportSize({ width, height: 724 })
    assert.ok(
      await loc('.top').evaluate(
        (e) =>
          e.scrollWidth <= e.clientWidth + 1 &&
          e.getBoundingClientRect().right <= innerWidth + 1 &&
          Array.from(e.children).every(
            (c) => c.getBoundingClientRect().bottom <= e.getBoundingClientRect().bottom + 1,
          ),
      ),
      'top overflow ' + width,
    )
    assert.ok(await indicator.isVisible())
  }
  await page.setViewportSize({ width: 1154, height: 724 })
  batchRows = Array.from({ length: 51 }, (_, i) => ({
    ...row,
    id: 'bulk-' + i,
  }))
  await nav('执行记录')
  await loc('[data-execution="bulk-49"]').waitFor()
  await selectedAll.check()
  assert.equal(await loc('.live-entry[data-selected]').count(), 50)
  await page.getByTitle('下一页').click()
  await loc('[data-execution="bulk-50"]').waitFor()
  assert.equal(await toolbar.count(), 0)
  assert.equal(await selectedAll.isChecked(), false)
  await selectedAll.check()
  await op('retry').click()
  assert.equal(await modal.locator('.batch-item').count(), 1)
  await btn('取消').click()
  batchRows = batchRows.slice(0, 50)
  await btn('刷新记录').click()
  await loc('[data-execution="bulk-49"]').waitFor()
  assert.equal(await toolbar.count(), 0)
  assert.deepEqual(problems, [])
  assert.equal(events.filter((x) => x.endpoint === 'session').length, 1)
  console.log(
    'PASS 本机正式构建、演示隔离、握手、启动、暂停、巡检、插件状态与实际读取来源、14 档顶栏宽度、异常历程、同次摘要、截图、读取恢复、处置与撤销、多选批量标记和任务控制、分批中止、定时重试、计划草稿、资源面板、4 档布局。全部为拦截测试。',
  )
} finally {
  await browser.close()
}
