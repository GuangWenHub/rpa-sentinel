import { useEffect, useState } from 'react'
import {
  AlertTriangle,
  Bell,
  Bot,
  CalendarDays,
  Cpu,
  Database,
  HardDrive,
  MemoryStick,
  Plug,
  PlugZap,
  Power,
  RefreshCw,
  Server,
  Settings2,
  Timer,
  Unplug,
  type LucideIcon,
} from 'lucide-react'
import { clock, type Config } from './data'
import './health.css'

type Props = {
  config: Config
  service: 'online' | 'offline' | 'restarting'
  disconnect: () => void
  restart: () => void
  pluginOnline: boolean
  togglePlugin: () => void
  settings: () => void
  configure: (tab: string) => void
  notices: () => void
}

const interval = 5000
const currentSample = () => Math.floor(Date.now() / interval)

// Deterministic samples for the offline preview. No process metrics or browser data are read.
function sample(index: number) {
  const wave = Math.sin(index / 4)
  const burst = Math.pow(Math.max(0, Math.cos(index / 2.9)), 6)
  const front = 110 + Math.round(3 * wave + 4 * burst)
  const back = 47 + Math.round(2 * Math.cos(index / 6) + 3 * burst)
  const read = Math.round(12 + 9 * wave + 41 * burst)
  const write = Math.round(9 + 6 * Math.sin(index / 2.2) + 120 * burst)
  const cpu = 0.9 + 0.32 * wave + 0.23 * Math.sin(index * 2) + 2.5 * burst
  return { cpu, front, back, memory: front + back, read, write, io: read + write }
}

function Trend({ values, unit, id }: { values: number[]; unit: string; id: string }) {
  const high = Math.max(...values)
  const low = Math.min(...values)
  const points = values.map((v, i) => i * 4 + ',' + (53 - (46 * (v - low)) / (high - low || 1))).join(' ')
  const format = (n: number) => n.toFixed(unit === '%' ? 1 : 0) + ' ' + unit
  return (
    <svg
      viewBox="0 0 240 60"
      preserveAspectRatio="none"
      role="img"
      aria-label={'近 5 分钟模拟趋势，最低 ' + format(low) + '，最高 ' + format(high)}
    >
      <title>
        近 5 分钟 · 最低 {format(low)} · 最高 {format(high)}
      </title>
      <defs>
        <linearGradient id={id} x1="0" x2="0" y1="0" y2="1">
          <stop offset="0" stopColor="currentColor" stopOpacity="0.21" />
          <stop offset="1" stopColor="currentColor" stopOpacity="0.01" />
        </linearGradient>
      </defs>
      <path d="M0 30 H240" stroke="var(--line)" strokeDasharray="3 4" />
      <polygon points={'0,60 ' + points + ' 240,60'} fill={'url(#' + id + ')'} />
      <polyline
        points={points}
        stroke="currentColor"
        strokeWidth="2"
        strokeLinejoin="round"
        vectorEffect="non-scaling-stroke"
        fill="none"
      />
    </svg>
  )
}

function ResourceCards({ online }: { online: boolean }) {
  const [index, setIndex] = useState(currentSample)
  useEffect(() => {
    if (!online) return
    const refresh = () => {
      if (!document.hidden) setIndex(currentSample())
    }
    refresh()
    const timer = window.setInterval(refresh, interval)
    document.addEventListener('visibilitychange', refresh)
    return () => {
      window.clearInterval(timer)
      document.removeEventListener('visibilitychange', refresh)
    }
  }, [online])
  const series = online ? Array.from({ length: 61 }, (_, i) => sample(index - 60 + i)) : []
  const v = series.at(-1)
  const cards = [
    {
      label: 'CPU 占用',
      icon: Cpu,
      tone: 'blue',
      field: 'cpu',
      unit: '%',
      value: v?.cpu.toFixed(1),
      note: '前端与后台合计 · 占整机算力',
    },
    {
      label: '私有内存',
      icon: MemoryStick,
      tone: 'green',
      field: 'memory',
      unit: 'MiB',
      value: v?.memory,
      note: v && '前端增量 ' + v.front + ' · 后台 ' + v.back + ' MiB',
    },
    {
      label: '磁盘读写',
      icon: HardDrive,
      tone: 'orange',
      field: 'io',
      unit: 'KiB/s',
      value: v?.io,
      note: v && '读取 ' + v.read + ' · 写入 ' + v.write + ' KiB/s',
    },
  ] as const
  return (
    <section aria-label="程序资源占用" className="health-metrics">
      {cards.map(({ label, icon: Icon, tone, field, unit, value, note }) => (
        <article key={field} className={'card health-kpi ' + (online ? tone : 'gray')}>
          <div>
            <Icon size={17} />
            {label}
          </div>
          <strong>
            {value ?? '—'} <small>{unit}</small>
          </strong>
          <small>{online ? note : '采样已中断'}</small>
          {online && <Trend values={series.map((row) => row[field])} id={'resource-' + field} unit={unit} />}
        </article>
      ))}
      {online && <small className="health-time">模拟更新于 {clock(index * interval)} · 每 5 秒刷新</small>}
    </section>
  )
}

type Component = [
  icon: LucideIcon,
  name: string,
  status: string,
  note: string,
  color?: 'blue' | 'gray' | 'red' | 'amber',
]

export default function Health({
  config,
  service,
  disconnect,
  restart,
  pluginOnline,
  togglePlugin,
  settings,
  configure,
  notices,
}: Props) {
  const online = service === 'online'
  const restarting = service === 'restarting'
  const key = config.connection === 'key'
  const fallback = config.connection === 'fallback'
  const lost = !key && !pluginOnline
  const unavailable = lost && !fallback
  const schedule = config.start + ' – ' + config.end + ' · 每 ' + config.frequency + ' 分钟'
  const components: Component[] = [
    [
      Server,
      '巡检后端',
      online ? '已连接' : restarting ? '重启中' : '连接中断',
      online ? '本地服务响应正常' : restarting ? '等待本地服务恢复' : '未收到后台心跳',
      online ? undefined : restarting ? 'amber' : 'red',
    ],
    key
      ? [Plug, '影刀连接', 'API Key', '仅使用 API Key，计划超时建议不可用', 'blue']
      : lost
        ? [
            Plug,
            '影刀连接',
            fallback ? '已切换备用' : '插件断开',
            fallback ? 'API Key 接替巡检，计划超时建议暂停' : '恢复插件后可继续读取影刀数据',
            fallback ? 'amber' : 'red',
          ]
        : [Plug, '影刀连接', '已连接', fallback ? '插件实时连接 · API Key 备用' : '插件实时连接'],
    [
      Timer,
      '定时巡检',
      config.paused ? '已暂停' : unavailable ? '等待连接' : '运行中',
      schedule,
      config.paused ? 'gray' : unavailable ? 'amber' : undefined,
    ],
    [
      CalendarDays,
      '排班日历',
      config.roster ? '已读取' : '未启用',
      config.roster ? '今日上班 · 每天核对一次' : '每天按巡检时段执行',
      config.roster ? undefined : 'gray',
    ],
    [
      Bot,
      'AI 分析',
      '待命',
      config.backend + (config.auto ? ' · 自动重试已开启' : ' · 自动重试已关闭'),
      'blue',
    ],
    [Database, '本地缓存', '正常', '运行记录与分析结果可读取'],
    [Bell, '异常通知', '已就绪', '可查看任务、异常和发生时间，仅在本页提醒'],
  ]

  return (
    <div className="page health">
      <div className="heading">
        <div>
          <h1>系统监控</h1>
          <p>哨兵进程资源 · 近 5 分钟模拟数据，未采集本机信息</p>
        </div>
        <div className="actions">
          {online ? (
            <button className="btn" title="模拟前端与巡检服务失联，不影响真实哨兵" onClick={disconnect}>
              <Power size={15} />
              模拟后端断线
            </button>
          ) : (
            <button
              className="btn primary"
              title="模拟重启后端并恢复采样，不改变巡检设置"
              disabled={restarting}
              onClick={restart}
            >
              <RefreshCw size={15} />
              {restarting ? '重启中…' : '重启后端'}
            </button>
          )}
          <button className="btn" title="在巡检设置中选择影刀连接方式" onClick={settings}>
            <Settings2 size={15} />
            影刀连接设置
          </button>
        </div>
      </div>
      {!online && (
        <div className="health-warning" role="status">
          <AlertTriangle size={18} />
          {restarting ? '后端重启中' : '后端连接中断'}，监控数据已过期。待服务恢复后重新采样。
        </div>
      )}
      <ResourceCards online={online} />
      <section className="card health-components" aria-label="组件状态">
        <div className="splitline">
          <h2>组件状态</h2>
          <span className={'badge ' + (!online || unavailable ? 'red' : lost ? 'amber' : 'green')}>
            <i />
            {!online ? '后台状态未知' : unavailable ? '影刀连接异常' : lost ? '备用连接生效' : '无连接异常'}
          </span>
        </div>
        {components.map(([Icon, name, status, note, tone], i) => {
          const stale = !online && i !== 0
          return (
            <div className="health-row" key={name}>
              <div className="health-name">
                <Icon size={17} />
                {name}
              </div>
              <span className={'badge ' + (stale ? 'gray' : (tone ?? 'green'))}>
                <i />
                {stale ? '待核实' : status}
              </span>
              <span className="health-note">{stale ? '后端恢复后核对' : note}</span>
              {(i === 2 || i === 4) && (
                <button
                  className="link"
                  title={'直接调整' + name + '设置'}
                  onClick={() => configure(i === 2 ? '巡检计划' : 'AI 分析')}
                >
                  {i === 2 ? '调整时段' : '配置模型'}
                </button>
              )}
              {i === 6 && (
                <button className="link" title="查看通知或预览提醒" onClick={notices}>
                  查看提醒
                </button>
              )}
              {i === 1 && key && (
                <button className="link" title="开启插件连接以使用计划超时建议" onClick={settings}>
                  配置连接
                </button>
              )}
              {i === 1 && !key && (
                <button
                  className="link"
                  title={pluginOnline ? '模拟插件断线，检查当前连接策略' : '恢复模拟插件，重新使用实时连接'}
                  disabled={!online}
                  onClick={togglePlugin}
                >
                  {pluginOnline ? <Unplug size={15} /> : <PlugZap size={15} />}
                  {pluginOnline ? '模拟插件断开' : '恢复插件'}
                </button>
              )}
            </div>
          )
        })}
      </section>
    </div>
  )
}
