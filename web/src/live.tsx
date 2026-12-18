import React, { useCallback, useEffect, useRef, useState } from 'react'
import { createRoot } from 'react-dom/client'
import {
  Activity,
  Bell,
  Bot,
  ChartNoAxesCombined,
  ChevronRight,
  CircleAlert,
  ClipboardList,
  LayoutGrid,
  Monitor,
  Moon,
  PanelLeft,
  Pause,
  Play,
  RefreshCw,
  Search,
  Settings2,
  Sun,
  Timer,
  UserRound,
  ArrowUpRight,
} from 'lucide-react'
import './style.css'
import './alerts.css'
import { pageNames, day, clock, type Scope, type Run } from './data'
import { postLocal as api, localConnected, useFeishu, focusJob } from './localClient'
import { Overview } from './Overview'
import LiveRobots from './LiveRobots'
import { LiveSettings } from './LiveSettings'
import { LiveStats } from './LiveStats'
import { RecordList, useQuery, Dialog, type Row, type Filter, type Shared, type Tools } from './LiveRecords'
import './live.css'

type Alert = { at: string; name: string; id: string; text: string }
type Status = {
  next: string
  last: string
  paused: boolean
  roster: boolean
  configured: boolean
  start: string
  end: string
  frequency: number
  job: string
  message: string
  problem: string
  actionProblem: string
  serial: number
  landing: string
  backend: string
  automatic: boolean
  memory: number | null
  cpu: number | null
  seconds: number
  events: Alert[]
}
type Snapshot = { rows: Row[]; pending: number; retries: Row[] }
type Plan = {
  name: string
  enabled: boolean
  field: string
  current: number | null
  samples: number
  formula: number | null
  ai: number | null
  note: string
  draft: string
  source: string
}
const nav = pageNames.map(
  (name, i) =>
    [
      name,
      [LayoutGrid, CircleAlert, ClipboardList, ChartNoAxesCombined, Timer, Settings2, Activity, Bot][i],
    ] as const,
)
const navOrder = [0, 1, 2, 6, 7, 3, 4, 5]
const group = (i: number) => (i < 3 || i >= 6 ? '运行中心' : i < 5 ? '分析与优化' : '系统')
const noScope: Scope = { excludeLoop: false, excludeAdvanced: false }
const stamp = (time: string) => {
  const at = Date.parse(time)
  return Number.isFinite(at) ? day(at).slice(5) + ' ' + clock(at).slice(0, 5) : ''
}

function Plans({ revision, openDesktop, refresh }: Shared) {
  const { data, pending, error } = useQuery<{ rows: Plan[] }>('plans', {}, revision)
  const [query, set] = useState(''),
    [enabled, toggle] = useState(true),
    [kind, choose] = useState('')
  const rows = (data?.rows || []).filter(
    (r) =>
      r.enabled === enabled &&
      (r.name + r.field).toLowerCase().includes(query.trim().toLowerCase()) &&
      (!kind || (kind === 'ready' ? r.formula || r.ai : !r.formula && !r.ai)),
  )
  const label = (n: number | null) => (n === 0 ? '不限制' : n ? n + ' 分钟' : '—')
  return (
    <div className="page">
      <div className="heading">
        <div>
          <h1>计划超时建议</h1>
          <p>本机复核草稿 · 在计划工具中连接插件、继续分析、修改和撤回</p>
        </div>
        <div className="actions">
          <button className="btn" title="重新读取已保存的建议" onClick={refresh}>
            <RefreshCw size={15} />
            刷新草稿
          </button>
          <button
            className="btn primary"
            title="打开本机计划工具，提交前需重新读取计划并确认预览"
            onClick={() => openDesktop('plans')}
          >
            打开计划工具 <ArrowUpRight size={16} />
          </button>
        </div>
      </div>
      <section className="card live-data">
        <div className="views">
          {['已启用普通计划', '已停用普通计划'].map((name, i) => (
            <button
              key={name}
              title={'仅展示' + name}
              aria-pressed={enabled === !i}
              onClick={() => toggle(!i)}
            >
              {name}
            </button>
          ))}
        </div>
        <div className="live-filters">
          <label className="finder">
            <Search size={15} />
            <input
              aria-label="搜索计划或应用"
              type="search"
              placeholder="搜索计划或应用"
              value={query}
              onChange={(e) => set(e.target.value)}
            />
          </label>
          <select title="筛选建议的完成情况" value={kind} onChange={(e) => choose(e.target.value)}>
            <option value="">全部结果</option>
            <option value="ready">已有建议</option>
            <option value="other">未生成或无法建议</option>
          </select>
          <small>{rows.length} 个字段</small>
        </div>
        <div className="live-scroll">
          <div className="live-grid live-head live-pl">
            <span>计划 / 应用字段</span>
            <span>当前</span>
            <span>样本</span>
            <span>公式</span>
            <span>AI 建议</span>
            <span>拟写值 / 来源</span>
            <span>核对结果</span>
          </div>
          {rows.map((r, i) => (
            <div className="live-grid live-entry live-pl" key={i}>
              <div className="live-name">
                <b title={r.name}>{r.name}</b>
                <small title={r.field}>{r.field}</small>
              </div>
              <span>{label(r.current)}</span>
              <span>{r.samples}</span>
              <span>{label(r.formula)}</span>
              <span>{label(r.ai)}</span>
              <span>
                {r.draft || '—'} {r.source}
              </span>
              <span title={r.note}>{r.note || '待核对'}</span>
            </div>
          ))}
          {!rows.length && (
            <div className="live-empty">
              {pending ? '读取中…' : error || '当前范围没有已保存的草稿。可打开计划工具读取计划。'}
            </div>
          )}
        </div>
      </section>
    </div>
  )
}

function Health({ state, restart, go }: { state: Status; restart: () => void; go: (n: number) => void }) {
  const rows = [
    ['影刀 OpenAPI', state.configured ? '凭据已配置，实际连接以巡检结果为准' : '需要配置 Access Key', 5],
    [
      '定时巡检',
      state.paused
        ? '已暂停'
        : state.job
          ? '正在处理'
          : state.start + ' – ' + state.end + ' · 每 ' + state.frequency + ' 分钟',
      5,
    ],
    ['排班日历', state.roster ? '按飞书排班执行' : '不检查排班', 5],
    [
      'AI 诊断',
      (state.backend === 'api' ? 'OpenAI 兼容 API' : '本地 CLI') +
        ' · 自动重试' +
        (state.automatic ? '已开启' : '已关闭'),
      5,
    ],
    ['定时操作', state.actionProblem || '由本机服务检查待触发的队列', 2],
    [
      '巡检结果',
      state.problem || state.message || (state.last ? '上次完成 ' + stamp(state.last) : '暂无巡检结果'),
      0,
    ],
  ] as const
  return (
    <div className="page">
      <div className="heading">
        <div>
          <h1>系统监控</h1>
          <p>本机服务进程实时采样 · 不含浏览器、模型或子进程</p>
        </div>
        <button className="btn" title="检查后台任务后重启本机服务" onClick={restart}>
          <RefreshCw size={15} />
          重启程序
        </button>
      </div>
      <div className="metrics">
        {[
          ['工作集内存', state.memory != null ? state.memory + ' MB' : '—'],
          ['CPU 占用', state.cpu != null ? state.cpu + '%' : '采样中'],
          ['运行时长', Math.floor(state.seconds / 60) + ' 分钟'],
          ['最近巡检', stamp(state.last) || '暂无记录'],
        ].map(([k, v]) => (
          <div className="card live-kpi" key={k}>
            <small>{k}</small>
            <h2>{v}</h2>
          </div>
        ))}
      </div>
      <section className="card live-health">
        <h2>组件与配置</h2>
        {rows.map(([k, v, n]) => (
          <button key={k} title={'前往' + pageNames[n]} onClick={() => go(n)}>
            <b>{k}</b>
            <span>{v}</span>
            <ChevronRight size={16} />
          </button>
        ))}
      </section>
    </div>
  )
}

function Console() {
  const [state, status] = useState<Status>(),
    [error, fail] = useState(''),
    [dark, theme] = useState(false),
    [small, collapse] = useState(false)
  const [page, select] = useState(0),
    [filter, setFilter] = useState<Filter>({}),
    [version, update] = useState(0),
    [scope, setScope] = useState<Scope>(noScope),
    [section, tab] = useState(''),
    [uiEpoch, reset] = useState(0)
  const [toast, tell] = useState(''),
    [modal, dialog] = useState(''),
    [search, seek] = useState(''),
    [alert, banner] = useState<Alert>(),
    [unread, count] = useState(0)
  const [sending, setSending] = useState(false)
  const main = useRef<HTMLElement>(null),
    prev = useRef<Status | undefined>(undefined),
    ticket = useRef(0),
    active = useRef(false)
  const feishu = useFeishu()
  const revision = version + (state?.serial || 0)
  const notify = useCallback((s: string) => tell(s), [])
  const go = useCallback((n: number, v: Filter = {}, settings = '') => {
    if (window.innerWidth <= 820) collapse(false)
    setFilter(v)
    select(n)
    dialog('')
    banner(undefined)
    tab(settings)
    reset((x) => x + 1)
    main.current?.scrollTo(0, 0)
  }, [])
  const poll = useCallback(async () => {
    const mine = ++ticket.current
    try {
      const s = await api<Status>('status')
      if (mine !== ticket.current) return
      if (!prev.current) {
        if (focusJob) go(1, { view: '全部异常', date: '全部日期', id: focusJob })
        else
          select(
            Math.max(
              0,
              pageNames.findIndex((n) => n === s.landing),
            ),
          )
        count(s.events.length)
      } else {
        const earlier = prev.current
        if (s.serial !== earlier.serial) notify(s.problem || s.message || '记录已刷新')
        if (s.events[0] && earlier.events[0]?.at !== s.events[0].at) {
          banner(s.events[0])
          count(s.events.length)
        }
        if (day(Date.now()) !== day(lastPoll.current)) update((v) => v + 1)
      }
      lastPoll.current = Date.now()
      prev.current = s
      status(s)
      fail('')
    } catch (e) {
      if (mine === ticket.current) fail((e as Error).message)
    }
  }, [go, notify])
  const lastPoll = useRef(Date.now())
  const refresh = useCallback(() => {
    update((v) => v + 1)
    void poll()
  }, [poll])
  useEffect(() => {
    if (!localConnected) return
    let timer: number,
      closed = false
    const loop = async () => {
      if (!document.hidden) await poll()
      if (!closed) timer = window.setTimeout(loop, prev.current?.job ? 2400 : 12000)
    }
    const visible = () => {
      if (!document.hidden) refresh()
    }
    void loop()
    document.addEventListener('visibilitychange', visible)
    return () => {
      closed = true
      clearTimeout(timer)
      document.removeEventListener('visibilitychange', visible)
    }
  }, [poll, refresh])
  useEffect(() => {
    if (toast) {
      const h = setTimeout(() => tell(''), 4300)
      return () => clearTimeout(h)
    }
  }, [toast])
  useEffect(() => {
    if (alert) {
      const h = setTimeout(() => banner(undefined), 10500)
      return () => clearTimeout(h)
    }
  }, [alert])
  useEffect(() => {
    const hot = (e: KeyboardEvent) => {
      if (e.ctrlKey && e.key.toLowerCase() === 'k' && !document.querySelector('dialog[open]')) {
        e.preventDefault()
        seek('')
        dialog('search')
      }
    }
    document.addEventListener('keydown', hot)
    return () => document.removeEventListener('keydown', hot)
  }, [])
  const home = useQuery<Snapshot>(state && page === 0 ? 'overview' : '', scope, revision)
  const request = async (route: string, body: Record<string, unknown> = {}) => {
    if (active.current) return
    active.current = true
    setSending(true)
    dialog('')
    try {
      await api(route, body)
      if (route === 'desktop') notify('正在打开本机工具')
      else if (route === 'restart') notify('已申请重启，完成后将重新打开控制台')
      else await poll()
    } catch (e) {
      notify((e as Error).message)
    } finally {
      active.current = false
      setSending(false)
    }
  }
  const openDesktop = (key: Tools) => void request('desktop', { key })
  const shared = { api, refresh, revision, notify, openDesktop }
  const paths = nav[page]
  const job = state?.job || ''
  const dataset = home.data
  const current = dataset?.pending || 0
  const now = lastPoll.current
  const openEvent = (event: Alert) => go(1, { id: event.id, date: '全部日期', view: '全部异常' })
  if (!localConnected || !state)
    return (
      <div className="shell live-boot">
        <section className="card">
          <h1>异常哨兵</h1>
          <p>
            {!localConnected || error
              ? '请从系统托盘打开控制台，或双击「启动新版巡检控制台.vbs」。'
              : '正在连接本机巡检服务…'}
          </p>
          {error && (
            <button className="btn" title="重试本机连接" onClick={refresh}>
              重新连接
            </button>
          )}
        </section>
      </div>
    )
  return (
    <div className={'shell live' + (dark ? ' dark' : '') + (small ? ' mini' : '')}>
      <aside>
        <div className="logo">
          <svg width="37" height="41" viewBox="0 0 40 44" fill="none">
            <path d="M20 2 37 8V20Q37 33 20 42Q3 33 3 20V8Z" fill="#427bff" />
            <path fill="#2c5ce7" d="M20 2V42Q37 33 37 20V8Z" />
            <path
              d="M8 21H14L18 13L22 28L26 21H32"
              stroke="white"
              strokeWidth="3.1"
              strokeLinecap="round"
              strokeLinejoin="round"
            />
          </svg>
          <div>
            <b>异常哨兵</b>
            <small>RPA SENTINEL</small>
          </div>
        </div>
        <nav>
          {navOrder.map((i) => {
            const [name, Icon] = nav[i]
            return (
              <React.Fragment key={name}>
                {[0, 3, 5].includes(i) && <div className="navlabel">{group(i)}</div>}
                <button
                  title={name}
                  aria-label={name}
                  aria-current={page === i ? 'page' : undefined}
                  onClick={() => go(i)}
                >
                  <Icon size={19} />
                  <span>{name}</span>
                  {i === 1 && !!current && <b title="今日未移入回收站的待处理异常">{current}</b>}
                </button>
              </React.Fragment>
            )
          })}
        </nav>

        <div className="lower">
          <div className="pulsebox">
            <div>
              <i className={state.paused || error ? 'off' : ''} />
              <strong>
                {error
                  ? '本机连接已断开'
                  : job === 'sync'
                    ? '同步中'
                    : job
                      ? '巡检进行中'
                      : state.paused
                        ? '巡检已暂停'
                        : state.configured
                          ? '自动巡检中'
                          : '等待配置影刀'}
              </strong>
            </div>
            <div>
              每 {state.frequency} 分钟 · {state.roster ? '按排班' : '每天'}
            </div>
            <div>
              下次巡检{' '}
              <b>
                {error
                  ? '—'
                  : state.next
                    ? (state.next.startsWith(day(Date.now())) ? '' : '次日 ') + state.next.slice(-5)
                    : '已暂停'}
              </b>
            </div>
            {error ? (
              <button title="重连本机服务。如程序已退出，请重新双击启动器" onClick={refresh}>
                重新连接
              </button>
            ) : (
              <button
                title="仅更改后台巡检，机器人监测和已预约操作独立运行"
                disabled={sending}
                onClick={() => request('pause', { paused: !state.paused })}
              >
                {state.paused ? <Play size={14} /> : <Pause size={14} />}
                {state.paused ? '继续巡检' : '暂停巡检'}
              </button>
            )}
          </div>
          <button className="sidefoot" title="查看本机服务资源和设备状态" onClick={() => go(6)}>
            <Monitor size={18} />
            <span>本机服务</span>
            <ChevronRight size={15} />
          </button>
        </div>
      </aside>
      <div className="desktop">
        <header className="top">
          <button className="icon-btn" title="展开或收起导航" onClick={() => collapse(!small)}>
            <PanelLeft size={18} />
          </button>
          <div className="crumb">
            <span>{group(page)}</span>
            <ChevronRight size={14} />
            <b>{paths[0]}</b>
          </div>
          <button
            className="quick"
            title="搜索功能或任务 Ctrl+K"
            onClick={() => {
              seek('')
              dialog('search')
            }}
          >
            <Search size={15} />
            <span>快速查找</span>
            <kbd>Ctrl K</kbd>
          </button>
          <button
            className="demo live-badge"
            title="正在使用本机真实记录，点击查看服务状态"
            onClick={() => go(6)}
          >
            <i />
            {error ? '已断开' : '本机正式版'}
          </button>
          <button className="icon-btn" title={dark ? '浅色模式' : '深色模式'} onClick={() => theme(!dark)}>
            {dark ? <Sun size={17} /> : <Moon size={17} />}
          </button>
          <button
            className="icon-btn notice"
            title="查看本次启动以来的异常提醒"
            onClick={() => {
              dialog('events')
              count(0)
              banner(undefined)
            }}
          >
            <Bell size={17} />
            {!!unread && <i />}
          </button>
          <button className="avatar" title="查看飞书连接与排班日历" onClick={() => go(5, {}, '飞书连接')}>
            {feishu.data?.avatar ? (
              <img src={feishu.data.avatar} alt={feishu.data.name} />
            ) : (
              feishu.data?.name?.slice(0, 1) || <UserRound size={16} />
            )}
          </button>
        </header>
        <main ref={main}>
          {error ? (
            <div className="connection-bar" role="alert">
              连接中断，现有数据可能已过期。
              <button className="btn" title="检查当前服务是否仍在运行" onClick={refresh}>
                重新连接
              </button>{' '}
              如服务已退出，请重新双击启动器。
            </div>
          ) : state.problem ? (
            <div className="connection-bar" role="alert">
              {state.problem}
            </div>
          ) : null}
          {page === 0 ? (
            dataset ? (
              <Overview
                scope={scope}
                setScope={setScope}
                live={{ now, last: stamp(state.last) }}
                runs={dataset.rows}
                errors={dataset.rows.filter(
                  (r) => r.hasIssue && r.time >= new Date(now).setHours(0, 0, 0, 0) && r.mark !== '回收站',
                )}
                mark={(r) => (r as Row).mark}
                activeRetries={dataset.retries}
                canRun={!error && state.configured}
                busy={!!job || sending}
                scanned={false}
                go={(n, v) => go(n, { ...v, scope })}
                scan={() => request('scan')}
                render={(rows: Run[]) => <RecordList {...shared} compact={rows as Row[]} />}
              />
            ) : (
              <div className="page">
                <h1>运行看板</h1>
                <p className="live-empty">{home.error || '正在核对本地执行记录…'}</p>
                {home.error && (
                  <button className="btn" onClick={refresh}>
                    重新读取
                  </button>
                )}
              </div>
            )
          ) : page === 1 || page === 2 ? (
            <RecordList
              {...shared}
              key={uiEpoch}
              initial={filter}
              runs={page === 2}
              job={job}
              sync={() => request('sync')}
            />
          ) : page === 7 ? (
            <LiveRobots />
          ) : page === 3 ? (
            <LiveStats {...shared} />
          ) : page === 5 ? (
            <LiveSettings {...shared} section={section} feishu={feishu} />
          ) : page === 4 ? (
            <Plans {...shared} />
          ) : (
            <Health state={state} restart={() => dialog('restart')} go={go} />
          )}
        </main>
      </div>
      {modal && (
        <Dialog
          title={modal === 'search' ? '快速查找' : modal === 'events' ? '异常提醒' : '重启本机服务'}
          close={() => dialog('')}
        >
          <div className="dialogtext">
            {modal === 'search' ? (
              <>
                <input
                  type="search"
                  title="按页面或任务名搜索"
                  autoFocus
                  placeholder="输入功能或任务名称"
                  value={search}
                  onChange={(e) => seek(e.target.value)}
                  onKeyDown={(e) => {
                    if (search && e.key === 'Enter') go(2, { search })
                  }}
                />
                {nav.map(
                  ([n, Icon], i) =>
                    n.includes(search) && (
                      <button className="hit" key={n} title={'打开' + n} onClick={() => go(i)}>
                        <Icon size={16} />
                        {n}
                      </button>
                    ),
                )}
                {search && (
                  <button className="hit" title="搜索所有执行记录" onClick={() => go(2, { search })}>
                    在全部记录中搜索 “{search}”
                  </button>
                )}
              </>
            ) : modal === 'events' ? (
              state.events.length ? (
                state.events.map((v) => (
                  <button
                    key={v.id + v.at}
                    title="打开对应异常"
                    className="live-event"
                    onClick={() => openEvent(v)}
                  >
                    <b>{v.name}</b>
                    <small>{v.text}</small>
                  </button>
                ))
              ) : (
                '本次启动以来暂无提醒。'
              )
            ) : (
              '重启后将打开新页面。请先保存当前编辑内容。'
            )}
          </div>
          {modal === 'restart' && (
            <footer className="actions">
              <button className="btn" onClick={() => dialog('')}>
                取消
              </button>
              <button
                className="btn primary"
                title="重启程序并保留已保存设置"
                onClick={() => request('restart', { confirm: true })}
              >
                确认重启
              </button>
            </footer>
          )}
        </Dialog>
      )}
      {alert && (
        <section className="card alert-card" role="alert">
          <button title="打开异常记录" className="live-event" onClick={() => openEvent(alert)}>
            <b>{alert.name}</b>
            <small>{alert.text}</small>
          </button>
        </section>
      )}
      {toast && (
        <div className="toast" role="status">
          {toast}
        </div>
      )}
    </div>
  )
}
createRoot(document.getElementById('root')!).render(<Console />)
