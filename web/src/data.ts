export const tasks = [
  '每日_天猫超市_销售数据记录',
  '每日_千牛_退货申请确认',
  '每周_拼多多_商品数据同步',
  '每日_生意参谋_店铺运营日报',
  '每日_京东自营_库存快照',
  '每日_阿里妈妈_推广明细导出',
  '每日_抖音商城_售后单核对',
  '每日_京准通_投放数据汇总',
  '每日_仓储_出库流水同步',
  '每日_运营_商品销售汇总',
  '每周_京东商城_商品价格巡查',
  '每日_天猫_物流异常跟进',
  '跨店订单合并 · API 调用',
  '每日_拼多多_退款明细',
  '每周_运营_商品排名监控',
  '10min_交易数据检查',
  '20min_聚水潭_订单同步',
  '每日0-8点-2h/次_千牛_售后退货申请确认',
  '多渠道库存同步 · API 调用',
  '每日_财务_结算单下载',
]
export const problems = [
  [
    '页面元素定位超时',
    '等待 30 秒后仍未找到「导出明细」按钮。',
    '页面加载较慢，或导出按钮的位置发生了变化。',
    '先确认报表已生成，再核对元素定位条件。把固定等待改成等待按钮可用。',
  ],
  [
    '登录状态失效',
    '登录页面再次出现，无法进入工作台。',
    '当前浏览器会话可能失效，继续重试仍会停在登录页。',
    '先恢复登录，再确认店铺和操作对象，避免重复提交。',
  ],
  [
    '数据校验未通过',
    '目标日期有 2 个子流程未返回数据。',
    '上游更新可能晚于任务启动时间。',
    '先核对数据日期与店铺范围，只补缺失的子流程。',
  ],
  [
    '文件下载超时',
    '导出文件未在 90 秒内完成下载。',
    '同一时段多个报表同时导出，下载队列较长。',
    '先检查下载目录，再判断是否要重新导出，防止重复入库。',
  ],
  [
    '业务系统响应异常',
    '获取商品列表时请求返回 503。',
    '服务暂时不可用，任务停在读取阶段。',
    '确认系统恢复可用，检查上一轮写入位置，再从断点继续。',
  ],
  [
    '工作表字段缺失',
    '未找到必需列「商品编码」。',
    '来源表格可能更新了标题或列顺序。',
    '按列名建立字段映射，并在写入前检查必需字段。',
  ],
]
export const states = ['完成', '异常', '运行中', '等待调度', '停止中', '已停止'] as const
export type Mark = '待处理' | '已解决' | '无需处理' | '回收站'
export type Run = {
  id: string
  name: string
  robot: string
  time: number
  state: (typeof states)[number]
  loop: boolean
  advanced: boolean
  recovered: boolean
  problem: number
  duration: number
  streak: number
}
export const pageNames = [
  '运行看板',
  '异常管理',
  '执行记录',
  '运行统计',
  '计划超时建议',
  '巡检设置',
  '系统监控',
  '机器人状态',
] as const
export type Scope = { excludeLoop: boolean; excludeAdvanced: boolean }
export const inScope = (r: Run, scope?: Scope) =>
  !(scope?.excludeLoop && r.loop) && !(scope?.excludeAdvanced && r.advanced)
export type Config = {
  startPage: string
  start: string
  end: string
  frequency: number
  roster: boolean
  threshold: number
  loops: string[]
  paused: boolean
  auto: boolean
  max: number
  backend: string
  connection: 'plugin' | 'key' | 'fallback'
  apiUrl: string
  apiModel: string
  keywordGuard: boolean
  keywords: string[]
  blocked: string[]
  model: string
  prompt: string
}
export const defaults: Config = {
  startPage: pageNames[0],
  start: '08:00',
  end: '17:30',
  frequency: 10,
  roster: true,
  threshold: 5,
  loops: tasks.filter((name) => /^(10|20)min_/.test(name) || name === tasks[17]),
  paused: false,
  auto: false,
  max: 2,
  backend: '本地 CLI',
  connection: 'plugin',
  apiUrl: 'https://api.example.invalid/v1',
  apiModel: 'demo-model',
  keywordGuard: true,
  keywords: ['订单', '采购', '付款', '支付', '库存写入', '补货'],
  blocked: [],
  model: 'gpt-5.6-luna',
  prompt: '',
}
// Old previews stored only manual inclusions. From this version an unchecked prefix stays unchecked.
export function restoreConfig(v: Partial<Config>): Config {
  const c = { ...defaults, ...v }
  if (!v.connection) c.loops = [...new Set([...tasks.filter((n) => /^(10|20)min_/.test(n)), ...c.loops])]
  return c
}
export function retryProtection(r: Run, c: Config) {
  const keyword =
    c.keywordGuard &&
    c.keywords.find((k) => k && [r.name, ...problems[r.problem].slice(0, 2)].some((v) => v.includes(k)))
  return [
    r.loop && '循环任务',
    c.blocked.includes(r.name) && '手动黑名单',
    keyword && '关键词「' + keyword + '」',
  ]
    .filter(Boolean)
    .join('、')
}
export type RetryPhase = '等待调度' | '运行中'
export type Retries = Record<string, RetryPhase>
export type Section = 'summary' | 'screen' | 'diagnosis' | 'info'
export type Service = 'online' | 'offline' | 'restarting'
export const pad = (n: number) => String(n).padStart(2, '0')
export const day = (t: number) => {
  let d = new Date(t)
  return d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate())
}
export const clock = (t: number) => {
  let d = new Date(t)
  return pad(d.getHours()) + ':' + pad(d.getMinutes()) + ':' + pad(d.getSeconds())
}
const start = new Date()
start.setHours(0, 0, 0, 0)
export const today = +start
export const demoTime = today + (16 * 60 + 20) * 60000
export const demoDate = new Intl.DateTimeFormat('zh-CN', {
  year: 'numeric',
  month: 'long',
  day: 'numeric',
  weekday: 'long',
}).format(start)
export const robots = ['bot1', 'admin', 'bot4', 'bot2', 'bot3', 'bot6']
export function makeRuns(): Run[] {
  let seed = 2709
  const rand = () => (seed = (seed * 16807) % 2147483647) / 2147483647
  const recent = [7, 5, 3, 5, 9, 8, 12, 23, 36, 28, 33, 45, 29, 24, 42, 35, 11]
  const times: number[] = []
  recent.forEach((n, i) => {
    for (let j = 0; j < n; j++)
      times.push(
        today + 3600000 * i + Math.floor(((j + 0.2 + rand() * 0.6) * (i === 16 ? 1200000 : 3600000)) / n),
      )
  })
  const n = times.length
  for (let i = n; i < 10000; i++) times.push(today - 1 - Math.floor(rand() * 89 * 86400000))
  times.sort((a, b) => b - a)
  const fail = [1, 4, 9, 13, 20, 29, 39, 55, 74, 98, 118, 132, 177, 192, 232, 288]
  const prior = new Set<number>()
  while (prior.size < 300 - fail.length) prior.add(n + Math.floor(rand() * (10000 - n)))
  return times.map((time, i): Run => {
    const idx = fail.indexOf(i),
      error = idx !== -1 || prior.has(i)
    const task = idx >= 0 ? (idx === 5 ? 15 : idx === 8 ? 12 : idx) : Math.floor(rand() * tasks.length)
    const state = error
      ? '异常'
      : [0, 2, 5].includes(i)
        ? '运行中'
        : i === 3 || i === 6
          ? '等待调度'
          : i === 7
            ? '停止中'
            : i === 45 || i === 263 || i % 271 === 109
              ? '已停止'
              : '完成'
    return {
      id: 'YD-' + (65099 - i),
      name: tasks[task],
      time,
      robot: robots[idx >= 0 ? idx % 6 : Math.floor(rand() * 6)],
      state,
      loop: task >= 15 && task <= 17,
      advanced: task === 12 || task === 18,
      problem: idx >= 0 ? idx % 6 : Math.floor(rand() * 6),
      duration:
        state === '等待调度'
          ? 0
          : Math.min(Math.floor((demoTime - time) / 1000), 23 + Math.floor(rand() * 625)),
      streak: idx === 5 ? 6 : 1 + Math.floor(rand() * (task >= 15 ? 7 : 2)),
      recovered: error && (idx >= 0 ? [3, 6, 7, 9, 10, 12, 15].includes(idx) : rand() < 0.79),
    }
  })
}
// The offline fixture has no queue delay for failed runs. A live feed must use
// the first failure timestamp recorded by the platform, never a retry's finish.
export const failureTime = (r: Run) => r.time + r.duration * 1000
export function halfHour(at: number) {
  const date = new Date(at)
  return date.getHours() * 2 + (date.getMinutes() >= 30 ? 1 : 0)
}
export const records = makeRuns()
// Two sample retries already in progress when the demonstration snapshot opens.
export const sampleRetries: Retries = { [records[9].id]: '运行中', [records[20].id]: '等待调度' }
export function initialMark(r: Run): Mark {
  return r.recovered
    ? '已解决'
    : r.state === '异常' &&
        (r.id === 'YD-64967' || r.id === 'YD-64867' || (r.time < today && Number(r.id.slice(3)) % 3 === 1))
      ? '无需处理'
      : '待处理'
}
export const storePrefix = 'sentinel-demo:'
// Only the non-sensitive landing page preference crosses browser sessions.
export function landingPage(): string {
  try {
    const v = localStorage.getItem(storePrefix + 'landing')
    if (v && pageNames.some((n) => n === v)) return v
  } catch {}
  return read<Partial<Config>>('config', {}).startPage ?? pageNames[0]
}
export function saveLanding(v: string | null): boolean {
  try {
    if (v === null) localStorage.removeItem(storePrefix + 'landing')
    else localStorage.setItem(storePrefix + 'landing', v)
    return true
  } catch {
    return false
  }
}
export function read<T>(key: string, d: T): T {
  try {
    return JSON.parse(sessionStorage.getItem(storePrefix + key) ?? 'null') ?? d
  } catch {
    return d
  }
}
export function remember(key: string, v: unknown) {
  try {
    sessionStorage.setItem(storePrefix + key, JSON.stringify(v))
  } catch {
    /* Private browsing can disable storage. */
  }
}
