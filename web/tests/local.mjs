// Offline integration test. All helper routes and the HTML bootstrap are fulfilled in memory.
import { chromium } from 'playwright-core'
import { existsSync, readFileSync } from 'node:fs'
import assert from 'node:assert/strict'

const exe = [
  'C:/Program Files/Google/Chrome/Application/chrome.exe',
  'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',
].find(existsSync)
if (!exe) throw Error('需要本机 Chrome 或 Edge')
const html = readFileSync(new URL('../dist/index.html', import.meta.url), 'utf8').replace(
  "connect-src 'none'",
  "connect-src 'self'",
)
assert.ok(html.includes("connect-src 'self'"), '请先构建最新 Web 原型')
const origin = 'http://127.0.0.1:50123'
const key = 'x'.repeat(43)
const browser = await chromium.launch({
  executablePath: exe,
  headless: true,
  args: ['--disable-background-networking', '--no-first-run'],
})
try {
  const context = await browser.newContext({
    offline: true,
    serviceWorkers: 'block',
    locale: 'zh-CN',
    timezoneId: 'Asia/Shanghai',
    viewport: { width: 1475, height: 724 },
  })
  const page = await context.newPage()
  page.setDefaultTimeout(3500)
  const find = (s) => page.locator(s)
  const button = (name) => page.getByRole('button', { name, exact: true })
  const nav = (name) => find('nav button[aria-label="' + name + '"]').click()
  const toggle = (name) => page.getByRole('switch', { name, exact: true })
  const flag = (id, k) => find('.lr-row[data-id="' + id + '"] input[data-field="' + k + '"]')
  const calls = []
  const problems = []
  const requests = (name) => calls.filter((c) => c.path === '/api/' + name)
  const rec = (id, name, online, status) => ({
    id,
    name,
    online,
    status,
    watch: false,
    down: false,
    up: false,
    evening: false,
  })
  const fixture = {
    revision: 0,
    enabled: false,
    windows: false,
    urgent: false,
    updatedAt: '',
    error: '',
    events: [],
    robots: [],
  }
  let avatar = ''
  let cliFailure = '未找到飞书 CLI，请检查本机安装。'
  let saveFails = false
  let tracking = false
  page.on('pageerror', (error) => problems.push(error.message))
  await context.route('**/*', async (route) => {
    const request = route.request()
    const { origin: src, pathname: path, search } = new URL(request.url())
    if (src !== origin || search) {
      problems.push('意外请求已拦截')
      return route.abort()
    }
    if (request.method() === 'GET' && path === '/')
      return route.fulfill({ contentType: 'text/html; charset=utf-8', body: html })
    if (
      request.method() !== 'POST' ||
      request.headers()['x-sentinel'] !== key ||
      !['/api/feishu', '/api/robots', '/api/watch', '/api/ping'].includes(path)
    ) {
      problems.push('未授权路由 ' + path)
      return route.abort()
    }
    const body = request.postDataJSON()
    calls.push({ path, body })
    if (path === '/api/ping') return route.fulfill({ json: {} })
    if (path === '/api/feishu') {
      const { month } = body
      return route.fulfill({
        json: {
          version: cliFailure ? '' : '1.23.4',
          name: cliFailure ? '' : '测试账号',
          avatar: cliFailure ? '' : avatar,
          calendar: '测试排班',
          month,
          error: cliFailure,
          days: cliFailure ? {} : { [month + '-01']: '上班', [month + '-02']: '休息' },
        },
      })
    }
    if (tracking) problems.push('机器人请求重叠')
    tracking = true
    try {
      if (path === '/api/robots' && body.refresh) {
        await new Promise((resolve) => setTimeout(resolve, 65))
        fixture.updatedAt = '2026-12-18 17:00:00'
        fixture.robots = [
          rec('one', '样例一', true, 'idle'),
          rec('two', '样例二', false, 'offline'),
          rec('three', '样例三', null, 'unknown'),
        ]
      }
      if (path === '/api/watch') {
        if (saveFails) return route.fulfill({ status: 503, json: {} })
        assert.equal(body.revision, fixture.revision)
        fixture.revision++
        fixture.robots = fixture.robots.map((r) => ({
          ...r,
          ...body.robots.find((choice) => choice.id === r.id),
        }))
        for (const k of ['enabled', 'windows', 'urgent']) fixture[k] = body[k]
      }
      return route.fulfill({ json: fixture })
    } finally {
      tracking = false
    }
  })
  await page.goto(origin + '/#sentinel=' + key)
  await find('.metric').first().waitFor()
  assert.equal(new URL(page.url()).hash, '')
  assert.equal(requests('feishu').length, 0)
  avatar = await page.evaluate(() => {
    const canvas = document.createElement('canvas')
    canvas.width = 2
    canvas.height = 2
    return canvas.toDataURL()
  })
  await find('.avatar').click()
  await find('.fs-panel').waitFor()
  assert.equal(await find('.fs-example').count(), 0)
  assert.equal(await find('.fs-status').innerText(), '待检测')
  assert.equal(requests('feishu').length, 0)
  await button('检测飞书连接').click()
  await find('.fs-warning').waitFor()
  assert.match(await find('.fs-warning').innerText(), /未找到飞书 CLI/)
  assert.ok((await find('.fs-day[data-state=未读取]').count()) >= 28)
  await button('巡检计划').click()
  cliFailure = '飞书登录授权失败，请重新授权。'
  await button('检测飞书连接').click()
  await find('.fs-quick .fs-warning').filter({ hasText: '授权失败' }).waitFor()
  cliFailure = ''
  await button('检测飞书连接').click()
  await find('.avatar img').waitFor()
  assert.equal(await find('.avatar img').getAttribute('alt'), '测试账号')
  await button('查看排班日历').click()
  assert.equal(await find('.fs-cli strong').innerText(), '1.23.4')
  assert.equal(await find('.fs-avatar img').getAttribute('src'), avatar)
  assert.equal(await find('.fs-day[data-state=上班]').count(), 1)
  assert.equal(await find('.fs-day[data-state=休息]').count(), 1)
  assert.ok((await find('.fs-day[data-state=未知]').count()) >= 26)
  const original = await find('.fs-nav b').getAttribute('data-month')
  await button('下个月').click()
  await find('.fs-panel[aria-busy=false] .fs-day[data-state=上班]').waitFor()
  assert.notEqual(await find('.fs-nav b').getAttribute('data-month'), original)
  await button('上个月').click()
  await find('.fs-panel[aria-busy=false] .fs-day[data-state=上班]').waitFor()
  assert.equal(await find('.fs-nav b').getAttribute('data-month'), original)
  assert.equal(requests('feishu').length, 5)
  for (const { body } of requests('feishu')) assert.match(body.month, /^20\d\d-\d\d$/)
  console.log('飞书检测、授权异常、头像与月历模拟通过')
  await nav('机器人状态')
  await find('.lr-list .lr-empty').filter({ hasText: '刷新机器人' }).waitFor()
  assert.deepEqual(
    requests('robots').map((c) => c.body),
    [{}],
  )
  assert.equal(await find('.robot-controls').count(), 0)
  assert.equal(await toggle('开启机器人监测').isChecked(), false)
  assert.equal(await toggle('18:00 飞书加急提醒').isChecked(), false)
  await button('刷新机器人').click()
  await flag('one', 'watch').waitFor()
  assert.deepEqual(
    requests('robots').map((c) => c.body),
    [{}, { refresh: true }],
  )
  assert.equal(await find('.lr-row').count(), 3)
  assert.match(await find('.lr-row[data-id=three]').innerText(), /待核实/)
  await flag('one', 'watch').check()
  await flag('one', 'down').check()
  await flag('two', 'evening').check()
  await toggle('开启机器人监测').check()
  await toggle('Windows 桌面提醒').check()
  await toggle('18:00 飞书加急提醒').check()
  fixture.robots.reverse()
  fixture.events = [{ time: '2026-12-18 17:10:00', message: '测试事件' }]
  await button('刷新记录').click()
  await find('.lr-event').waitFor()
  assert.deepEqual(requests('robots').at(-1).body, {})
  assert.equal(await flag('one', 'watch').isChecked(), true)
  assert.equal(await flag('two', 'watch').isChecked(), false)
  await page.getByLabel('搜索机器人', { exact: true }).fill('样例一')
  await button('保存监测设置').click()
  const preview = await find('.lr-confirm').innerText()
  for (const word of ['样例二', '本人', '18:00', '机器人私聊', '电话加急', '短信加急'])
    assert.ok(preview.includes(word), word)
  await button('取消').click()
  assert.equal(requests('watch').length, 0)
  await button('保存监测设置').click()
  await button('确认保存').click()
  await find('.lr-config').filter({ hasText: '已核对本机监测设置' }).waitFor()
  assert.equal(requests('watch').length, 1)
  assert.deepEqual(requests('watch')[0].body, {
    revision: 0,
    enabled: true,
    windows: true,
    urgent: true,
    robots: [
      { id: 'three', watch: false, down: false, up: false, evening: false },
      { id: 'two', watch: false, down: false, up: false, evening: true },
      { id: 'one', watch: true, down: true, up: false, evening: false },
    ],
  })
  await page.getByLabel('搜索机器人', { exact: true }).fill('')
  saveFails = true
  await toggle('开启机器人监测').uncheck()
  await button('保存监测设置').click()
  await button('确认保存').click()
  await find('.lr-page > .lr-warning').filter({ hasText: '待核实' }).waitFor()
  assert.equal(requests('watch').length, 2)
  assert.ok(await button('保存监测设置').isDisabled())
  fixture.error = '机器人列表读取失败'
  await button('刷新记录').click()
  await find('.lr-page > .lr-warning').filter({ hasText: fixture.error }).waitFor()
  assert.equal(await find('.lr-row .lr-state .badge.gray').count(), 3)
  assert.equal(requests('watch').length, 2)
  for (const width of [1475, 1024, 820, 390]) {
    await page.setViewportSize({ width, height: 724 })
    assert.equal(await find('main').evaluate((el) => el.scrollWidth - el.clientWidth), 0, '窗口宽度 ' + width)
    assert.equal(
      await find('.lr-scroll').evaluate((el) => el.scrollWidth - el.clientWidth),
      0,
      '机器人表格宽度 ' + width,
    )
  }
  assert.deepEqual(problems, [])
  console.log('机器人名单、保存预览、取消、只读刷新、失败待核实与布局模拟通过。未使用外网或真实助手。')
} finally {
  await browser.close()
}
