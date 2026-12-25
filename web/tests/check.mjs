import { chromium } from 'playwright-core'
import { execFileSync } from 'node:child_process'
import { existsSync } from 'node:fs'
import assert from 'node:assert/strict'
const exe = [
  'C:/Program Files/Google/Chrome/Application/chrome.exe',
  'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',
].find(existsSync)
if (!exe) throw Error('需要本机 Chrome 或 Edge')
const url = new URL('../dist/index.html', import.meta.url).href
const browser = await chromium.launch({
  executablePath: exe,
  headless: true,
  args: ['--disable-background-networking', '--no-first-run'],
})
const cdp = await browser.newBrowserCDPSession()
const issues = []
let checks = 0
function verify(ok, name) {
  assert.ok(ok, name)
  checks++
}
async function memory() {
  const pids = (await cdp.send('SystemInfo.getProcessInfo')).processInfo
    .map((p) => Number(p.id))
    .filter(Number.isSafeInteger)
  const result = execFileSync(
    'powershell.exe',
    [
      '-NoProfile',
      '-NonInteractive',
      '-Command',
      '$sum=(Get-Process -Id ' +
        pids.join(',') +
        ' -ErrorAction SilentlyContinue | Measure-Object -Property PrivateMemorySize64 -Sum).Sum;[Math]::Round($sum/1MB,2)',
    ],
    { windowsHide: true },
  )
  return Number(result.toString().trim())
}
const context = await browser.newContext({
  viewport: { width: 1440, height: 940 },
  locale: 'zh-CN',
  timezoneId: 'Asia/Shanghai',
  offline: true,
})
// No browser permission prompt and no real OS notifications, even after a demo reset.
await context.addInitScript(() => {
  window.__notices = []
  class FakeNotification {
    static permission =
      sessionStorage.getItem('sentinel-demo:browser-notifications') === 'true' ? 'granted' : 'default'
    static async requestPermission() {
      this.permission = 'granted'
      return this.permission
    }
    constructor(title, options) {
      window.__notices.push({ title, ...options })
    }
    close() {
      this.onclose?.()
    }
  }
  Object.defineProperty(window, 'Notification', { value: FakeNotification })
})
const baseline = await context.newPage()
const pause = (t) => new Promise((resolve) => setTimeout(resolve, t))
const frame = () =>
  page.evaluate(
    () => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(() => resolve()))),
  )
await pause(450)
const base = await memory()
const page = await context.newPage()
const loc = (s) => page.locator(s).first()
const btn = (name) => page.getByRole('button', { name, exact: true }).first()
const click = async (s) => {
  await loc(s).click()
  await frame()
}
const nav = async (i) => {
  if (page.viewportSize().width <= 550) await click('.top .icon-btn')
  const labels = [
    '',
    '运行看板',
    '异常管理',
    '执行记录',
    '运行统计',
    '计划超时建议',
    '巡检设置',
    '系统监控',
    '机器人状态',
  ]
  await click('nav button[aria-label="' + labels[i] + '"]')
}
const shot = async (name) => {
  if (process.env.CAPTURE) await page.screenshot({ path: 'dist/' + name + '.png', animations: 'disabled' })
}
page.setDefaultTimeout(3400)
page.on('pageerror', (e) => {
  issues.push(e.message)
  console.log('ERROR', e.message)
})
page.on('console', (m) => {
  if (m.type() === 'error') {
    console.log(m.text().slice(0, 260))
    issues.push(m.text().slice(0, 120))
  }
})
page.on('request', (r) => {
  if (r.url() !== url && !r.url().startsWith('data:') && !r.url().startsWith('blob:null/'))
    issues.push('unexpected network request')
})
try {
  await pause(450)
  const before = base
  await page.goto(url)
  await frame()
  console.log('Browser', browser.version(), 'blank MiB', before, 'dashboard MiB', await memory())
  await shot('dashboard')
  verify((await page.locator('.metric').count()) === 4, '4 KPI')
  for (const [n, title] of [
    [2, 'errors'],
    [3, 'runs'],
    [4, 'stats'],
    [5, 'plans'],
    [6, 'config'],
    [7, 'health'],
    [8, 'robots'],
  ]) {
    await nav(n)
    await shot(title)
  }
  await nav(1)
  const text = (s) => loc(s).innerText()
  const testPerf = async (selector, search, group) => {
    const result = await page.evaluate(
      async ({ selector, search }) => {
        const target = document.querySelector(selector)
        const run = async (v) => {
          const t = performance.now()
          Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(target, v)
          target.dispatchEvent(new Event('input', { bubbles: true }))
          await new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(() => resolve())))
          return performance.now() - t
        }
        const a = [],
          b = []
        for (let i = 0; i < 13; i++) {
          const f = await run(search),
            c = await run('')
          if (i >= 3) {
            a.push(f)
            b.push(c)
          }
        }
        const summarize = (t) => {
          t.sort((a, b) => a - b)
          return { medianMs: +((t[4] + t[5]) / 2).toFixed(1), maxMs: +t[9].toFixed(1) }
        }
        return { filter: summarize(a), clear: summarize(b) }
      },
      { selector, search },
    )
    console.log(group, result)
  }
  if (process.env.FOOTPRINT) {
    const used = []
    for (const i of [1, 2, 3, 4, 5, 6, 7, 8, 1]) {
      await nav(i)
      await pause(700)
      used.push(await memory())
    }
    await page.close()
    await pause(2500)
    console.log('private samples MiB', JSON.stringify({ before, used, closed: await memory() }))
    verify(issues.length === 0, 'no errors')
  } else {
    async function checkControls(area) {
      const errors = await page
        .locator(area)
        .locator('input:is([type=checkbox],[type=radio]):not([role=switch])')
        .evaluateAll((nodes) => {
          const visible = nodes.filter((n) => n.getClientRects().length)
          return (
            !visible.length ||
            visible.some((node) => {
              const rect = node.getBoundingClientRect()
              return rect.width < 13 || rect.width > 21 || rect.height !== rect.width
            })
          )
        })
      verify(!errors, area + ' checkbox/radio controls keep compact square dimensions')
    }
    const slot16 = loc('.ov-slot[data-slot="32"]')
    const countSel = (s) => page.locator(s).count()
    verify(
      (await countSel('.ov-slot')) === 336 &&
        (await countSel('.ov-row')) === 7 &&
        (await page
          .locator('.ov-row')
          .evaluateAll((rows) => rows.every((row) => row.querySelectorAll('.ov-slot').length === 48))),
      '7 heatmap rows of 48 half-hours',
    )
    verify(
      (await countSel('.ov-slot[data-kind="future"]')) === 15 &&
        (await slot16.getAttribute('data-count')) === '4' &&
        (await slot16.innerText()) === '4' &&
        (await text('.ov-row strong')) === '16',
      'today has 16 failures, 4 at 16:00 and 15 future slots',
    )
    await slot16.hover()
    verify(
      (await countSel('.ov-hit')) === 7 && (await text('.ov-hit')).includes('天猫超市'),
      'hover shows real task names',
    )
    await slot16.focus()
    await page.keyboard.press('ArrowDown')
    verify(
      (await countSel('.ov-row:nth-of-type(2) .ov-slot[data-slot="32"]:focus')) === 1 &&
        (await countSel('.ov-hit[data-active="true"]')) === 1,
      'arrow key follows the same slot to another date',
    )
    await page.keyboard.press('ArrowUp')
    await shot('trend')
    await click('.ov-day')
    await slot16.hover()
    verify(
      (await countSel('.ov-hit')) === 6 && !(await text('.ov-tooltip')).includes('天猫超市'),
      'hide date and tasks',
    )
    await btn('只看今天').click()
    await slot16.focus()
    await page.keyboard.press('ArrowRight')
    verify((await text('.ov-tooltip')).includes('未到时间'), 'future half-hour not zero')
    await btn('查看近 7 天').click()
    await slot16.click()
    verify((await text('.ov-detail')).includes('天猫超市'), 'half-hour dialog')
    await click('.ov-drill')
    verify(
      (await text('h1')) === '执行记录' &&
        (await text('.result b')) === '4' &&
        (await text('.vlist')).includes('天猫超市'),
      'today 16:00 drill',
    )
    verify(
      (await text('.th')).includes('异常时间') &&
        (await text('.vlist [data-execution="YD-65086"]')).includes('16:05:36'),
      'cross-slot failure at 16:05 despite trigger at 15:56',
    )
    await loc('select[title=异常日期]').selectOption('今天')
    await frame()
    verify((await text('.result b')) === '16', 'changing date clears slot')
    await nav(1)
    await btn('统计口径').click()
    await loc('.ov-scope[open]').waitFor()
    verify(
      await page.locator('.ov-scope .dialogtext label').evaluateAll((rows) => {
        if (rows.length !== 2) return false
        const boxes = rows.map((row) => row.querySelector('input[type="checkbox"]').getBoundingClientRect())
        return (
          boxes[0].left === boxes[1].left &&
          rows.every((row, i) => {
            const label = row.querySelector('span').getBoundingClientRect()
            const box = boxes[i]
            return (
              box.width === 17 &&
              box.height === box.width &&
              box.right < label.left &&
              label.right <= row.getBoundingClientRect().right &&
              row.scrollWidth <= row.clientWidth
            )
          })
        )
      }),
      'scope checkboxes align on the left without stretching or overlapping labels',
    )
    for (const name of ['剔除循环任务', '剔除高级任务']) await page.getByLabel(name, { exact: true }).check()
    await btn('应用口径').click()
    await frame()
    verify(
      (await text('.metric.red b')) === '12' &&
        (await text('.ring strong')) === '12' &&
        (await text('.metric.blue b')) === '243',
      'dashboard scope',
    )
    await click('.metric.red')
    verify(
      (await text('.result b')) === '12' && (await countSel('.scope-chip')) === 2,
      'scope retained on drill',
    )
    await nav(1)
    await btn('统计口径').click()
    await btn('恢复默认').click()
    await btn('应用口径').click()
    await frame()
    verify((await text('.metric.red b')) === '16', 'restore scope')
    await nav(2)
    await btn('显示列').click()
    await loc('.popup input').uncheck()
    await btn('完成').click()
    verify(!(await text('.th')).includes('触发时间'), 'hidden column')
    await btn('显示列').click()
    await btn('恢复默认').click()
    await btn('完成').click()
    await loc('select[title=触发日期]').selectOption('全部日期')
    await btn('全部异常').click()
    await frame()
    verify((await text('.result b')) === '300', '300 errors')
    await testPerf('.filters input[type=search]', '天猫', '300 errors')
    await click('.vlist .row-tools .solve-btn')
    verify((await text('.vlist .badge')) === '已解决', 'mark and retain')
    await nav(5)
    await page.keyboard.press('Control+z')
    await nav(2)
    verify((await text('.vlist .badge')) === '已解决', 'scoped Ctrl Z')
    await page.keyboard.press('Control+z')
    await frame()
    verify((await text('.vlist .badge')) === '待处理', 'undo')
    await page.keyboard.press('Control+y')
    await frame()
    verify((await text('.vlist .badge')) === '已解决', 'redo')
    await page.keyboard.press('Control+z')
    await click('.vlist .name')
    await click('.diagnosis .link')
    verify((await text('.diagnosis')).includes('处理建议'), 'AI sample')
    await shot('detail')
    await click('.screenlink')
    verify((await page.locator('dialog[open]').count()) === 2, 'zoom')
    await page.keyboard.press('Escape')
    await frame()
    verify((await page.locator('dialog[open]').count()) === 1, 'zoom dismissal keeps drawer')
    await btn('模拟重试').click()
    await btn('确认模拟重试').click()
    verify((await text('.drawer-body')).includes('受理'), 'retry acknowledgement')
    await click('button[title=放入回收站]')
    await btn('确认移入').click()
    await btn('回收站').click()
    await frame()
    verify((await text('.result b')) === '1', 'recycle')
    await click('.vlist .row-tools .restore-btn')
    verify((await text('.result b')) === '0', 'restore')
    await nav(3)
    verify((await text('.result b')).replaceAll(',', '') === '10000', '10k runs')
    verify((await page.locator('.vlist .tr').count()) < 40, 'bounded list')
    const fps = await page.evaluate(async () => {
      let prev = performance.now(),
        arr = []
      const el = document.querySelector('.vlist')
      for (let i = 0; i < 65; i++) {
        el.scrollTop += 150
        await new Promise((resolve) => requestAnimationFrame(resolve))
        const t = performance.now()
        if (i >= 5) arr.push(t - prev)
        prev = t
      }
      return Math.round(60000 / arr.reduce((a, b) => a + b))
    })
    console.log('scroll animation frames/s', fps)
    await loc('.vlist').evaluate((e) => (e.scrollTop = e.scrollHeight))
    await frame()
    verify(!!(await page.locator('.vlist [data-execution="YD-55100"]').count()), 'last row')
    await testPerf('.filters input[type=search]', '天猫', '10k runs')
    await loc('select[title=运行状态]').selectOption('异常')
    verify((await text('.result b')) === '300', 'state filter')
    await nav(5)
    await testPerf('.pl-tools input', '天猫', '189 plans')
    await click('.pl-grid [title="查看模拟建议理由"]')
    verify((await text('.pl-dialog h2')).includes('AI 复核'), 'plan AI rationale first')
    await btn('样本明细').click()
    verify(await loc('.pl-samples').isVisible(), 'jump plan samples')
    await btn('编辑拟写值').click()
    verify(await loc('.pl-dialog input').isVisible(), 'quick edit plan')
    await page.keyboard.press('Escape')
    await frame()
    const check = page.locator('.pl-grid input[type=checkbox]')
    await check.first().uncheck()
    await click('.pl-plan button')
    verify((await text('.pl .primary')).includes('(1)'), 'adopt one')
    await click('.pl-plan button')
    verify((await text('.pl .primary')).includes('(0)'), 'undo one')
    await click('.pl-plan button')
    await loc('.pl-tools select').selectOption('2')
    verify((await text('.pl .primary')).includes('(0)'), 'hidden excluded')
    await loc('.pl-tools select').selectOption('1')
    await click('.pl .primary')
    verify(
      (await text('.pl-diff')).includes('最大执行') && !(await text('.pl-diff')).includes('最大等待'),
      'execution-only preview',
    )
    await btn('确认模拟写入').click()
    await btn('写入批次').click()
    await btn('查看与撤回').click()
    await checkControls('.pl-dialog')
    await loc('.pl-dialog input[type=checkbox]').check()
    await btn('确认模拟撤回').click()
    verify((await text('.pl-grid:not(.pl-head)')).includes('20 分钟'), 'rollback original')
    await click('.pl-tabs button:nth-child(2)')
    verify((await page.locator('.pl-grid input:checked').count()) === 0, 'disabled defaults')
    await click('.pl-tabs button:nth-child(3)')
    verify((await page.locator('.pl-list button,.pl-list input').count()) === 0, 'advanced readonly')
    await click('.pl-tabs button:first-child')
    await loc('.pl-tools select').selectOption('1')
    await loc('.pl-tools input').fill('天猫 · 店铺经营日报 / 旗舰店')
    await frame()
    verify((await text('.pl-flow button')).includes('1 项'), 'one-field generation scope')
    await click('.pl-flow button')
    verify(await loc('.pl-plan button').isDisabled(), 'no adoption during simulation')
    await click('.pl-flow button')
    await nav(4)
    await btn('周度').click()
    verify(await loc('input[type=week]').isVisible(), 'week picker')
    await btn('月度').click()
    await btn('全部 RPA').click()
    await loc('.st-pop input[type=text],.st-pop input[placeholder]').fill('天猫')
    await checkControls('.st-list')
    await loc('.st-list input').check()
    await loc('.st-pop input[placeholder]').fill('京东')
    await loc('.st-list input').check()
    await click('.st-pop .primary')
    verify((await text('.st-tools')).includes('已选 2'), 'multi RPA')
    await btn('统计口径').click()
    await checkControls('.st-pop')
    await loc('.st-pop input').check()
    await click('.st-pop .primary')
    await nav(1)
    await nav(4)
    verify((await text('.heading p')).includes('排除循环'), 'rule retained')
    for (const selector of ['.st-rank button', '.st-plot button:enabled', '.st-grid button:enabled']) {
      await click(selector)
      verify(await loc('.st-modal').isVisible(), 'details ' + selector)
      if (selector === '.st-rank button') {
        await click('.st-task')
        verify(await loc('.drawer').isVisible(), 'statistics task deep link')
        await page.keyboard.press('Escape')
        await frame()
        verify(await loc('.st-modal').isVisible(), 'statistic context preserved')
      }
      await page.keyboard.press('Escape')
    }
    await nav(6)
    await page.getByLabel('开始时间').fill('21:00')
    verify(await btn('保存设置').isDisabled(), 'cross day blocked')
    await page.getByLabel('开始时间').fill('09:00')
    await page.getByLabel('巡检频率').fill('15')
    await nav(2)
    await nav(6)
    verify((await page.getByLabel('巡检频率').inputValue()) === '15', 'unsaved draft retained')
    await btn('保存设置').click()
    await frame()
    verify((await text('.cfg-summary')).includes('15 分钟'), 'save')
    await btn('暂停巡检').click()
    await btn('继续巡检').click()
    await pause(2800)
    await click('button[title=深色模式]')
    await nav(1)
    await shot('night')
    await click('button[title=浅色模式]')
    await page.reload()
    await frame()
    await nav(6)
    verify((await page.getByLabel('巡检频率').inputValue()) === '15', 'session reload')
    await nav(5)
    await btn('写入批次').click()
    verify((await text('.pl-dialog')).includes('批次 #1'), 'ledger on reload')
    await page.keyboard.press('Escape')
    await frame()
    await click('.demo')
    await btn('重置演示数据').click()
    await Promise.all([page.waitForEvent('load'), btn('确认重置').click()])
    await nav(6)
    verify((await page.getByLabel('巡检频率').inputValue()) === '10', 'reset demo')
    await page.setViewportSize({ width: 1475, height: 724 })
    await nav(1)
    const field = (label) => page.getByLabel(label, { exact: true }).first()
    const closePopup = async () => {
      await page.keyboard.press('Escape')
      await frame()
    }
    {
      verify(
        (await countSel('.top .avatar svg')) === 1 &&
          !(await countSel('.top .avatar img')) &&
          (await loc('.top .avatar').getAttribute('title')).includes('尚未获取'),
        'default user has no invented identity',
      )
      await click('.top .avatar')
      verify(
        (await text('.fs-account')).includes('未获取显示名') &&
          (await text('.fs-panel .fs-status')) === '未连接本机服务' &&
          (await text('.fs-info')).includes('离线预览') &&
          (await btn('检测飞书连接').isDisabled()),
        'offline Feishu account and disabled real checks',
      )
      const getMonth = () => loc('.fs-nav b').getAttribute('data-month')
      const month = await getMonth()
      const [year, index] = month.split('-').map(Number)
      verify(
        (await text('.fs-example')) === '示例排班' &&
          (await countSel('.fs-day')) === new Date(Date.UTC(year, index, 0)).getUTCDate() &&
          (await countSel('.fs-day[aria-current=date]')) === 1 &&
          (await countSel('.fs-day[data-state="上班"]')) > 0 &&
          (await countSel('.fs-day[data-state="休息"]')) > 0,
        'example calendar has all days, shifts, breaks and today',
      )
      await btn('下个月').click()
      verify(
        (await getMonth()) === new Date(Date.UTC(year, index, 1)).toISOString().slice(0, 7) &&
          !(await countSel('.fs-day[aria-current=date]')),
        'calendar next month',
      )
      await btn('本月').click()
      verify((await getMonth()) === month && (await btn('本月').isDisabled()), 'back to current month')
      await btn('巡检计划').click()
      await btn('查看排班日历').click()
      verify(await loc('.fs-calendar').isVisible(), 'schedule links to Feishu calendar')
      await nav(1)
    }
    verify((await text('.focuslist h2')).includes('重试中的异常'), 'retries on dashboard')
    verify((await text('.focuslist .num')) === '2', 'two active retries')
    verify(
      await loc('.pulsebox button').evaluate((e) => e.getBoundingClientRect().bottom <= innerHeight),
      'sidebar fits current viewport',
    )
    const notices = (tag) =>
      page.evaluate((tag) => window.__notices.filter((item) => item.tag === 'sentinel-' + tag), tag)
    verify(
      await page.evaluate(() => window.Notification.name === 'FakeNotification' && !window.__notices.length),
      'only simulated system notifications allowed',
    )
    await click('.top .notice')
    await btn('开启系统通知').click()
    await btn('发送测试通知').click()
    const [trial] = await notices('test')
    verify(
      trial?.title === '每日_天猫超市_销售数据记录' &&
        trial.body.includes('AI 自动重试 · 未发起') &&
        trial.body.includes('页面元素定位超时'),
      'system notification test includes only task, summary and actual AI retry state',
    )
    await closePopup()
    await btn('立即巡检').click()
    await loc('.alert-card').waitFor()
    const [failure] = await notices('failure')
    verify(
      failure?.title === '每日_天猫超市_销售数据记录' &&
        failure.body.includes('AI 自动重试 · 未发起') &&
        failure.body.includes('页面元素定位超时') &&
        failure.body.includes('导出明细') &&
        failure.body.split('\n').length === 2 &&
        !/bot1|已遮盖|另有|每日_/.test(failure.body),
      'alert pairs the task name with the error and AI status only',
    )
    const card = await text('.alert-card')
    verify(
      card.includes('每日_天猫超市_销售数据记录') &&
        card.includes('页面元素定位超时') &&
        card.includes('导出明细') &&
        card.includes('AI 自动重试 · 未发起') &&
        !card.includes('已遮盖'),
      'task name and cause in alert',
    )
    verify((await page.locator('.alert-card .alert-line').count()) === 2, 'multiple tasks grouped')
    await shot('notification')
    await click('.alert-card .alert-line')
    verify(
      (await text('.detail-name')).includes('天猫超市') &&
        (await loc('.drawer-body').evaluate((el) => el.scrollTop > 90)),
      'notification deep link',
    )
    verify(
      (await text('.pinned-task')).includes('bot1') &&
        (await loc('.pinned-task').evaluate((e) => e.getBoundingClientRect().top >= 0)),
      'name and robot pinned on deep link',
    )
    await closePopup()
    await btn('立即巡检').click()
    await pause(850)
    verify(
      !(await loc('.alert-card').isVisible()) && (await text('.toast')).includes('没有新增'),
      'dedupe by id',
    )
    verify((await notices('failure')).length === 1, 'system notification deduplicated')
    await click('.top .notice')
    await shot('inbox')
    await click('.alert-entry .actions button')
    verify(await btn('确认模拟重试').isVisible(), 'inbox retry requires confirmation')
    await btn('取消').click()
    await btn('全部已读').click()
    verify(!(await loc('.top .notice b').count()), 'acknowledged')
    await btn('预览提醒').click()
    await click('.alert-card .icon-btn')
    await click('.focuslist .splitline button')
    verify(
      (await loc('select[title="处理状态"]').inputValue()) === '重试中' && (await text('.result b')) === '2',
      'retry navigation scope',
    )
    await nav(2)
    verify(
      (await text('.vlist .name')).includes('bot1') && !(await text('.vlist .name')).includes('YD-'),
      'robot subtitle',
    )
    verify(
      await loc('.vlist .summary-cell').evaluate((e) => e.clientWidth > e.closest('.tr').clientWidth * 0.29),
      'wider summary',
    )
    verify((await text('.vlist .badge')) === '待处理', 'reading does not resolve')
    await shot('inline')
    for (const [selector, part] of [
      ['.problem', 'summary'],
      ['[title="定位异常截图"]', 'screen'],
      ['[title="定位 AI 诊断与建议"]', 'diagnosis'],
    ]) {
      await click('.vlist ' + selector)
      await pause(180)
      verify(
        await loc('[data-part="' + part + '"]').evaluate((e) => {
          const r = e.getBoundingClientRect(),
            panel = e.closest('.drawer-body').getBoundingClientRect()
          return document.activeElement === e && r.top >= panel.top - 1 && r.bottom <= panel.bottom + 1
        }),
        'direct jump ' + part,
      )
      await closePopup()
    }
    const pick = loc('.vlist .badge')
    verify(
      !(await countSel('.vlist select')) && (await loc('.vlist .row-tools').locator('.op').count()) === 3,
      'no picker, all three visible',
    )
    await click('.vlist .ignore-btn')
    verify(
      (await pick.innerText()) === '无需处理' && !(await loc('dialog[open]').isVisible()),
      'inline ignore',
    )
    await click('.vlist .ignore-btn')
    verify((await pick.innerText()) === '待处理', 'ignore toggle')
    await click('.vlist .solve-btn')
    verify(
      (await pick.innerText()) === '已解决' && (await loc('.vlist .muted-row').isVisible()),
      'inline resolve',
    )
    await click('.vlist .solve-btn')
    await click('.vlist .row-tools .row-retry')
    await btn('取消').click()
    verify(
      (await pick.innerText()) === '待处理' && !(await loc('.vlist .row-tools .row-retry').isDisabled()),
      'retry canceled',
    )
    await click('.vlist .row-tools .row-retry')
    await btn('确认模拟重试').click()
    verify(
      (await loc('.vlist .row-tools .row-retry').isDisabled()) && (await pick.innerText()) === '待处理',
      'retry pending blocked',
    )
    await nav(1)
    verify(
      (await text('.focuslist .num')) === '3' && (await text('.compact .badge')) === '等待调度',
      'inline retry shared',
    )
    await btn('模拟回读').click()
    verify((await text('.compact .badge')) === '运行中', 'progress to running')
    await btn('模拟回读').click()
    verify((await text('.focuslist .num')) === '2', 'confirmed removes from active retries')
    await nav(2)
    verify((await pick.innerText()) === '已解决', 'success confirms resolution')
    await nav(6)
    await btn('循环任务').click()
    await btn('只看已选').click()
    const ten = field('10min_交易数据检查'),
      twenty = field('20min_聚水潭_订单同步')
    verify(
      (await ten.isChecked()) &&
        (await twenty.isChecked()) &&
        (await ten.isEnabled()) &&
        (await twenty.isEnabled()),
      'prefix tasks editable',
    )
    await shot('loops')
    await ten.click()
    verify((await ten.count()) === 0, 'only selected list hides deselected task')
    await btn('显示全部').click()
    verify(!(await ten.isChecked()), 'list still includes cancelled prefix')
    await btn('保存设置').click()
    await page.reload()
    await nav(2)
    await loc('.filters input[type=search]').fill('10min_')
    await click('.vlist .name')
    verify((await text('.drawer-body')).includes('普通任务'), 'unchecked overrides prefix across reload')
    await closePopup()
    await nav(6)
    await btn('循环任务').click()
    verify(!(await ten.isChecked()) && (await twenty.isChecked()), 'prefix retained')
    await ten.check()
    await btn('保存设置').click()
    await btn('重试保护').click()
    verify(
      (await page.locator('.cfg-tags button').count()) === 6 &&
        (await page.locator('.cfg-names input:checked:disabled').count()) >= 2,
      'old defaults',
    )
    const protect = field('每日_天猫超市_销售数据记录')
    await protect.check()
    await field('风险关键词').fill('天猫,天猫')
    await btn('添加关键词').click()
    verify(
      (await protect.isDisabled()) &&
        (await protect.isChecked()) &&
        (await page.locator('.cfg-tags button').count()) === 7,
      'keyword match and dedupe',
    )
    await checkControls('.cfg-names')
    await shot('protection')
    await btn('移除关键词 天猫').click()
    verify((await protect.isChecked()) && (await protect.isEnabled()), 'manual protected survives')
    await btn('保存设置').click()
    await btn('AI 分析').click()
    await loc('.cfg-row select').selectOption('OpenAI 兼容 API')
    const urlField = field('Base URL')
    await urlField.fill('https://example.invalid/v1?key=invalid_demo_only')
    verify(await btn('保存设置').isDisabled(), 'credential-like URL blocked')
    await urlField.fill('https://example.invalid/v1')
    await field('模型名称').fill('example-1')
    await btn('测试连接').click()
    verify(await loc('.cfg-invalid').isVisible(), 'missing key warning')
    await btn('填入演示凭据').click()
    verify((await field('API Key').getAttribute('type')) === 'password', 'masked AI key')
    await btn('测试连接').click()
    verify((await text('.cfg-pass')).includes('离线模拟'), 'AI local check')
    await shot('ai')
    await btn('保存设置').click()
    verify((await field('API Key').inputValue()) === '', 'AI key cleared')
    await btn('影刀连接').click()
    const source = (v) => loc('.cfg-sources input[value="' + v + '"]')
    await source('key').check()
    verify((await text('.cfg-warn')).includes('计划超时建议不可用'), 'key restrictions')
    await btn('填入演示凭据').click()
    await btn('测试连接').click()
    verify(
      (await field('Access Key ID').getAttribute('type')) === 'password' &&
        (await field('Access Key Secret').getAttribute('type')) === 'password' &&
        (await loc('.cfg-pass').isVisible()),
      'masked key pair, local check',
    )
    await btn('保存设置').click()
    verify(
      (await field('Access Key Secret').inputValue()) === '' &&
        (await page.evaluate(
          () =>
            !/(demo-only|demo-id|invalid_demo_only)/.test(
              JSON.stringify(sessionStorage) + JSON.stringify(localStorage),
            ),
        )),
      'no stored keys',
    )
    await nav(5)
    verify((await loc('.plan-blocked').isVisible()) && !(await loc('.pl-list').count()), 'plans gated on key')
    await btn('影刀连接设置').click()
    await source('fallback').check()
    await checkControls('.cfg-sources')
    await shot('connection')
    await btn('保存设置').click()
    await nav(7)
    verify(
      (await page.locator('.health-kpi').count()) === 3 && (await page.locator('.health-row').count()) === 7,
      'resources and service status',
    )
    await btn('配置模型').click()
    verify(await field('Base URL').isVisible(), 'direct AI config')
    await nav(7)
    await btn('查看提醒').click()
    verify(await loc('.alert-center').isVisible(), 'direct notification inbox')
    await closePopup()
    await btn('模拟插件断开').click()
    verify((await text('.health-components')).includes('已切换备用'), 'fallback enabled')
    await nav(1)
    verify(await btn('立即巡检').isEnabled(), 'fallback basic inspection')
    await nav(5)
    verify((await text('.plan-blocked')).includes('备用 API Key'), 'plans blocked on fallback')
    await btn('恢复插件').click()
    verify(await loc('.pl-list').isVisible(), 'restore plugin restores plans')
    await nav(7)
    await btn('影刀连接设置').click()
    await source('plugin').check()
    await btn('保存设置').click()
    await nav(7)
    await btn('模拟插件断开').click()
    await nav(1)
    verify(await btn('立即巡检').isDisabled(), 'no fallback w/o explicit option')
    await btn('恢复插件').click()
    await btn('暂停巡检').click()
    await nav(7)
    await btn('模拟后端断线').click()
    verify(
      (await text('.health-warning')).includes('过期') && !(await loc('.health-kpi svg[role=img]').count()),
      'stale data suppressed',
    )
    await shot('offline')
    await click('.pulsebox .restart-btn')
    verify(await loc('.pulsebox .restart-btn').isDisabled(), 'no duplicate restart')
    await btn('继续巡检').waitFor()
    verify(await loc('.health-kpi svg[role=img]').isVisible(), 'restart restores status and respects pause')
    await btn('继续巡检').click()
    await pause(2800)
    {
      const { readFileSync } = await import('node:fs')
      const { fileURLToPath } = await import('node:url')
      const sourceDir = new URL('../../browser/yingdao-plan-read/', import.meta.url)
      const { name, version } = JSON.parse(readFileSync(new URL('manifest.json', sourceDir), 'utf8'))
      await nav(6)
      const landing = field('启动页面')
      verify((await landing.locator('option').count()) === 8, 'all landing pages')
      await landing.selectOption('机器人状态')
      await btn('保存设置').click()
      const fresh = await context.newPage()
      try {
        await fresh.goto(url)
        await fresh
          .locator('nav [aria-current=page][aria-label="机器人状态"]')
          .waitFor({ state: 'attached', timeout: 3500 })
        verify((await fresh.locator('main h1').innerText()) === '机器人状态', 'landing in fresh tab')
      } finally {
        await fresh.close()
      }
      await landing.selectOption('运行看板')
      await btn('保存设置').click()
      await btn('影刀连接').click()
      const outcome = loc('.cfg-plugin-result')
      verify(
        (await text('.cfg-plugin-heading')).includes(version) &&
          (await outcome.innerText()).includes('未检查'),
        'bundled and unchecked',
      )
      verify(
        !(await text('.cfg-panel')).includes('EgoLite') &&
          (await text('.cfg-panel')).includes('配套浏览器插件'),
        'plugin not browser-specific',
      )
      for (const [v, status] of [
        [version, 'match'],
        ['65535.0.0', 'new'],
        ['0.1.12', 'old'],
        [version.split('.').concat('0', '0', '0').slice(0, 4).join('.'), 'match'],
        ['1.5..0', 'error'],
        ['00.1', 'error'],
        ['65536.1', 'error'],
      ]) {
        await field('本地插件版本').fill(v)
        await btn('检查版本').click()
        verify((await outcome.getAttribute('data-state')) === status, 'manual compare ' + v)
      }
      for (const [data, expected] of [
        [JSON.stringify({ name, version }), '与随附版本一致'],
        [JSON.stringify({ name: 'other', version }), '名称不匹配'],
        ['{', '无法读取'],
        [JSON.stringify({ name, version: '0.1.12' }), '低于随附版本'],
      ]) {
        await loc('.cfg-plugin input[type=file]').setInputFiles({
          name: 'manifest.json',
          mimeType: 'application/json',
          buffer: Buffer.from(data),
        })
        await page.locator('.cfg-plugin-result', { hasText: expected }).waitFor()
        verify((await outcome.innerText()).includes(expected), 'local file ' + expected)
      }
      verify(
        await page.evaluate(() => !JSON.stringify([sessionStorage, localStorage]).includes('0.1.12')),
        'version not stored',
      )
      await loc('.toast').waitFor({ state: 'hidden' })
      await shot('plugin')
      const [download] = await Promise.all([page.waitForEvent('download'), btn('下载配套插件').click()])
      const filename = 'sentinel-browser-' + version + '.zip'
      verify(download.suggestedFilename() === filename, 'plugin download filename')
      const downloaded = await download.path()
      verify(
        readFileSync(downloaded).equals(readFileSync(new URL('../dist/' + filename, import.meta.url))),
        'download matches build',
      )
      const checkZip = `import pathlib,sys,zipfile
root=pathlib.Path(sys.argv[2]); names=['manifest.json','background.js','manager.js','reader.js','popup.html','popup.js']
with zipfile.ZipFile(sys.argv[1]) as z:
    assert sorted(z.namelist())==sorted(names) and z.testzip() is None
    assert all(z.read(f)==(root/f).read_bytes() for f in names)
print('ok')`
      verify(
        execFileSync(
          process.env.PYTHON || 'python',
          ['-I', '-c', checkZip, downloaded, fileURLToPath(sourceDir)],
          { encoding: 'utf8', windowsHide: true },
        ).trim() === 'ok',
        'exact six files only',
      )
      await download.delete()
    }
    {
      const flipBot = (name) => click('.robot-row[data-robot="' + name + '"] button')
      const botLog = () => page.locator('.robot-log > div > span').allTextContents()
      await nav(8)
      verify((await countSel('.robot-row')) === 6, 'all robots')
      await checkControls('.robot-row')
      await shot('robots')
      await field('admin 上线提醒').uncheck()
      await field('admin 掉线提醒').uncheck()
      await flipBot('admin')
      await flipBot('admin')
      verify((await botLog()).length === 0, 'daily flags suppress selected events')
      await flipBot('bot1')
      verify((await botLog())[0] === 'bot1 已掉线', 'offline event')
      verify(
        (await notices('robot')).at(-1)?.body.includes('bot1 已掉线'),
        'robot alert reaches mock system notification',
      )
      verify(!(await field('bot6 检测名单').isChecked()), 'bot6 outside daily checks')
      await btn('跳到 17:00').click()
      verify((await botLog())[0] === '17:00 下班未上线 · bot1、bot6', 'combined evening alert')
      await shot('evening')
      await page.reload()
      await nav(8)
      verify((await botLog()).length === 2 && (await btn('跳到 17:00').isDisabled()), 'slot dedupe on reload')
      await flipBot('bot1')
      verify((await botLog())[0] === 'bot1 已上线', 'online event')
      await btn('+10 分钟').click()
      verify((await botLog())[0] === '17:10 下班未上线 · bot6', 'online robot excluded')
      await field('bot6 下班未上线提醒').uncheck()
      await btn('+10 分钟').click()
      verify((await botLog()).length === 4, 'evening unsubscribe stops alerts')
      await field('bot6 下班未上线提醒').check()
      await btn('跳到次日').click()
      await btn('+10 分钟').click()
      verify((await botLog()).length === 4, 'no reminders after midnight')
      await btn('跳到 17:00').click()
      verify((await botLog())[0] === '17:00 下班未上线 · bot6', 'new daily window')
      await click('.top .notice')
      await click('.alert-center .views button:nth-child(2)')
      verify(
        (await text('.alert-robots')).includes('bot1、bot6') &&
          (await countSel('.alert-robots .logitem')) === 5,
        'robot alerts in bell',
      )
      await closePopup()
      await nav(7)
      await btn('模拟后端断线').click()
      await nav(8)
      verify(
        (await loc('.robot-row button').isDisabled()) && (await text('.robot-summary')).includes('待核实'),
        'lost connection is unknown',
      )
      await btn('+10 分钟').click()
      await click('.pulsebox .restart-btn')
      await btn('暂停巡检').waitFor()
      verify((await botLog()).length === 5, 'no false alerts on reconnect')
      await btn('跳到 18:00').click()
      const urgent = '18:00 下班未上线 · bot6 · 飞书电话 + 短信加急（对象为本人，模拟未发送）'
      verify(
        (await botLog()).length === 6 &&
          (await botLog())[0] === urgent &&
          (await btn('跳到 18:00').isDisabled()) &&
          (await text('.robot-check')).includes('今日检查已结束'),
        'one simulated escalation at the last slot',
      )
      await btn('+10 分钟').click()
      verify((await botLog()).length === 6, 'no reminders past 18:00')
      await click('.top .notice')
      await btn('关闭系统通知').click()
      await closePopup()
      const previous = (await notices('robot')).length
      await btn('跳到次日').click()
      await btn('跳到 17:00').click()
      for (let i = 0; i < 6; i++) await btn('+10 分钟').click()
      const log = await botLog()
      verify(
        log.length === 13 &&
          log[0] === urgent &&
          log
            .slice(1, 7)
            .reverse()
            .every((msg, i) => msg === '17:' + i + '0 下班未上线 · bot6'),
        'all seven evening slots exactly once',
      )
      verify((await notices('robot')).length === previous, 'notification switch suppresses OS alerts only')
      if (await loc('.robot-pop .icon-btn').isVisible()) await click('.robot-pop .icon-btn')
    }
    {
      await nav(3)
      const run = (id, part) => loc('.records [data-execution="' + id + '"] ' + part)
      const running = 'YD-65099',
        failed = 'YD-65095'
      verify(
        (await run(running, '.stop').isEnabled()) &&
          (await run(running, '.again').isDisabled()) &&
          (await run(running, '.row-retry').isDisabled()),
        'stop only active',
      )
      verify(
        (await run(failed, '.stop').isDisabled()) &&
          (await run(failed, '.again').isEnabled()) &&
          (await run(failed, '.row-retry').isEnabled()),
        'failure offers two choices',
      )
      await run(running, '.stop').click()
      await btn('取消').click()
      verify((await run(running, '.badge').innerText()) === '运行中', 'cancel keeps original')
      await run(running, '.stop').click()
      await btn('确认模拟停止').click()
      verify(
        (await run(running, '.badge').innerText()) === '停止中' && (await run(running, '.stop').isDisabled()),
        'no duplicate stop',
      )
      await page.reload()
      await nav(3)
      await page
        .locator('.records [data-execution="' + running + '"] .badge', { hasText: '已停止' })
        .waitFor()
      verify(await run(running, '.again').isEnabled(), 'stop settled on reload')
      await run(failed, '.again').click()
      verify((await text('dialog[open]')).includes('新执行 ID'), 'explicitly independent')
      await btn('确认模拟再次执行').click()
      verify(
        (await run('DEMO-1', '.badge').innerText()) === '等待调度' &&
          (await run(failed, '.again').isDisabled()) &&
          (await run(failed, '.row-retry').isDisabled()),
        'new queued execution and double actions blocked',
      )
      await nav(2)
      verify(
        (await loc('.vlist [data-execution="' + failed + '"] .badge').innerText()) === '待处理',
        'repeat leaves incident open',
      )
      await nav(3)
      await run('DEMO-1', '.stop').click()
      await btn('确认模拟停止').click()
      await page.locator('.records [data-execution="DEMO-1"] .badge', { hasText: '已停止' }).waitFor()
      verify((await run(failed, '.badge').innerText()) === '异常', 'original unchanged')
      await run(failed, '.row-retry').click()
      await btn('确认模拟重试').click()
      verify(
        (await run(failed, '.again').isDisabled()) &&
          (await text('.result b')).replaceAll(',', '') === '10001',
        'retry blocks new run and does not duplicate',
      )
      await nav(1)
      verify((await text('.focuslist .num')) === '3', 'records retry joins dashboard')
    }
    await click('.demo')
    await btn('重置演示数据').click()
    await Promise.all([page.waitForEvent('load'), btn('确认重置').click()])
    {
      await nav(3)
      const run = (id, part) => loc('.records [data-execution="' + id + '"] ' + part)
      const schedule = (id) => run(id, '.row-schedule').click()
      const row = (kind, state) => loc('.schedule-item[data-kind="' + kind + '"][data-state="' + state + '"]')
      const add = async (kind) => {
        verify(
          (await countSel('.schedule-risk, .schedule-create input[type=checkbox]')) === 0 &&
            (await loc('.schedule-submit').isEnabled()),
          kind + ' valid action ready without extra consent',
        )
        await click('.schedule-submit')
        await row(kind, 'waiting').waitFor()
      }
      const assertLinked = async (mode) => {
        const time = field('执行时间'),
          date = field('执行日期'),
          delay = field('延迟分钟')
        const current = (await text('.schedule-content > small')).match(/\d{4}-\d\d-\d\d \d\d:\d\d/)[0]
        const minutes = async () =>
          (Date.parse((await date.inputValue()) + 'T' + (await time.inputValue()) + 'Z') -
            Date.parse(current.replace(' ', 'T') + 'Z')) /
          60000
        await delay.fill('1445')
        verify((await minutes()) === 1445, mode + ' minutes reflected in date and time across midnight')
        await time.fill('09:17')
        verify(
          Number(await delay.inputValue()) === (await minutes()) && (await minutes()) > 0,
          mode + ' time reflected in minutes',
        )
        await btn('指定日期').click()
        const future = new Date(Date.parse(current.slice(0, 10) + 'T00:00Z') + 3 * 86400000)
        await date.fill(future.toISOString().slice(0, 10))
        verify(
          Number(await delay.inputValue()) === (await minutes()),
          mode + ' custom date reflected in minutes',
        )
      }
      const total = async () => (await text('.result b')).replaceAll(',', '')
      const failed = 'YD-65095',
        running = 'YD-65094',
        finished = 'YD-65091'
      verify(await run('YD-65096', '.row-schedule').isDisabled(), 'queued run cannot be scheduled')
      await page.setViewportSize({ width: 1154, height: 724 })
      await schedule(failed)
      verify(
        (await text('.schedule-kinds button:nth-child(2)[aria-pressed=true]')) === '空闲后重试',
        'idle retry is selected in the middle of scheduled actions',
      )
      await btn('定时重试').click()
      await assertLinked('retry')
      await field('延迟分钟').fill('15')
      const selectedTime = await field('执行时间').inputValue()
      await btn('定时再次执行').click()
      verify((await field('执行时间').inputValue()) === selectedTime, 'switching actions keeps time')
      await btn('定时重试').click()
      await shot('schedule-retry')
      await add('retry')
      await closePopup()
      verify(await run(failed, '.again').isDisabled(), 'timed retry reserves original')
      await page.reload()
      await nav(3)
      await click('.schedule-open')
      await row('retry', 'waiting').waitFor()
      await btn('快进至触发').click()
      await row('retry', 'done').waitFor()
      verify(
        (await row('retry', 'done').innerText()).includes('原异常重试 · ' + failed),
        'scheduled retry targets original while machine busy',
      )
      await closePopup()
      verify(
        (await run(failed, '.row-retry').innerText()) === '重试中' && (await total()) === '10000',
        'scheduled retry never creates another execution',
      )
      await click('.demo')
      await btn('重置演示数据').click()
      await Promise.all([page.waitForEvent('load'), btn('确认重置').click()])
      await nav(3)
      await schedule(failed)
      await btn('定时重试').click()
      await add('retry')
      await closePopup()
      await nav(2)
      await click('.vlist [data-execution="' + failed + '"] .solve-btn')
      await nav(3)
      await click('.schedule-open')
      verify(
        (await row('retry', 'skipped').innerText()).includes('已处理或已恢复'),
        'marking a scheduled exception as solved prevents the retry',
      )
      await closePopup()
      await nav(2)
      await click('.vlist [data-execution="' + failed + '"] .solve-btn')
      await nav(3)
      await schedule(failed)
      await btn('定时重试').click()
      await add('retry')
      await closePopup()
      await nav(7)
      await btn('模拟后端断线').click()
      await nav(3)
      await click('.schedule-open')
      await btn('快进至触发').click()
      // The clock update schedules a second render after the due-time checks.
      await row('retry', 'waiting').waitFor({ state: 'detached' })
      verify(
        (await row('retry', 'skipped').filter({ hasText: '连接不可用或机器人离线，未补发' }).count()) === 1,
        'missed scheduled retry is skipped offline',
      )
      await closePopup()
      await click('.pulsebox .restart-btn')
      await btn('暂停巡检').waitFor()
      verify(
        (await run(failed, '.row-retry').isEnabled()) && (await total()) === '10000',
        'restoring the connection does not resend a skipped retry',
      )
      await schedule(failed)
      const queue = await text('.schedule-machine')
      verify(
        queue.includes('运行中 1') &&
          queue.includes('停止中 1') &&
          (await text('.schedule-kinds [aria-pressed=true]')) === '空闲后重试',
        'failed task defaults to idle retry with queue details',
      )
      await add('idle')
      await closePopup()
      verify(
        (await run(failed, '.row-retry').isDisabled()) &&
          (await run(failed, '.again').isDisabled()) &&
          (await run(failed, '.row-schedule').innerText()) === '已安排',
        'scheduled retry reserves the original row',
      )
      await page.reload()
      await nav(3)
      await click('.schedule-open')
      verify(await row('idle', 'waiting').isVisible(), 'waiting condition survives reload')
      await btn('模拟空闲').click()
      await row('idle', 'done').waitFor()
      verify((await row('idle', 'done').innerText()).includes('原异常重试'), 'idle retry accepted once')
      await closePopup()
      verify(
        (await run(failed, '.row-retry').innerText()) === '重试中' && (await total()) === '10000',
        'idle retry reuses the original run',
      )
      await schedule(running)
      await assertLinked('stop')
      await field('延迟分钟').fill('0')
      verify(
        (await text('.schedule-error')).includes('整数分钟') && (await loc('.schedule-submit').isDisabled()),
        'zero minute delay rejected',
      )
      await field('延迟分钟').fill('5')
      await shot('schedule-stop')
      await add('stop')
      await btn('快进至触发').click()
      await row('stop', 'done').waitFor()
      verify(
        (await row('stop', 'done').innerText()).includes('请求停止原执行'),
        'delayed stop targets original',
      )
      await closePopup()
      await page
        .locator('.records [data-execution="' + running + '"] .badge', { hasText: '已停止' })
        .waitFor()
      await schedule(finished)
      await assertLinked('again')
      await btn('今天').click()
      await field('执行时间').fill('00:00')
      verify(
        (await text('.schedule-error')).includes('晚于当前') && (await loc('.schedule-submit').isDisabled()),
        'past time rejected',
      )
      await btn('明天').click()
      await field('执行时间').fill('08:30')
      verify(Number(await field('延迟分钟').inputValue()) > 0, 'tomorrow at specific time')
      await add('again')
      await btn('撤销计划').click()
      verify(
        (await row('again', 'cancelled').isVisible()) &&
          !(await countSel('.schedule-item[data-state=waiting]')),
        'cancel releases scheduled repeat',
      )
      await closePopup()
      verify(
        (await total()) === '10000' && (await run(finished, '.again').isEnabled()),
        'cancellation leaves original untouched',
      )
      await schedule(finished)
      await add('again')
      await btn('快进至触发').click()
      await row('again', 'done').waitFor()
      verify(
        (await row('again', 'done').innerText()).includes('独立执行 DEMO-1') &&
          (await row('again', 'cancelled').isVisible()),
        'only active scheduled repeat created an independent execution',
      )
      await closePopup()
      verify(
        (await run('DEMO-1', '.badge').innerText()) === '等待调度' &&
          (await run(finished, '.badge').innerText()) === '完成' &&
          (await total()) === '10001',
        'scheduled repeat preserves completed source',
      )
      // Reset the queued repeat. The same source cannot be booked twice while it is pending.
      verify(await run(finished, '.row-schedule').isDisabled(), 'pending repeat prevents another booking')
      await click('.demo')
      await btn('重置演示数据').click()
      await Promise.all([page.waitForEvent('load'), btn('确认重置').click()])
      await nav(3)
      await schedule(failed)
      await btn('空闲后再次执行').click()
      verify(!(await countSel('.schedule-fields')), 'idle repeat does not require a date')
      await add('idle_again')
      await btn('模拟空闲').click()
      await row('idle_again', 'done').waitFor()
      verify(
        (await row('idle_again', 'done').innerText()).includes('独立执行 DEMO-1'),
        'idle repeat creates a new execution after the queue drains',
      )
      await closePopup()
      verify(
        (await total()) === '10001' && (await run(failed, '.badge').innerText()) === '异常',
        'idle repeat leaves failed original untouched',
      )
      await click('.demo')
      await btn('重置演示数据').click()
      await Promise.all([page.waitForEvent('load'), btn('确认重置').click()])
    }
    await nav(1)
    await page.mouse.move(0, 0)
    await shot('overview')
    for (const [width, height] of [
      [1154, 724],
      [1475, 724],
      [1120, 700],
      [1366, 768],
      [1480, 900],
      [1920, 1080],
      [768, 820],
      [390, 844],
    ]) {
      await page.setViewportSize({ width, height })
      for (const i of [1, 2, 3, 4, 5, 6, 7, 8]) {
        await nav(i)
        const diff = await page.evaluate(() =>
          Math.max(
            ...['main', '.desktop', '.shell'].map((s) => {
              let el = document.querySelector(s)
              return el.scrollWidth - el.clientWidth
            }),
          ),
        )
        if (diff > 2) console.log('overflow', width, i, diff)
        verify(diff <= 2, 'overflow ' + width + ' page ' + i)
        if (i === 1 && width === 1154) {
          verify(
            await loc('.ov-scroll').evaluate((el) => el.scrollWidth <= el.clientWidth + 1),
            'heatmap fits reported viewport',
          )
          await shot('overview-1154')
          await click('.ov-peak')
          verify((await text('.ov-detail')).includes('天猫超市'), 'peak opens matching half-hour details')
          await closePopup()
        }
        if ([2, 3].includes(i) && [1154, 1475, 390].includes(width)) {
          await btn('显示列').click()
          verify(
            await page.locator('.column-option').evaluateAll(
              (items) =>
                items.length === 4 &&
                items.every((l) => {
                  const box = l.querySelector('input').getBoundingClientRect(),
                    t = l.querySelector('span').getBoundingClientRect()
                  return (
                    box.width === 17 &&
                    box.height === 17 &&
                    t.left > box.right &&
                    t.height < 26 &&
                    t.right <= l.getBoundingClientRect().right &&
                    l.scrollWidth <= l.clientWidth
                  )
                }),
            ),
            'compact display columns ' + i + ' at ' + width,
          )
          if (width === 1154 && i === 3) await shot('columns')
          await loc('.column-option span').click()
          verify(!(await loc('.column-option input').isChecked()), 'click label toggles choice')
          await btn('恢复默认').click()
          await btn('完成').click()
          verify(
            await loc('.vlist').evaluate((e) => e.scrollWidth <= e.clientWidth + 1),
            'no nested horizontal scroll ' + width + ' ' + i,
          )
          if (width === 1154) await shot('list-' + i)
        }
        if ([1154, 1475].includes(width) && [1, 2, 3, 8].includes(i)) {
          verify(
            await loc('.pulsebox button').evaluate((e) => e.getBoundingClientRect().bottom <= innerHeight),
            'sidebar fits ' + i,
          )
          if (i === 2 || i === 3)
            verify(
              await loc('.table').evaluate(
                (e) =>
                  e.scrollWidth <= e.clientWidth + 1 &&
                  [...e.querySelectorAll('.vlist .row-tools')].every(
                    (el) => el.clientWidth + 1 >= el.scrollWidth,
                  ),
              ),
              'visible row buttons ' + i,
            )
          if (width === 1475) await shot('page-' + i)
        }
        if (i === 1 && width === 1120) await shot('small')
        if (i === 2 && width === 390) {
          await click('.vlist .problem')
          await pause(180)
          verify(
            await loc('.drawer').evaluate(
              (el) =>
                el.scrollWidth <= el.clientWidth + 1 &&
                el.querySelector('.detail-name').getBoundingClientRect().top > 0 &&
                el.querySelector('footer').getBoundingClientRect().bottom <= innerHeight + 1,
            ),
            'small pinned header and footer',
          )
          await closePopup()
        }
        if (i === 2 && width === 1475) {
          await click('.vlist .problem')
          await pause(180)
          await shot('target')
          await closePopup()
        }
      }
    }
    await page.keyboard.press('Control+k')
    await frame()
    verify(await loc('.popup').isVisible(), 'quick jump')
    await page.keyboard.press('Escape')
    console.log('after testing private MiB', await memory())
    await page.close()
    await pause(1200)
    console.log('after tab close MiB', await memory())
  }
  verify(!issues.length, issues.join('\n'))
  console.log('PASS', checks, 'checks')
} finally {
  await browser.close()
}
