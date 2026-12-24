// Offline integration test. All helper routes and the HTML bootstrap are fulfilled in memory.
import { chromium } from 'playwright-core'
import { existsSync, readFileSync } from 'node:fs'
import assert from 'node:assert/strict'

const exe = [
  'C:/Program Files/Google/Chrome/Application/chrome.exe',
  'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',
].find(existsSync)
if (!exe) throw Error('需要本机 Chrome 或 Edge')
const html = readFileSync(new URL('../dist/live/index.html', import.meta.url), 'utf8').replace(
  "connect-src 'none'",
  "connect-src 'self'",
)
assert.ok(html.includes("connect-src 'self'"), '请先构建正式 Web 界面')
const origin = 'http://127.0.0.1:50123'
const ticket = 'x'.repeat(43)
const key = 'y'.repeat(43)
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
  const v = {
    web_start_page: '运行看板',
    start_time: '08:00',
    end_time: '17:30',
    frequency_minutes: 10,
    recovery_batch_size: 50,
    loop_error_threshold: 5,
    read_roster: true,
    ai_backend: 'cli',
    yingdao_connection: 'fallback',
    ai_api_base_url: '',
    ai_api_model: '',
    codex_model: 'codex',
    ai_auto_retry: false,
    max_auto_retries: 2,
    retry_timeout_minutes: 45,
    block_if_same_task_running: true,
    block_high_risk_keywords: true,
    block_if_evidence_insufficient: true,
    require_recent_success: true,
    retry_block_keywords: ['支付'],
    loop_task_names: ['日报'],
    retry_blacklist: [],
  }
  const snap = {
    values: v,
    revision: 'old',
    names: ['10min_取数', '日报', '支付列表', '采购'],
    autoLoops: ['10min_取数'],
    models: ['codex'],
    defaultWords: ['支付', '采购'],
    shadowReady: false,
    publicCloud: true,
  }
  const counts = {
    total: 10,
    success: 8,
    failure: 2,
    denominator: 10,
    successRate: 80,
    other: 0,
    historicalFailure: 3,
    recovered: 1,
  }
  const task = { ...counts, name: '日报', failureRate: 20 }
  const current = new Date().toISOString().slice(0, 7) + '-01'
  const trend = [{ ...counts, start: current, end: current, label: current }]
  let slowStats = false
  const stats = {
    detailId: 'snapshot',
    summary: counts,
    today: { ...counts, date: current },
    trends: { day: trend, month: trend, week: trend },
    rules: {
      exclude_loops: false,
      retry_mode: 'attempts',
      exclude_advanced: false,
      stopped_as_failure: false,
    },
    failureDetails: { rate: [task], count: [task] },
    rankings: { rate: [task], count: [task] },
    availableRpas: snap.names,
    revision: 'v',
    excludedLoops: 0,
    excludedAdvanced: 0,
    invalidDates: 0,
    incompleteChainRecords: 0,
  }

  let avatar = ''
  let cliFailure = '未找到飞书 CLI，请检查本机安装。'
  let saveFails = false
  let pluginOnline = true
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
      request.headers()['x-sentinel'] !== (path === '/api/session' ? ticket : key) ||
      ![
        'session',
        'feishu',
        'robots',
        'watch',
        'status',
        'overview',
        'settings',
        'save-settings',
        'test-ai',
        'stats',
        'stats-rules',
        'clear-stats',
        'ui-pref',
        'cache-preview',
        'cache-clear',
        'stats-detail',
        'plugin-version',
      ]
        .map((route) => '/api/' + route)
        .includes(path)
    ) {
      problems.push('未授权路由 ' + path)
      return route.abort()
    }
    const body = request.postDataJSON()
    calls.push({ path, body })
    if (path === '/api/session') return route.fulfill({ json: { key } })
    if (path === '/api/status')
      return route.fulfill({
        json: {
          last: '',
          next: '',
          landing: '运行看板',
          job: '',
          serial: 0,
          paused: false,
          roster: true,
          frequency: 10,
          start: '08:00',
          end: '17:30',
          configured: true,
          problem: '',
          message: '',
          actionProblem: '',
          events: [],
          backend: 'cli',
          automatic: false,
          cpu: 0,
          memory: 10,
          seconds: 15,
        },
      })
    if (path === '/api/overview') return route.fulfill({ json: { rows: [], retries: [], pending: 0 } })
    if (path === '/api/settings') return route.fulfill({ json: snap })
    if (path === '/api/save-settings') {
      assert.equal(body.revision, snap.revision)
      if (body.values) snap.values = body.values
      else snap.shadowReady = true
      snap.revision += '-new'
      return route.fulfill({ json: snap })
    }
    if (path === '/api/ui-pref') return route.fulfill({ json: { saved: true } })
    if (path === '/api/plugin-version')
      return pluginOnline
        ? route.fulfill({ json: { version: '1.6.3', patrol: true } })
        : route.fulfill({ status: 409, json: { error: '未连接插件' } })
    if (path === '/api/stats-detail') {
      assert.equal(body.detailId, 'snapshot')
      return route.fulfill({
        json: {
          total: 1,
          rows: [
            {
              id: 'id',
              time: Date.now(),
              name: '统计执行明细测试',
              robot: 'bot-02',
              state: '异常',
              outcome: 'failure',
              historicalFailure: 1,
              recovered: 0,
            },
          ],
        },
      })
    }
    if (path === '/api/cache-preview')
      return route.fulfill({
        json: {
          groups: Object.fromEntries(
            body.groups.map((k) => [k, { count: 2, version: 'cache', statsVersion: 'verified' }]),
          ),
        },
      })
    if (path === '/api/cache-clear') return route.fulfill({ json: { cleared: 2 } })
    if (path === '/api/stats') {
      if (slowStats) await new Promise((resolve) => setTimeout(resolve, 800))
      return route.fulfill({ json: { ...stats, ...body, selectedRpas: body.selected } })
    }
    if (path === '/api/stats-rules') {
      assert.equal(body.revision, stats.revision)
      stats.rules = body.rules
      return route.fulfill({ json: { rules: body.rules } })
    }
    if (path === '/api/clear-stats')
      return route.fulfill({ json: body.confirm ? { cleared: 2 } : { count: 2, version: 'cache' } })
    if (path === '/api/test-ai') return route.fulfill({ json: { ok: true } })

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
  await page.goto(origin + '/#sentinel=' + ticket)
  await find('.avatar').waitFor()
  assert.equal(new URL(page.url()).hash, '')
  assert.equal(requests('session').length, 1)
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
  assert.match(await find('.lr-row[data-id=three]').innerText(), /平台状态未识别/)
  await flag('one', 'watch').check()
  await flag('one', 'down').check()
  await flag('two', 'evening').check()
  await toggle('开启机器人监测').check()
  await toggle('Windows 桌面提醒').check()
  await toggle('18:00 飞书加急提醒').check()
  const observe = () => page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')))
  Object.assign(fixture.robots[0], { status: 'running', online: true })
  await observe()
  await find('.lr-row[data-id=one]').filter({ hasText: '运行中' }).waitFor()
  assert.ok(await flag('one', 'watch').isChecked())
  assert.deepEqual(requests('robots').at(-1).body, { poll: true })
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
  await find('.lr-warning').filter({ hasText: '90 秒' }).waitFor()
  fixture.updatedAt = new Date(Date.now() + 8 * 3600000).toISOString().slice(0, 19).replace('T', ' ')
  await observe()
  await find('.lr-row[data-id=one] .badge.green').waitFor()
  assert.match(await find('.lr-page .heading').innerText(), /每 30 秒/)
  assert.equal(requests('robots').filter((r) => r.body.refresh).length, 1)
  if (process.env.CAPTURE) await page.screenshot({ path: 'dist/live-robots.png' })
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
  await page.setViewportSize({ width: 1154, height: 724 })
  const field = (name) => page.getByLabel(name, { exact: true })
  const gap = async (name) => {
    for (const width of [1154, 390]) {
      await page.setViewportSize({ width, height: 724 })
      const overflow = await page.evaluate(() =>
        ['.shell', '.desktop', 'main', '.page', '.cfg-panel', '.cfg-layout'].filter((k) => {
          const el = document.querySelector(k)
          return el && el.scrollWidth > el.clientWidth + 2
        }),
      )
      assert.deepEqual(overflow, [], name + ' ' + width)
    }
    await page.setViewportSize({ width: 1154, height: 724 })
    await page.locator('main').evaluate((el) => el.scrollTo(0, 0))
  }
  await nav('巡检设置')
  await button('巡检计划').click()
  await field('巡检频率').fill('20')
  await gap('schedule')
  await button('循环任务').click()
  assert.ok(await field('10min_取数').isChecked())
  assert.ok(await field('10min_取数').isDisabled())
  await field('采购').check()
  await gap('loop')
  await button('重试保护').click()
  assert.ok(await field('支付列表').isChecked())
  await field('自动重试超时（预留）').fill('12')
  await field('风险关键词').fill('采购')
  await button('添加关键词').click()
  assert.ok(await field('采购').isChecked())
  await gap('protection')
  await button('AI 分析').click()
  await field('分析后端').selectOption('api')
  await field('Base URL').fill('https://example.invalid/v1')
  await field('模型名').fill('test')
  await field('API Key').fill('fake-key')
  await button('测试连接').click()
  await page.locator('.cfg-pass').waitFor()
  await gap('api')
  await button('保存设置').click()
  await find('.cfg-saved').waitFor()
  assert.equal(await field('API Key').inputValue(), '')
  const saved = requests('save-settings')[0].body
  assert.equal(saved.values.frequency_minutes, 20)
  assert.equal(saved.values.retry_timeout_minutes, 12)
  assert.deepEqual(saved.values.loop_task_names, ['日报', '采购'])
  await button('影刀连接').click()
  await find('.cfg-plugin-heading h3').filter({ hasText: '尚未检测' }).waitFor()
  await button('检测已连接插件').click()
  await find('.cfg-plugin-heading h3').filter({ hasText: '已连接 v1.6.3' }).waitFor()
  assert.match(await find('.cfg-plugin-result').innerText(), /已允许读取巡检历史/)
  await gap('credentials')
  pluginOnline = false
  await button('检测已连接插件').click()
  await find('.cfg-plugin-heading h3').filter({ hasText: '未能确认版本' }).waitFor()
  assert.doesNotMatch(await find('.cfg-plugin').innerText(), /1\.6\.3/)
  await field('Access Key ID').fill('fake')
  await field('Access Key Secret').fill('pair')
  page.on('dialog', (d) => d.accept())
  await button('更新影刀凭据').click()
  await find('.cfg-test h3').filter({ hasText: '已配置' }).waitFor()
  assert.deepEqual(requests('save-settings').at(-1).body.shadow, { id: 'fake', secret: 'pair' })
  assert.equal(await field('Access Key ID').inputValue(), '')
  await nav('运行统计')
  await page.locator('.st-rank button').first().waitFor()
  await gap('stats')
  await page.locator('.st-rank button').first().click()
  await page.getByText('统计执行明细测试').waitFor()
  assert.equal(requests('stats-detail').at(-1).body.name, '日报')
  await page.getByTitle('关闭统计明细').click()
  slowStats = true
  await nav('运行看板')
  await nav('运行统计')
  await page.locator('.view-progress').waitFor()
  assert.ok(await page.locator('.st-rank button').first().isVisible(), '统计刷新期间显示上次结果')
  await page.locator('.view-progress').waitFor({ state: 'hidden' })
  slowStats = false
  await button('全部 RPA').click()
  await field('日报').check()
  await page.getByPlaceholder('搜索 RPA 名称').fill('采购')
  await field('采购').check()
  await button('查询 · 2').click()
  await button('统计口径').click()
  await field('剔除循环任务').check()
  await button('保存并查询').click()
  await button('统计口径').click()
  await button('预览并清理统计缓存').click()
  await button('确认清理统计缓存').click()
  await button('预览并清理统计缓存').waitFor()
  assert.deepEqual(requests('stats').at(-1).body.selected, ['日报', '采购'])
  assert.equal(requests('stats-rules').at(-1).body.rules.exclude_loops, true)
  assert.equal(
    await page.evaluate(() => JSON.stringify([localStorage, sessionStorage]).includes('fake-key')),
    false,
  )
  const last = requests('cache-clear')
  assert.equal(requests('cache-preview').length, 1)
  assert.deepEqual(last.at(-1).body.groups, ['statistics'])
  assert.equal(last.at(-1).body.preview.statistics.statsVersion, 'verified')
  assert.equal(last.at(-1).body.preview.statistics.version, 'cache')
  assert.equal(last.at(-1).body.confirm, true)

  await page.getByTitle('取消本次口径修改').click()
  await nav('巡检设置')
  await button('本地缓存').click()
  assert.equal(await page.getByRole('heading', { name: '本地缓存', exact: true }).count(), 1)
  await field('飞书资料').check()
  await page.getByRole('checkbox', { name: '运行统计', exact: true }).uncheck()
  await button('预览清除范围').click()
  await button('确认清除 4 份缓存').waitFor()
  await gap('cache')
  assert.deepEqual(requests('cache-preview').at(-1).body.groups, ['pages', 'profile'])
  await button('取消').click()
  await button('预览清除范围').waitFor()
  assert.equal(requests('cache-clear').length, 1, '取消清理必须保留资料和页面快照')
  assert.deepEqual(await page.evaluate(() => [localStorage.length, sessionStorage.length]), [0, 0])
  console.log('巡检设置、插件实测版本与断开、AI 与影刀凭据遮盖、任务筛选、统计口径和缓存预览取消模拟通过。')
  assert.equal(requests('session').length, 1)
  const noticePage = await context.newPage()
  const beforeWatch = requests('watch').length
  await noticePage.goto(origin + '/#sentinel=' + ticket + '&page=robots')
  await noticePage.locator('.lr-events').waitFor({ timeout: 5000 })
  assert.equal(new URL(noticePage.url()).hash, '')
  assert.equal(requests('watch').length, beforeWatch)
  await noticePage.locator('.yd-status').click()
  await noticePage.getByRole('button', { name: '影刀连接设置', exact: true }).click()
  await noticePage.locator('.cfg-sources').waitFor({ timeout: 5000 })
  await noticePage.close()
  assert.deepEqual(problems, [])
  console.log('机器人名单、保存预览、取消、只读刷新、失败待核实与布局模拟通过。未使用外网或真实助手。')
} finally {
  await browser.close()
}
