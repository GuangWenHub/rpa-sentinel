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
} from 'lucide-react'
import './style.css'
import './alerts.css'
import { pageNames, day, clock, type Scope, type Run } from './data'
import { postLocal as api, localConnected, useFeishu, focusJob, focusPage } from './localClient'
import { LivePlans } from './LivePlans'
import { hydrate, pref, savePref, useLoading, type Bootstrap } from './viewCache'
import { Overview } from './Overview'
import LiveRobots from './LiveRobots'
import { ResourceHistory } from './ResourceHistory'
import { LiveSettings } from './LiveSettings'
import { LiveStats } from './LiveStats'
import { RecordList, useQuery, Dialog, type Row, type Filter } from './LiveRecords'
import './live.css'

declare const __SENTINEL_BUILD__: string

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
  scanSerial: number
  landing: string
  backend: string
  automatic: boolean
  sampleAt: number
  resourceProblem: string
  memory: number | null
  cpu: number | null
  seconds: number
  events: Alert[]
  connection: 'plugin' | 'fallback' | 'key'
  lastSource: string
  lastSourceAt?: number
  activeSource?: string
  plugin?: {
    state: 'unknown' | 'online' | 'offline' | 'unavailable'
    checking: boolean
    version?: string
    patrol?: boolean
    checkedAt?: string
  }
  local?: Bootstrap
  epoch?: number
}
type Snapshot = { rows: Row[]; pending: number; retries: Row[] }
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

const sourceLabels: Record<string, string> = {
  plugin: '插件',
  key: 'API',
  fallback: '备用 API',
  connecting: '连接插件中',
}
const modeLabels = { plugin: '仅插件', key: '仅 API', fallback: '插件优先，API 备用' }
function connectionInfo(state: Status, offline = false) {
  const plugin = state.plugin
  const online = !offline && plugin?.state === 'online'
  const text = offline
    ? '插件状态未知'
    : online
      ? plugin.patrol
        ? '插件已连接'
        : '插件已连 · 未授权'
      : plugin?.state === 'offline'
        ? '插件未连接'
        : plugin?.state === 'unavailable'
          ? '插件待核对'
          : plugin?.checking
            ? '插件检测中'
            : '插件待检测'
  const mode = modeLabels[state.connection] || '模式待确认'
  const current = !offline && sourceLabels[state.activeSource || '']
  const previous = sourceLabels[state.lastSource]
  const fallbackExpected =
    !offline &&
    state.connection === 'fallback' &&
    ((online && !plugin.patrol) || plugin?.state === 'offline' || plugin?.state === 'unavailable')
  const reading = current
    ? '本轮 ' + current
    : previous
      ? '上次 ' + previous
      : offline
        ? '暂无读数'
        : fallbackExpected
          ? state.configured
            ? '预计备用 API'
            : 'API 未配置'
          : state.connection === 'fallback'
            ? '插件优先'
            : mode
  const checked = !offline && plugin?.checkedAt ? stamp(plugin.checkedAt) : ''
  const last = previous
    ? previous + (state.lastSourceAt ? ' · ' + day(state.lastSourceAt) + ' ' + clock(state.lastSourceAt) : '')
    : '暂无成功读取'
  return {
    online,
    text,
    mode,
    current,
    reading,
    checked,
    last,
    tone: offline
      ? 'unknown'
      : online
        ? plugin.patrol
          ? 'ready'
          : 'limited'
        : plugin?.state === 'offline' || plugin?.state === 'unavailable'
          ? 'missing'
          : 'unknown',
  }
}

function LinkDetails({
  state,
  offline,
  poll,
  settings,
  close,
}: {
  state: Status
  offline: boolean
  poll: () => Promise<void>
  settings: () => void
  close: () => void
}) {
  const link = connectionInfo(state, offline)
  const [waiting, wait] = useState(false)
  const [failure, report] = useState('')
  const check = async () => {
    if (waiting) return
    wait(true)
    report('')
    try {
      await api('plugin-version')
    } catch (e) {
      report((e as Error).message)
    } finally {
      await poll()
      wait(false)
    }
  }
  return (
    <Dialog title="影刀连接状态" close={close}>
      <div className="dialogtext yd-detail">
        <dl>
          <div>
            <dt>配套插件</dt>
            <dd>
              {link.text}
              {link.online && ' · v' + state.plugin?.version}
            </dd>
          </div>
          <div>
            <dt>读取巡检历史</dt>
            <dd>{link.online ? (state.plugin?.patrol ? '已允许' : '未开启') : '待确认'}</dd>
          </div>
          <div>
            <dt>最近检测</dt>
            <dd>
              {offline
                ? '本机服务已断开'
                : waiting || state.plugin?.checking
                  ? '正在检测…'
                  : link.checked || '暂无结果'}
            </dd>
          </div>
          <div>
            <dt>巡检模式</dt>
            <dd>{link.mode}</dd>
          </div>
          <div>
            <dt>当前读取</dt>
            <dd>{offline ? '待确认' : link.current || (state.job ? '尚未确认来源' : '当前无巡检或同步')}</dd>
          </div>
          <div>
            <dt>上次成功读取</dt>
            <dd>{link.last}</dd>
          </div>
          <div>
            <dt>影刀 API</dt>
            <dd>{state.configured ? '已配置凭据' : '未配置凭据'}</dd>
          </div>
        </dl>
        {link.online && !state.plugin?.patrol && (
          <p>插件已连接。要通过插件读取记录，请在插件中勾选「允许读取巡检历史」。</p>
        )}
        <p>来源仅指巡检和异常同步。检测只核对插件版本和读取开关，影刀登录及 API 是否可用以实际读取为准。</p>
        {failure && <p role="alert">{failure}</p>}
      </div>
      <footer className="actions">
        <button
          className="btn"
          title="只检测配套插件，无需读取影刀业务数据"
          disabled={
            waiting ||
            offline ||
            (!!state.activeSource && ['plugin', 'connecting'].includes(state.activeSource))
          }
          onClick={check}
        >
          <RefreshCw size={14} />
          {waiting ? '检测中…' : '重新检测'}
        </button>
        <button className="btn primary" title="查看三种影刀连接方式" onClick={settings}>
          影刀连接设置
        </button>
      </footer>
    </Dialog>
  )
}

function Health({ state, restart, go }: { state: Status; restart: () => void; go: (n: number) => void }) {
  const rows = [
    [
      '巡检来源',
      { plugin: '插件实时连接', key: '仅使用影刀 API Key', fallback: '插件优先 · API Key 备用' }[
        state.connection
      ] || '待检测',
      5,
    ],
    ['配套插件', connectionInfo(state).text, 5],
    ['最近一次读取', connectionInfo(state).last, 5],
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
          <p title="当前页面构建时的源码版本，后台进程可能尚未重启">Web 构建 · {__SENTINEL_BUILD__}</p>
        </div>
        <button className="btn" title="检查后台任务后重启本机服务" onClick={restart}>
          <RefreshCw size={15} />
          重启程序
        </button>
      </div>
      <div className="metrics">
        {[
          ['工作集内存', state.memory != null ? state.memory + ' MiB' : '—'],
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
      <ResourceHistory stamp={state.sampleAt} problem={state.resourceProblem} />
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
  const progress = useLoading()
  const restore = useRef(feishu.restore)
  useEffect(() => {
    const error = () => tell('显示偏好未能保存到本机，请检查文件权限或磁盘空间。')
    window.addEventListener('sentinel-pref-failed', error)
    return () => window.removeEventListener('sentinel-pref-failed', error)
  }, [])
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
      const s = await api<Status>('status', {
        checkPlugin: !document.hidden,
        ...(!prev.current ? { includeViews: true } : {}),
      })
      if (mine !== ticket.current) return
      if (!prev.current) {
        hydrate(s.local, (name, value) => api('ui-pref', { name, value }))
        delete s.local
        restore.current()
        theme(pref('dark', false))
        collapse(window.innerWidth > 820 && pref('mini', false))
        setScope(pref('scope', noScope))
        if (focusJob) go(1, { view: '全部异常', date: '全部日期', id: focusJob })
        else if (focusPage) select({ plans: 4, settings: 5, stats: 3, monitor: 6, robots: 7 }[focusPage] ?? 0)
        else
          select(
            Math.max(
              0,
              pageNames.findIndex((n) => n === s.landing),
            ),
          )
        count(s.events.filter((v) => v.at > pref('lastRead', '')).length)
      } else {
        const earlier = prev.current
        if (s.epoch !== earlier.epoch) {
          const data = await api<Bootstrap>('bootstrap')
          if (mine !== ticket.current) return
          hydrate(data, (name, value) => api('ui-pref', { name, value }))
          restore.current()
        }
        if (s.scanSerial !== earlier.scanSerial) notify(s.problem || s.message || '记录已刷新')
        if (s.events[0] && earlier.events[0]?.at !== s.events[0].at) {
          banner(s.events[0])
          count(s.events.filter((v) => v.at > pref('lastRead', '')).length)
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
      if (!closed)
        timer = window.setTimeout(loop, prev.current?.job || prev.current?.plugin?.checking ? 2400 : 12000)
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
      if (route === 'restart') notify('已申请重启，完成后将重新打开控制台')
      else await poll()
    } catch (e) {
      notify((e as Error).message)
    } finally {
      active.current = false
      setSending(false)
    }
  }
  const shared = { api, refresh, revision, notify, openPlans: () => go(4) }
  const paths = nav[page]
  const job = state?.job || ''
  const dataset = home.data
  const canRead = state?.connection === 'plugin' || state?.connection === 'fallback' || !!state?.configured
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
  const link = connectionInfo(state, !!error)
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
                        : canRead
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
          <button
            className="icon-btn"
            title="展开或收起导航"
            onClick={() => {
              collapse(!small)
              if (window.innerWidth > 820) savePref('mini', !small)
            }}
          >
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
            className="yd-status"
            data-tone={link.tone}
            title={'影刀连接 · ' + link.mode + '。上次成功读取 ' + link.last + '。点击查看插件版本和连接详情'}
            aria-label={'影刀连接状态，' + link.text + '，' + link.reading}
            onClick={() => dialog('connection')}
          >
            <span>{link.text}</span>
            <span>{link.reading}</span>
          </button>
          <button
            className={'demo live-badge' + (error ? ' is-down' : '')}
            title="正在使用本机真实记录，点击查看服务状态"
            onClick={() => go(6)}
          >
            <i />
            {error ? '已断开' : '本机正式版'}
          </button>
          <button
            className="icon-btn"
            title={dark ? '浅色模式' : '深色模式'}
            onClick={() => {
              theme(!dark)
              savePref('dark', !dark)
            }}
          >
            {dark ? <Sun size={17} /> : <Moon size={17} />}
          </button>
          <button
            className="icon-btn notice"
            title="查看最近 100 条本机异常提醒"
            onClick={() => {
              dialog('events')
              if (state.events.length) savePref('lastRead', state.events[0].at)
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
          {progress && (
            <div
              className="view-progress"
              role="progressbar"
              aria-label="正在刷新页面数据"
              title="正在刷新，完成后更新页面"
            >
              <i />
            </div>
          )}
        </header>
        <main ref={main}>
          {page === 0 && home.error && dataset && (
            <div className="connection-bar" role="alert">
              运行看板刷新失败，保留上次数据 · {home.error}
            </div>
          )}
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
                setScope={(value) => {
                  setScope(value)
                  savePref('scope', value)
                }}
                live={{
                  now,
                  last: stamp(state.last),
                }}
                trend={{
                  days: pref('trendDays', [0, 1, 2, 3, 4, 5, 6]),
                  choose: (ids) => savePref('trendDays', ids),
                }}
                runs={dataset.rows}
                errors={dataset.rows.filter(
                  (r) => r.hasIssue && r.time >= new Date(now).setHours(0, 0, 0, 0) && r.mark !== '回收站',
                )}
                mark={(r) => (r as Row).mark}
                activeRetries={dataset.retries}
                canRun={!error && canRead}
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
              epoch={state.epoch ?? 0}
              initial={filter}
              runs={page === 2}
              job={job}
              sync={() => request('sync')}
            />
          ) : page === 7 ? (
            <LiveRobots />
          ) : page === 3 ? (
            <LiveStats {...shared} locate={(id) => go(2, { id, date: '全部日期' })} />
          ) : page === 5 ? (
            <LiveSettings {...shared} section={section} feishu={feishu} />
          ) : page === 4 ? (
            <LivePlans notify={notify} />
          ) : (
            <Health state={state} restart={() => dialog('restart')} go={go} />
          )}
        </main>
      </div>
      {modal === 'connection' && (
        <LinkDetails
          state={state}
          offline={!!error}
          poll={poll}
          close={() => dialog('')}
          settings={() => go(5, {}, '影刀连接')}
        />
      )}
      {modal && modal !== 'connection' && (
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
                    <small>
                      {stamp(v.at)} · {v.text}
                    </small>
                  </button>
                ))
              ) : (
                '暂无本机异常提醒。'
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
