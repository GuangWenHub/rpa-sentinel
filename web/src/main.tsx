import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { createRoot } from 'react-dom/client'
import {
  Bell,
  UserRound,
  Activity,
  Ban,
  Image as Photo,
  WifiOff,
  Box,
  ChartNoAxesCombined,
  Check,
  Columns3,
  ChevronRight,
  CircleAlert,
  CircleCheck,
  ClipboardList,
  Copy,
  Database,
  FileClock,
  Inbox,
  LayoutGrid,
  Monitor,
  Moon,
  PanelLeft,
  Pause,
  Play,
  RefreshCw,
  RotateCcw,
  Search,
  Settings2,
  ShieldCheck,
  Sparkles,
  Sun,
  Timer,
  Trash2,
  Undo2,
  X,
  ZoomIn,
  Undo,
  Redo,
  Bot,
  ClipboardCheck,
  ChartSpline,
} from 'lucide-react'
import { useVirtualizer } from '@tanstack/react-virtual'
import {
  type Run,
  type Mark,
  type Config,
  type Section,
  type Retries,
  type Service,
  type Scope,
  inScope,
  failureTime,
  halfHour,
  pageNames,
  landingPage,
  saveLanding,
  sampleRetries,
  restoreConfig,
  retryProtection,
  records,
  today,
  day,
  clock,
  pad,
  robots,
  states,
  problems,
  initialMark,
  defaults,
  read,
  remember,
  storePrefix,
} from './data'
import './style.css'
import ScheduledActions from './ScheduledActions'
import { useScheduled, useScheduleClock, type ScheduledModel } from './scheduledRules'
import { useSystemNotifications } from './SystemNotifications'
import Plans from './Plans'
import Stats from './Stats'
import Settings from './Settings'
import { localConnected, reopen, useFeishu } from './localClient'
import LiveRobots from './LiveRobots'
import { Overview } from './Overview'
import Health from './Health'
import Robots, { useRobots } from './Robots'
import { ExecutionActions, ExecutionPrompt, useExecutionActions, type ExecModel } from './ExecutionActions'
import { AlertCard, AlertCenter, useAlerts } from './Alerts'

const navIcons = [
  LayoutGrid,
  CircleAlert,
  ClipboardList,
  ChartNoAxesCombined,
  Timer,
  Settings2,
  Activity,
  Bot,
] as const
const nav = pageNames.map((name, i) => [name, navIcons[i]] as const)
const navOrder = [0, 1, 2, 6, 7, 3, 4, 5]
type Entry = { id: string; from: Mark; to: Mark }
type Filter = {
  search?: string
  state?: string
  view?: string
  date?: string
  exactDay?: string
  slot?: number
  scope?: Scope
  status?: string
  tab?: string
}
const dates = ['全部日期', '今天', '昨天', '近 7 天', '近 30 天']
const views = ['需关注', '全部异常', '回收站']
const duration = (r: Run) =>
  r.duration ? Math.floor(r.duration / 60) + ' 分 ' + (r.duration % 60) + ' 秒' : '—'
function Badge({ text }: { text: string }) {
  const color =
    (
      {
        已解决: 'green',
        无需处理: 'gray',
        完成: 'green',
        异常: 'red',
        待处理: 'amber',
        等待调度: 'amber',
        已停止: 'gray',
        停止中: 'amber',
        回收站: 'gray',
      } as Record<string, string>
    )[text] || 'blue'
  return (
    <span className={'badge ' + color}>
      <i />
      {text}
    </span>
  )
}
function Modal({
  title,
  close,
  children,
  drawer = false,
  heading,
}: {
  heading?: React.ReactNode
  title: string
  close: () => void
  children: React.ReactNode
  drawer?: boolean
}) {
  const ref = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    let el = ref.current!
    el.showModal()
    return () => el.close()
  }, [])
  return (
    <dialog
      ref={ref}
      aria-label={title}
      className={drawer ? 'popup drawer' : 'popup'}
      onCancel={(e) => {
        e.stopPropagation()
        close()
      }}
      onClick={(e) => {
        if (e.target === ref.current) close()
      }}
    >
      <section>
        <header>
          {heading ?? <h2>{title}</h2>}
          <button className="icon-btn" title="关闭" onClick={close}>
            <X size={19} />
          </button>
        </header>
        {children}
      </section>
    </dialog>
  )
}
function Icon({ r }: { r: Run }) {
  const Mark = [Database, Box, ClipboardCheck, ChartSpline, FileClock][r.problem % 5]
  return (
    <span className={'appicon color' + (r.problem % 5)}>
      <Mark size={17} />
    </span>
  )
}
function SearchBox({
  value,
  change,
  placeholder,
}: {
  value: string
  change: (v: string) => void
  placeholder: string
}) {
  return (
    <label className="finder">
      <Search size={16} />
      <input
        type="search"
        title={placeholder}
        placeholder={placeholder}
        value={value}
        onChange={(e) => change(e.target.value)}
      />
    </label>
  )
}
type TableProps = {
  rows: Run[]
  mark: (r: Run) => Mark
  open: (r: Run, section?: Section) => void
  retries: Retries
  retry: (r: Run) => void
  advance: (r: Run) => void
  canRun: boolean
  copyName: (r: Run) => void
  execution: ExecModel
  scheduled: ScheduledModel
  act: (r: Run, to: Mark) => void
  byFailure?: boolean
  compact?: boolean
  all?: boolean
  hidden?: number[]
  empty?: string
}
function Table({
  rows,
  mark,
  open,
  act,
  compact,
  byFailure = false,
  all,
  hidden = [],
  empty,
  retries,
  retry,
  advance,
  canRun,
  copyName,
  execution,
  scheduled,
}: TableProps) {
  const wrap = useRef<HTMLDivElement>(null)
  const widths = [
    all || compact ? 'minmax(233px,1.5fr)' : 'minmax(239px,1.35fr)',
    all || compact ? '119px' : '107px',
    '',
    all ? 'minmax(102px,.75fr)' : compact ? 'minmax(214px,1.8fr)' : 'minmax(215px,2.05fr)',
    compact ? '110px' : all ? '92px' : '84px',
    compact ? '148px' : all ? '412px' : '288px',
  ]
  const cols = widths.filter((w, i) => !!w && !hidden.includes(i)).join(' ')
  const minWidth = widths.reduce(
    (n, w, i) => (hidden.includes(i) || !w ? n : n + parseInt(w.replace('minmax(', '')) + 10),
    34,
  )
  const grid = { gridTemplateColumns: cols, minWidth }
  const show = useVirtualizer({
    count: compact ? 0 : rows.length,
    getScrollElement: () => wrap.current,
    estimateSize: () => 68,
    overscan: 5,
    getItemKey: (i) => rows[i].id,
  })

  useEffect(() => {
    if (!compact) wrap.current?.scrollTo(0, 0)
  }, [rows.length, compact])
  const row = (r: Run, start?: number) => {
    const m = mark(r)
    const at = byFailure ? failureTime(r) : r.time
    const active = retries[r.id]
    const recycled = m === '回收站'
    const info = problems[r.problem]
    const busy = !!active || execution.pending.has(r.id) || scheduled.reserved.has(r.id)
    const flip = (value: Mark) => act(r, m === value ? '待处理' : value)
    return (
      <div
        key={r.id}
        data-execution={r.id}
        className={'tr ' + (!all && !compact && m !== '待处理' ? 'muted-row' : '')}
        style={start === undefined ? grid : { ...grid, position: 'absolute', top: start, width: '100%' }}
        tabIndex={0}
        onKeyDown={(e) => {
          if (e.key === 'Enter' && e.target === e.currentTarget) open(r)
        }}
        onClick={(e) => {
          if (!(e.target as Element).closest('button,select,label')) open(r)
        }}
      >
        <div className="name">
          <Icon r={r} />
          <div>
            <strong title={r.name}>{r.name}</strong>
            <small>
              {!hidden.includes(2) && (
                <>
                  <Bot size={13} /> {r.robot}
                </>
              )}
              {r.advanced || r.loop
                ? (hidden.includes(2) ? '' : ' · ') + (r.advanced ? '高级任务' : '循环任务')
                : ''}
              {active && !compact && !all && <span className="row-retry"> · {active}</span>}
            </small>
          </div>
          <button className="icon-btn copy-task" title={'复制任务名 · ' + r.name} onClick={() => copyName(r)}>
            <Copy size={14} />
          </button>
        </div>
        {!hidden.includes(1) && (
          <span title={day(at) + ' ' + clock(at)}>
            <small>{day(at).slice(5)} </small>
            {clock(at)}
          </span>
        )}
        {!hidden.includes(3) &&
          (all ? (
            <span>{duration(r)}</span>
          ) : (
            <div className="summary-cell">
              <button
                className="problem"
                title={'定位错误摘要 · ' + info[1]}
                onClick={() => open(r, 'summary')}
              >
                <strong>{info[0]}</strong>
                <small>{info[1]}</small>
              </button>
              <button title="定位异常截图" className="icon-btn" onClick={() => open(r, 'screen')}>
                <Photo size={16} />
              </button>
              <button
                title={r.loop ? '查看循环任务分析规则' : '定位 AI 诊断与建议'}
                className="icon-btn"
                onClick={() => open(r, 'diagnosis')}
              >
                <Sparkles size={16} />
              </button>
            </div>
          ))}
        {!hidden.includes(4) && (
          <span>
            <Badge text={all ? r.state : compact ? active : m} />
          </span>
        )}
        <div className="row-tools">
          {compact ? (
            <button
              className="link"
              disabled={!canRun}
              title="模拟核对一次，等待变为运行，运行完成后移出重试列表"
              onClick={() => advance(r)}
            >
              模拟回读
            </button>
          ) : all ? (
            <>
              <ExecutionActions
                model={execution}
                reserved={scheduled.reserved.has(r.id)}
                row={r}
                active={!!active}
                archived={recycled}
                retry={() => retry(r)}
              />
              <button
                className="op row-schedule"
                disabled={
                  !scheduled.reserved.has(r.id) &&
                  (busy || !canRun || recycled || r.state === '停止中' || r.state === '等待调度')
                }
                title={
                  scheduled.reserved.has(r.id)
                    ? '查看或撤销未触发的操作'
                    : '定时再次执行、空闲后重试或延时停止'
                }
                onClick={() => scheduled.open(scheduled.reserved.has(r.id) ? undefined : r)}
              >
                <Timer size={14} />
                {scheduled.reserved.has(r.id) ? '已安排' : '定时'}
              </button>
            </>
          ) : recycled ? (
            <button
              className="link restore-btn"
              title="从回收站恢复至待处理"
              onClick={() => act(r, '待处理')}
            >
              <Undo2 size={15} />
              恢复
            </button>
          ) : (
            <>
              <button
                className="op solve-btn"
                title={m === '已解决' ? '取消已解决，恢复待处理' : '标为已解决，保留首次失败证据'}
                aria-pressed={m === '已解决'}
                onClick={() => flip('已解决')}
              >
                <CircleCheck size={15} />
                已解决
              </button>
              <button
                className="op ignore-btn"
                title={m === '无需处理' ? '取消无需处理，恢复待处理' : '仅将这一次标为无需处理'}
                aria-pressed={m === '无需处理'}
                onClick={() => flip('无需处理')}
              >
                <Ban size={14} />
                无需处理
              </button>
              <button
                className="op row-retry"
                disabled={busy || !canRun}
                title={
                  busy
                    ? '已安排操作，请在执行记录查看进度'
                    : !canRun
                      ? '连接中断，请先恢复连接'
                      : '对原异常重试，需确认风险'
                }
                onClick={() => retry(r)}
              >
                <RotateCcw size={14} />
                {active ? '重试中' : '重试'}
              </button>
            </>
          )}
          <button title={'查看 ' + r.name} className="link" onClick={() => open(r)}>
            详情
            <ChevronRight size={14} />
          </button>
        </div>
      </div>
    )
  }
  return (
    <div className={'table ' + (compact ? 'compact ' : '') + (all ? 'records' : '')}>
      <div className="tr th" style={grid}>
        {[
          '任务名称' + (hidden.includes(2) ? '' : ' / 机器人'),
          byFailure ? '异常时间' : '触发时间',
          '',
          all ? '运行耗时' : '异常摘要',
          compact ? '重试进度' : all ? '运行状态' : '处理状态',
          '操作',
        ].map((name, i) => name && !hidden.includes(i) && <span key={name}>{name}</span>)}
      </div>
      {!rows.length ? (
        <div className="empty">
          <Inbox size={30} />
          {empty || '没有匹配记录，试试其他筛选条件'}
        </div>
      ) : compact ? (
        rows.slice(0, 6).map((r) => row(r))
      ) : (
        <div className="vlist" ref={wrap} style={{ minWidth }}>
          <div style={{ height: show.getTotalSize(), position: 'relative' }}>
            {show.getVirtualItems().map((v) => row(rows[v.index], v.start))}
          </div>
        </div>
      )}
    </div>
  )
}
function RunList({
  all,
  runs,
  config,
  preset,
  mark,
  open,
  act,
  history,
  undo,
  redo,
  sync,
  retries,
  retry,
  advance,
  canRun,
  copyName,
  execution,
  scheduled,
}: Omit<TableProps, 'rows'> & {
  runs: Run[]
  config: Config
  preset: Filter
  history: [boolean, boolean]
  undo: () => void
  redo: () => void
  sync: () => void
}) {
  const [f, set] = useState<Filter>({ date: all ? '全部日期' : '今天', ...preset })
  const [choosing, choose] = useState(false)
  const columnKey = all ? 'runsHidden' : 'anomaliesHidden'
  const [hidden, hide] = useState(() => read<number[]>(columnKey, []))
  const { search = '', view = views[0], state = '', date = dates[0], status = '', exactDay, slot, scope } = f
  const byFailure = exactDay !== undefined && state === '异常'
  const fmtSlot = (v: number) => pad(Math.floor(v / 2)) + (v % 2 ? ':30' : ':00')
  const update = (p: Filter) => set({ ...f, ...p })
  const [bot, robot] = useState('')
  const [advanced, filter] = useState(false)
  const wanted = useMemo(() => {
    const start = date === dates[0] ? 0 : today - [0, 0, 1, 6, 29][dates.indexOf(date)] * 86400000
    const key = search.trim().toLowerCase()
    const filtered = runs.filter((r) => {
      if (!all) {
        if (r.state !== '异常' || (view === '回收站') !== (mark(r) === '回收站')) return false
        if (view === '需关注' && r.loop && r.streak < config.threshold) return false
        if (status === '重试中' ? !retries[r.id] : status && mark(r) !== status) return false
      }
      if (
        r.time < start ||
        (date === '昨天' && r.time >= today) ||
        !inScope(r, scope) ||
        (exactDay !== undefined && day(byFailure ? failureTime(r) : r.time) !== exactDay) ||
        (slot !== undefined && halfHour(failureTime(r)) !== slot) ||
        (bot && r.robot !== bot) ||
        (state && r.state !== state) ||
        (advanced && !r.advanced)
      )
        return false
      return (
        !key ||
        [r.name, r.id, r.robot, r.state === '异常' ? problems[r.problem].slice(0, 2).join(' ') : '']
          .join(' ')
          .toLowerCase()
          .includes(key)
      )
    })
    return byFailure ? filtered.sort((a, b) => failureTime(b) - failureTime(a)) : filtered
  }, [runs, f, config.threshold, bot, advanced, mark, all, retries])
  return (
    <div className="page run-page">
      <div className="heading">
        <div>
          <h1>{all ? '执行记录' : '异常管理'}</h1>
          <p>
            {all ? '查看所有执行状态，搜索覆盖完整模拟历史' : '保留原始异常记录，人工处理状态独立于运行结果'}
          </p>
        </div>
        <div className="actions">
          {!all && (
            <>
              <button
                className="icon-btn"
                disabled={!history[0]}
                title="只撤销本页的处理操作 (Ctrl+Z)"
                onClick={undo}
              >
                <Undo size={17} />
              </button>
              <button
                className="icon-btn"
                title="重做处理操作 (Ctrl+Y)"
                disabled={!history[1]}
                onClick={redo}
              >
                <Redo size={17} />
              </button>
            </>
          )}
          {all && (
            <button
              className="btn schedule-open"
              title="管理一次性模拟计划、等待重试和延时停止"
              onClick={() => scheduled.open()}
            >
              <Timer size={16} />
              定时管理{scheduled.reserved.size > 0 && <span className="num">{scheduled.reserved.size}</span>}
            </button>
          )}
          <button className="btn" title="自定义表格，任务名始终显示" onClick={() => choose(true)}>
            <Columns3 size={16} />
            显示列
          </button>
          <button className="btn" disabled={!canRun} onClick={sync} title="模拟刷新记录并查看范围">
            <RefreshCw size={15} />
            {all ? '刷新记录' : '核对待处理'}
          </button>
        </div>
      </div>
      <section className="card gridcard">
        {!all && (
          <div className="views">
            {views.map((v) => (
              <button
                key={v}
                title={'当前日期范围 · ' + v}
                onClick={() => update({ view: v, status: '' })}
                aria-pressed={v === view}
              >
                {v === '回收站' && <Trash2 size={15} />}
                {v}
              </button>
            ))}
          </div>
        )}
        <div className="filters">
          <SearchBox
            value={search}
            change={(search) => update({ search })}
            placeholder={all ? '搜索任务、机器人或执行 ID' : '搜索任务、机器人或异常摘要'}
          />
          <select
            value={exactDay || date}
            title={byFailure ? '异常日期' : '触发日期'}
            onChange={(e) => update({ date: e.target.value, exactDay: undefined, slot: undefined })}
          >
            {exactDay && <option value={exactDay}>{exactDay}</option>}
            {dates.map((d) => (
              <option key={d}>{d}</option>
            ))}
          </select>
          {all ? (
            <select
              value={state}
              title="运行状态"
              onChange={(e) => update({ state: e.target.value, slot: undefined, exactDay: undefined })}
            >
              <option value="">全部状态</option>
              {states.map((x) => (
                <option key={x}>{x}</option>
              ))}
            </select>
          ) : (
            view !== '回收站' && (
              <select title="处理状态" value={status} onChange={(e) => update({ status: e.target.value })}>
                <option value="">全部处理状态</option>
                {['待处理', '重试中', '已解决', '无需处理'].map((x) => (
                  <option key={x}>{x}</option>
                ))}
              </select>
            )
          )}
          <select title="执行机器人" value={bot} onChange={(e) => robot(e.target.value)}>
            <option value="">全部机器人</option>
            {robots.map((x) => (
              <option key={x}>{x}</option>
            ))}
          </select>
          <label>
            <input
              title="仅展示高级任务"
              type="checkbox"
              checked={advanced}
              onChange={() => filter(!advanced)}
            />
            高级任务
          </label>
        </div>
        <div className="result">
          共 <b>{wanted.length.toLocaleString()}</b> 条
          {slot !== undefined && (
            <button
              className="scope-chip"
              title="移除时间段限制，保留该日期"
              onClick={() => update({ date: dates[0], slot: undefined })}
            >
              {fmtSlot(slot)} – {fmtSlot(slot + 1)}
              <X size={13} />
            </button>
          )}
          {scope?.excludeLoop && (
            <button
              className="scope-chip"
              title="本次列表重新包含循环任务"
              onClick={() => update({ scope: { ...scope, excludeLoop: false } })}
            >
              剔除循环任务
              <X size={13} />
            </button>
          )}
          {scope?.excludeAdvanced && (
            <button
              className="scope-chip"
              title="本次列表重新包含高级任务"
              onClick={() => update({ scope: { ...scope, excludeAdvanced: false } })}
            >
              剔除高级任务
              <X size={13} />
            </button>
          )}
          {view === '需关注' && !all ? ' · 循环任务连续异常满 ' + config.threshold + ' 次才显示' : ''}
          <button
            className="link"
            title="清除日期、状态和关键词限制"
            onClick={() => {
              robot('')
              filter(false)
              set({ view })
            }}
          >
            重置筛选
          </button>
        </div>
        {choosing && (
          <Modal title="选择显示列" close={() => choose(false)}>
            <div className="dialogtext">
              {[
                byFailure ? '异常时间' : '触发时间',
                '机器人',
                all ? '运行耗时' : '异常摘要',
                all ? '运行状态' : '处理状态',
              ].map((s, i) => (
                <label className="hit" key={s}>
                  <input
                    type="checkbox"
                    title={s === '机器人' ? '在任务名下方显示机器人' : '切换显示' + s}
                    checked={!hidden.includes(i + 1)}
                    onChange={(e) => {
                      const a = e.target.checked ? hidden.filter((x) => x !== i + 1) : [...hidden, i + 1]
                      remember(columnKey, a)
                      hide(a)
                    }}
                  />
                  {s}
                </label>
              ))}
              <div style={{ marginTop: 18 }} className="actions">
                <button
                  className="btn"
                  title="重新显示全部表格字段"
                  onClick={() => {
                    hide([])
                    remember(columnKey, [])
                  }}
                >
                  恢复默认
                </button>
                <button title="关闭列设置并保留选择" className="btn primary" onClick={() => choose(false)}>
                  完成
                </button>
              </div>
            </div>
          </Modal>
        )}
        <Table
          {...{ retries, retry, advance, canRun, copyName, execution, scheduled }}
          hidden={hidden}
          rows={wanted}
          byFailure={byFailure}
          mark={mark}
          open={open}
          act={act}
          all={all}
        />
      </section>
    </div>
  )
}
function ConfirmRetry({
  r,
  config,
  cancel,
  confirm,
}: {
  r: Run
  config: Config
  cancel: () => void
  confirm: () => void
}) {
  const protection = retryProtection(r, config)
  return (
    <Modal title="确认模拟重试" close={cancel}>
      <div className="dialogtext">
        <b>{r.name}</b>
        <p>
          {r.robot} · {day(r.time)} {clock(r.time)}
          <br />
          {problems[r.problem][0]} · {problems[r.problem][1]}
        </p>
        {protection && <p className="retry-warning">自动重试已拦截 · {protection}。仍可手动确认。</p>}
        <p>
          立即重试可能超时或重复执行业务。请先检查机器是否空闲、数据是否已提交。本次仅模拟受理，不调用影刀。
        </p>
        <div className="actions">
          <button className="btn" title="返回，保持原处理状态" onClick={cancel}>
            取消
          </button>
          <button className="btn primary" title="加入模拟重试列表，等待回读结果" onClick={confirm}>
            确认模拟重试
          </button>
        </div>
      </div>
    </Modal>
  )
}

function Detail({
  r,
  mark,
  act,
  close,
  notify,
  config,
  save,
  section,
  retry,
  phase,
  repeatPending,
  canRun,
}: {
  section: Section
  retry: () => void
  phase?: string
  repeatPending: boolean
  canRun: boolean
  r: Run
  mark: Mark
  act: (to: Mark) => void
  close: () => void
  notify: (s: string) => void
  config: Config
  save: (v: Config) => void
}) {
  const [mode, set] = useState(''),
    [analysis, analyze] = useState(section === 'diagnosis')
  const body = useRef<HTMLDivElement>(null)
  const [active, jump] = useState<Section>(section)
  const locate = (id: Section) => {
    jump(id)
    const el = body.current?.querySelector<HTMLElement>('[data-part="' + id + '"]')
    if (el && body.current) {
      const panel = body.current
      panel.scrollTop =
        id === 'info'
          ? 0
          : panel.scrollTop + el.getBoundingClientRect().top - panel.getBoundingClientRect().top - 15
      el.focus({ preventScroll: true })
    }
  }
  useEffect(() => {
    const frame = requestAnimationFrame(() => locate(section))
    return () => cancelAnimationFrame(frame)
  }, [section])
  const err = r.state === '异常',
    info = problems[r.problem]
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(r.name)
      notify('已复制任务名称')
    } catch {
      set('copy')
    }
  }
  const screen = (
    <div className="fake">
      <div>
        <i />
        <i />
        <i /> &nbsp; 店铺运营中心 / 数据导出
      </div>
      <article>
        <h3>运营日报</h3>
        <hr />
        <p>统计日期　{day(r.time)}</p>
        <div className="skeleton" />
        <b>{info[0]}</b>
      </article>
    </div>
  )
  const markNow = (to: Mark) => {
    act(to)
    close()
  }
  return (
    <Modal
      title={err ? '异常详情' : '执行详情'}
      drawer
      close={close}
      heading={
        <div className="pinned-task">
          <small>
            {err ? '异常详情' : '执行详情'}　·　
            <Bot size={14} /> {r.robot}　·　{clock(r.time)}
          </small>
          <div>
            <h2 title={r.name} className="detail-name">
              {r.name}
            </h2>
            <button title="复制任务名" className="icon-btn" onClick={copy}>
              <Copy size={16} />
            </button>
          </div>
        </div>
      }
    >
      {err && (
        <div className="detail-jumps">
          {(
            [
              ['info', '执行信息'],
              ['summary', '错误摘要'],
              ['screen', '异常截图'],
              ['diagnosis', 'AI 诊断'],
            ] as const
          ).map(([id, label]) => (
            <button
              key={id}
              title={'直接查看' + label}
              aria-pressed={active === id}
              onClick={() => locate(id)}
            >
              {label}
            </button>
          ))}
        </div>
      )}
      <div className="drawer-body" ref={body}>
        <div className="actions" data-part="info" tabIndex={-1}>
          <Badge text={r.state} />
          {err && <Badge text={mark} />}
          <small>{r.id}</small>
        </div>
        <dl>
          {[
            ['触发时间', day(r.time) + ' ' + clock(r.time)],
            ...(r.state === '异常' ? [['首次异常', day(failureTime(r)) + ' ' + clock(failureTime(r))]] : []),
            ['执行机器人', r.robot],
            ['任务类型', r.advanced ? '高级任务' : r.loop ? '循环任务' : '普通任务'],
            ['运行耗时', duration(r)],
          ].map(([k, v]) => (
            <div key={k}>
              <dt>{k}</dt>
              <dd>{v}</dd>
            </div>
          ))}
        </dl>
        {err && (
          <>
            <h3 data-part="summary" tabIndex={-1}>
              错误摘要
            </h3>
            <div className="errorSummary">
              <b>{info[0]}</b>
              <p>{info[1]}</p>
            </div>
            <div className="splitline" data-part="screen" tabIndex={-1}>
              <h3>异常截图</h3>
              <button className="link" title="查看完整示例截图" onClick={() => set('screen')}>
                <ZoomIn size={15} />
                放大示例
              </button>
            </div>
            <button className="screenlink" title="放大模拟截图" onClick={() => set('screen')}>
              {screen}
            </button>
            <div className="diagnosis" data-part="diagnosis" tabIndex={-1}>
              <div className="splitline">
                <h3>
                  <Sparkles size={16} /> AI 诊断
                </h3>
                {!r.loop && (
                  <button
                    className="link"
                    title="查看离线模拟分析与处理建议"
                    disabled={!canRun}
                    onClick={() => {
                      analyze(true)
                      notify('已加载模拟诊断，未调用模型')
                    }}
                  >
                    {analysis ? '重新分析' : '模拟分析'}
                  </button>
                )}
              </div>
              {r.loop ? (
                <p>循环任务默认跳过 AI 分析，当前连续异常 {r.streak} 次。</p>
              ) : (
                <>
                  <p>{info[2]}</p>
                  {analysis && (
                    <>
                      <b>处理建议</b>
                      <p>{info[3]}</p>
                    </>
                  )}
                </>
              )}
            </div>
            {r.recovered && (
              <p className="evidence">
                <ShieldCheck size={15} /> 已关联重试成功的模拟记录，保留首次失败证据。
              </p>
            )}
            {!r.loop && !r.advanced && (
              <button
                className="link"
                title="按完整名称加入演示循环名单，按设置的连续次数过滤"
                onClick={() => {
                  const draft = read<Config | null>('configDraft', null)
                  const pending = draft && restoreConfig(draft)
                  if (pending)
                    remember('configDraft', { ...pending, loops: [...new Set([...pending.loops, r.name])] })
                  save({ ...config, loops: [...config.loops, r.name] })
                  notify('已加入模拟循环名单')
                }}
              >
                加入循环任务名单
              </button>
            )}
            {phase && <p className="evidence">模拟重试已受理 · {phase}，执行结果待核对。</p>}
          </>
        )}
      </div>
      <footer className="actions">
        {!err ? (
          <button title="返回原列表" className="btn" onClick={close}>
            关闭
          </button>
        ) : mark === '回收站' ? (
          <button title="将记录移出回收站" className="btn primary" onClick={() => markNow('待处理')}>
            恢复为待处理
          </button>
        ) : (
          <>
            <button className="icon-btn" title="放入回收站" onClick={() => set('trash')}>
              <Trash2 size={17} />
            </button>
            <button
              title="切换该条记录的无需处理标记"
              className="btn"
              onClick={() => markNow(mark === '无需处理' ? '待处理' : '无需处理')}
            >
              {mark === '无需处理' ? '恢复待处理' : '无需处理'}
            </button>
            <button
              className="btn"
              title="查看重试风险并确认，演示不调用影刀"
              disabled={!!phase || !canRun || repeatPending}
              onClick={retry}
            >
              <RotateCcw size={15} />
              模拟重试
            </button>
            <button
              title="只改变这条异常的模拟处理状态"
              className="btn primary"
              onClick={() => markNow(mark === '已解决' ? '待处理' : '已解决')}
            >
              <Check size={16} />
              {mark === '已解决' ? '改为待处理' : '已解决'}
            </button>
          </>
        )}
      </footer>
      {mode && (
        <Modal
          title={
            (
              {
                screen: '截图示例',
                copy: '复制名称',
                trash: '放入回收站',
              } as Record<string, string>
            )[mode]
          }
          close={() => set('')}
        >
          <div className="dialogtext">
            {mode === 'screen' ? (
              screen
            ) : mode === 'copy' ? (
              <input
                title="选择名称后按 Ctrl+C 复制"
                readOnly
                onFocus={(e) => e.target.select()}
                value={r.name}
              />
            ) : (
              <>
                <b>{r.name}</b>
                <p>这条模拟异常将移入回收站，可随时恢复。</p>
                <div className="actions">
                  <button title="保留当前异常" className="btn" onClick={() => set('')}>
                    取消
                  </button>
                  <button
                    className="btn primary"
                    title="将本条模拟异常移至回收站"
                    onClick={() => {
                      markNow('回收站')
                      set('')
                    }}
                  >
                    确认移入
                  </button>
                </div>
              </>
            )}
          </div>
        </Modal>
      )}
    </Modal>
  )
}
function App() {
  const [home] = useState(landingPage)
  const [page, view] = useState(() =>
      Math.max(
        0,
        nav.findIndex(([n]) => n === home),
      ),
    ),
    [preset, filter] = useState<Filter>({}),
    [rev, rebuild] = useState(0)
  const [selectedId, setSelectedId] = useState<string>(),
    [section, part] = useState<Section>('info'),
    select = (r?: Run, slot: Section = 'info') => {
      part(slot)
      setSelectedId(r?.id)
    },
    [modal, dialog] = useState(''),
    [dark, theme] = useState(() => read('dark', false)),
    [small, collapse] = useState(false)
  const [config, setup] = useState(() => ({
    ...restoreConfig(read<Config>('config', defaults)),
    startPage: home,
  }))
  const [scope, applyScope] = useState<Scope>(() =>
    read('dashboardScope', { excludeLoop: false, excludeAdvanced: false }),
  )
  const setScope = (next: Scope) => {
    applyScope(next)
    remember('dashboardScope', next)
  }
  const [service, connect] = useState<Service>('online')
  const [pluginOnline, plug] = useState(true)
  const online = service === 'online'
  const canRun = online && (config.connection !== 'plugin' || pluginOnline)
  const canPlan = online && config.connection !== 'key' && pluginOnline
  const [retries, queue] = useState<Retries>(() => read('retries', sampleRetries))
  const [confirm, ask] = useState<Run>()
  const [manualCopy, showCopy] = useState('')
  const [verified, verify] = useState<string[]>(() => read('verified', []))
  const [marks, edit] = useState(() => read<Record<string, Mark>>('marks', {}))
  const [msg, push] = useState(''),
    timer = useRef(0)
  const [events, log] = useState<string[]>(() => read('events', []))
  const [stack, record] = useState<Entry[]>([]),
    [future, redoes] = useState<Entry[]>([])
  const main = useRef<HTMLElement>(null)
  const notify = useCallback((s: string) => {
    push(s)
    clearTimeout(timer.current)
    timer.current = window.setTimeout(() => push(''), 2750)
    log((old) => {
      const next = [s, ...old].slice(0, 20)
      remember('events', next)
      return next
    })
  }, [])
  const save = (v: Config) => {
    const saved = v.startPage === config.startPage || saveLanding(v.startPage)
    setup(v)
    remember('config', v)
    return saved
  }
  const system = useSystemNotifications()
  const [robotUnread, countRobot] = useState(() => read('robotUnread', 0))
  const [robotMessage, banner] = useState('')
  const robotTimer = useRef(0)
  const robotAlert = useCallback((message: string) => {
    system.robot(message)
    banner(message)
    clearTimeout(robotTimer.current)
    robotTimer.current = window.setTimeout(() => banner(''), 12000)
    countRobot((n) => Math.min(50, n + 1))
  }, [])
  const feishu = useFeishu()
  const robotModel = useRobots(canRun && !localConnected, robotAlert)
  useEffect(() => {
    remember('robotUnread', robotUnread)
  }, [robotUnread])
  const clearRobot = () => {
    countRobot(0)
    banner('')
  }
  const scheduleClock = useScheduleClock()
  const execution = useExecutionActions(records, canRun, notify, scheduleClock.offset)
  const runs = useMemo(
    () =>
      execution.rows.map((r) => {
        const loop = config.loops.includes(r.name)
        const recovered = r.recovered || verified.includes(r.id)
        return loop === r.loop && recovered === r.recovered ? r : { ...r, loop, recovered }
      }),
    [config.loops, verified, execution.rows],
  )
  const detail = selectedId ? runs.find((r) => r.id === selectedId) : undefined
  const mark = useCallback((r: Run) => marks[r.id] ?? initialMark(r), [marks])
  const errors = useMemo(
    () => runs.filter((r) => r.state === '异常' && r.time >= today && mark(r) !== '回收站'),
    [runs, mark],
  )
  const current = errors.filter((r) => mark(r) === '待处理').length
  const activeRetries = useMemo(() => runs.filter((r) => retries[r.id]), [runs, retries])
  const scopedRuns = useMemo(() => runs.filter((r) => inScope(r, scope)), [runs, scope])
  const alerts = useAlerts(
    system.scan,
    errors.filter((r) => mark(r) === '待处理' && !retries[r.id] && (!r.loop || r.streak >= config.threshold)),
  )
  const openNotification = (r: Run) => {
    alerts.ack([r.id])
    alerts.close()
    dialog('')
    select(r, 'summary')
  }
  const showCenter = () => {
    alerts.close()
    banner('')
    dialog('log')
  }
  const copyName = async (r: Run) => {
    try {
      await navigator.clipboard.writeText(r.name)
      notify('已复制任务名称')
    } catch {
      showCopy(r.name)
    }
  }
  const restart = () => {
    if (service !== 'offline') return
    connect('restarting')
    window.setTimeout(() => {
      connect('online')
      notify('模拟后端已恢复，原巡检设置保持不变')
    }, 1100)
  }
  const change = (id: string, to: Mark) => {
    const v = { ...marks, [id]: to }
    edit(v)
    remember('marks', v)
  }
  const act = (r: Run, to: Mark) => {
    if (mark(r) === to) return
    record([...stack.slice(-99), { id: r.id, from: mark(r), to }])
    redoes([])
    change(r.id, to)
    notify(to === '回收站' ? '已移入回收站，可在异常管理中恢复' : '处理状态已更新为「' + to + '」')
  }
  const setRetries = (map: Retries) => {
    queue(map)
    remember('retries', map)
  }
  const finishRetries = (name: string) => {
    const finished = activeRetries.filter((r) => r.robot === name)
    if (!finished.length) return
    const ids = new Set(finished.map((r) => r.id))
    const next = { ...retries },
      labels = { ...marks }
    for (const r of finished) {
      delete next[r.id]
      if (mark(r) === '待处理') labels[r.id] = '已解决'
    }
    setRetries(next)
    const history = [...new Set([...verified, ...ids])]
    verify(history)
    remember('verified', history)
    edit(labels)
    remember('marks', labels)
    record(stack.filter((e) => !ids.has(e.id)))
    redoes(future.filter((e) => !ids.has(e.id)))
  }
  const scheduled = useScheduled({
    execution,
    runs,
    retries,
    mark,
    robots: robotModel,
    timer: scheduleClock,
    retry: (r) => setRetries({ ...retries, [r.id]: '等待调度' }),
    finishRetries,
    notify,
  })
  const pendingOps = new Set([...execution.pending, ...scheduled.reserved])
  const retry = (r: Run) => {
    if (canRun && r.state === '异常' && !retries[r.id] && !pendingOps.has(r.id) && mark(r) !== '回收站')
      ask(r)
  }
  const submitRetry = () => {
    if (!confirm || !canRun || retries[confirm.id]) return
    setRetries({ ...retries, [confirm.id]: '等待调度' })
    if (modal === 'log') dialog('')
    ask(undefined)
    notify('已模拟受理，可在看板查看重试进度')
  }
  const advance = (r: Run) => {
    if (!canRun || !retries[r.id]) return
    if (retries[r.id] === '等待调度') {
      setRetries({ ...retries, [r.id]: '运行中' })
      notify('模拟回读 · 重试正在运行')
      return
    }
    const next = { ...retries }
    delete next[r.id]
    setRetries(next)
    const ids = Array.from(new Set([...verified, r.id]))
    verify(ids)
    remember('verified', ids)
    if (mark(r) === '待处理') {
      change(r.id, '已解决')
      record(stack.filter((x) => x.id !== r.id))
      redoes(future.filter((x) => x.id !== r.id))
    }
    notify('模拟回读成功 · ' + r.name + ' 已完成')
  }
  const tableOps = {
    mark,
    open: select,
    act,
    retries,
    retry,
    advance,
    canRun,
    copyName,
    execution,
    scheduled,
  }
  const undo = () => {
    const entry = stack.at(-1)
    if (!entry) return
    record(stack.slice(0, -1))
    redoes([...future, entry])
    change(entry.id, entry.from)
    notify('已撤销 ' + entry.id + ' 的处理操作')
  }
  const redo = () => {
    const entry = future.at(-1)
    if (!entry) return
    redoes(future.slice(0, -1))
    record([...stack, entry])
    change(entry.id, entry.to)
    notify('已重做 ' + entry.id + ' 的处理操作')
  }
  const go = (i: number, f: Filter = {}) => {
    if (window.innerWidth <= 820) collapse(false)
    push('')
    if (i === 7) clearRobot()
    view(i)
    filter(f)
    rebuild((x) => x + 1)
    dialog('')
    select(undefined)
    main.current?.scrollTo(0, 0)
  }
  useEffect(() => {
    const handler = (e: KeyboardEvent) => {
      if (document.querySelector('dialog[open]')) return
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault()
        dialog('search')
        return
      }
      if (
        page !== 1 ||
        !(e.ctrlKey || e.metaKey) ||
        (e.target as Element)?.closest('input,textarea,select,[contenteditable]')
      )
        return
      if (e.key.toLowerCase() === 'z') {
        e.preventDefault()
        e.shiftKey ? redo() : undo()
      } else if (e.key.toLowerCase() === 'y') {
        e.preventDefault()
        redo()
      }
    }
    document.addEventListener('keydown', handler)
    return () => document.removeEventListener('keydown', handler)
  })
  const [key, seek] = useState('')
  const [busy, wait] = useState(false),
    [scanned, stamp] = useState(false)
  const scan = () => {
    if (canRun && !busy) wait(true)
  }
  const onScan = useRef(alerts.onScan)
  onScan.current = alerts.onScan
  useEffect(() => {
    if (!busy) return
    if (!canRun) {
      wait(false)
      notify('连接中断，模拟巡检已停止')
      return
    }
    const id = window.setTimeout(() => {
      wait(false)
      stamp(true)
      const total = onScan.current()
      if (!total) notify('模拟巡检完成，没有新增需提醒的异常')
    }, 650)
    return () => clearTimeout(id)
  }, [busy, canRun, notify])
  const settings = () => go(5, { tab: '影刀连接' })
  const group = (i: number) => (i < 3 || i >= 6 ? '运行中心' : i < 5 ? '分析与优化' : '系统')
  const restartButton = (
    <button
      className="btn restart-btn"
      disabled={service === 'restarting'}
      onClick={restart}
      title="仅演示重新启动并核对后端状态，保留原暂停设置"
    >
      <RefreshCw size={15} className={service === 'restarting' ? 'spin' : ''} />
      {service === 'restarting' ? '重启中…' : '重启后端'}
    </button>
  )
  const paths = nav[page]
  const minutes = (v: string) => Number(v.slice(0, 2)) * 60 + Number(v.slice(3))
  const start = minutes(config.start),
    end = minutes(config.end)
  const next = start + Math.max(0, Math.floor((980 - start) / config.frequency) + 1) * config.frequency
  const runAt = next > end ? '次日 ' + config.start : pad(Math.floor(next / 60)) + ':' + pad(next % 60)
  const pendingAll = runs.filter((r) => r.state === '异常' && mark(r) === '待处理').length
  return (
    <div className={'shell' + (dark ? ' dark' : '') + (small ? ' mini' : '')}>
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
          {!online ? (
            <div className="pulsebox lost" role="status">
              <div>
                <WifiOff size={16} />
                <strong>{service === 'restarting' ? '正在恢复' : '后端未连接'}</strong>
              </div>
              <div>巡检状态待核实</div>
              {restartButton}
            </div>
          ) : (
            <div className="pulsebox">
              <div>
                <i className={config.paused || !canRun ? 'off' : ''} />
                <strong>{config.paused ? '巡检已暂停' : !canRun ? '等待影刀连接' : '自动巡检中'}</strong>
              </div>
              <div>
                每 {config.frequency} 分钟 · {config.roster ? '按排班' : '每天'}
              </div>
              <div>
                下次巡检 <b>{config.paused || !canRun ? '—' : runAt}</b>
              </div>
              <button
                onClick={() => {
                  save({ ...config, paused: !config.paused })
                  notify(config.paused ? '已恢复模拟巡检' : '已暂停模拟巡检，真实哨兵未改变')
                }}
                title="只切换模拟巡检"
              >
                {config.paused ? <Play size={14} /> : <Pause size={14} />}
                {config.paused ? '继续巡检' : '暂停巡检'}
              </button>
            </div>
          )}
          <button className="sidefoot" onClick={() => dialog('about')} title="查看模拟范围或重置原型">
            <Monitor size={18} />
            <span>{localConnected ? '本机预览' : '本地演示环境'}</span>
            <ChevronRight size={15} />
          </button>
        </div>
      </aside>
      <div className="desktop">
        <header className="top">
          <button className="icon-btn" onClick={() => collapse(!small)} title="展开或收起导航">
            <PanelLeft size={18} />
          </button>
          <div className="crumb">
            <span>{group(page)}</span>
            <ChevronRight size={14} />
            <b>{paths[0]}</b>
          </div>
          <button
            className="quick"
            title="快速查找页面或任务"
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
            className="demo"
            onClick={() => dialog('about')}
            title={
              localConnected
                ? '仅飞书连接和机器人监测可访问本机服务，其他功能均为模拟'
                : '模拟数据，不会修改真实记录'
            }
          >
            <i />
            {localConnected && (page === 7 || page === 5) ? '本机连接' : '模拟数据'}
          </button>
          <button
            className="icon-btn"
            title={dark ? '浅色模式' : '深色模式'}
            onClick={() => {
              theme(!dark)
              remember('dark', !dark)
            }}
          >
            {dark ? <Sun size={19} /> : <Moon size={18} />}
          </button>
          <button
            className="icon-btn notice"
            aria-label="通知中心"
            title="查看异常通知、预览提醒与操作记录"
            onClick={showCenter}
          >
            <Bell size={18} />
            {alerts.unread.length + robotUnread > 0 && <b>{alerts.unread.length + robotUnread}</b>}
          </button>
          <button
            className="avatar"
            title={feishu.data?.name ? '飞书账号 · ' + feishu.data.name : '飞书连接与排班 · 尚未获取本人资料'}
            onClick={() => go(5, { tab: '飞书连接' })}
          >
            {feishu.data?.avatar ? (
              <img
                style={{ width: '100%', height: '100%', borderRadius: '50%', objectFit: 'cover' }}
                src={feishu.data.avatar}
                alt={feishu.data.name}
              />
            ) : (
              feishu.data?.name?.slice(0, 1) || <UserRound size={17} />
            )}
          </button>
        </header>
        <main ref={main}>
          {reopen && (
            <p role="alert">当前已切换为离线演示。需要读取飞书或机器人时，请重新双击「启动本机预览.vbs」。</p>
          )}
          {page !== 6 && !online && (
            <div className="connection-bar" role="status">
              <WifiOff size={16} />
              后端未连接，当前显示缓存快照。{restartButton}
            </div>
          )}
          {page !== 6 && page !== 4 && online && !pluginOnline && config.connection !== 'key' && (
            <div className="connection-bar">
              <WifiOff size={16} />
              {canRun ? '插件断开，已用备用 API Key 巡检，计划超时建议暂停。' : '影刀插件断开，已暂停读取。'}
              <button className="link" title="尝试恢复演示插件" onClick={() => plug(true)}>
                恢复插件
              </button>
            </div>
          )}
          {page === 0 ? (
            <Overview
              {...{ mark, scan, busy, scanned, scope, setScope }}
              go={(n, f) => go(n, { ...f, scope })}
              runs={scopedRuns}
              errors={errors.filter((r) => inScope(r, scope))}
              activeRetries={activeRetries.filter((r) => inScope(r, scope))}
              canRun={canRun}
              render={(rows: Run[]) => (
                <Table
                  compact
                  {...tableOps}
                  rows={rows}
                  empty={
                    activeRetries.some((r) => inScope(r, scope))
                      ? '未找到匹配的重试任务'
                      : '当前没有重试中的异常'
                  }
                />
              )}
            />
          ) : page <= 2 ? (
            <RunList
              key={rev}
              {...{ preset, config, runs, undo, redo }}
              history={[!!stack.length, !!future.length]}
              {...tableOps}
              all={page === 2}
              sync={() =>
                page === 1
                  ? dialog('sync')
                  : notify('已重新读取 ' + runs.length.toLocaleString() + ' 条模拟执行记录')
              }
            />
          ) : page === 3 ? (
            <Stats
              key={rev}
              initialScope={preset.scope}
              {...{ runs, notify }}
              open={(r) => select(r, r.state === '异常' ? 'summary' : 'info')}
            />
          ) : page === 4 ? (
            canPlan ? (
              <Plans notify={notify} />
            ) : (
              <div className="page plan-blocked">
                <h1>计划超时建议</h1>
                <section className="card">
                  <WifiOff size={28} />
                  <h2>计划超时建议暂不可用</h2>
                  <p>
                    {!online
                      ? '请先恢复后端连接。'
                      : config.connection === 'key'
                        ? '仅使用影刀 API Key 无法获取计划所需的控制台详情。请启用插件实时连接。'
                        : config.connection === 'fallback'
                          ? '当前使用备用 API Key，仅支持基础巡检。请恢复插件连接。'
                          : '影刀插件已断开，请恢复连接。'}{' '}
                    已有模拟草稿保留。
                  </p>
                  <div className="actions">
                    {online && config.connection !== 'key' && (
                      <button
                        className="btn primary"
                        title="恢复模拟插件并重新显示计划草稿"
                        onClick={() => plug(true)}
                      >
                        恢复插件
                      </button>
                    )}
                    <button className="btn" title="选择影刀连接方式" onClick={settings}>
                      影刀连接设置
                    </button>
                  </div>
                </section>
              </div>
            )
          ) : page === 7 ? (
            localConnected ? (
              <LiveRobots />
            ) : (
              <Robots model={robotModel} />
            )
          ) : page === 6 ? (
            <Health
              {...{ config, service, restart, pluginOnline, settings }}
              configure={(tab) => go(5, { tab })}
              notices={showCenter}
              disconnect={() => connect('offline')}
              togglePlugin={() => plug(!pluginOnline)}
            />
          ) : (
            <Settings feishu={feishu} key={rev} initialTab={preset.tab} {...{ config, save, notify }} />
          )}
        </main>
      </div>
      {!modal && !detail && !confirm && !execution.request && robotMessage && (
        <section role="alert" className="robot-pop card">
          <Bot size={20} />
          <button className="robot-message" title="查看机器人状态及提醒记录" onClick={() => go(7)}>
            <small>机器人提醒 · 模拟</small>
            <strong>{robotMessage}</strong>
          </button>
          <button title="关闭提醒，保留提醒记录" className="icon-btn" onClick={() => banner('')}>
            <X size={16} />
          </button>
        </section>
      )}
      {!modal && !detail && !confirm && !execution.request && !robotMessage && alerts.visible.length > 0 && (
        <AlertCard alerts={alerts} open={openNotification} all={showCenter} />
      )}
      {scheduled.modal && (
        <Modal title={scheduled.props.row ? '定时与条件操作' : '定时管理'} close={scheduled.props.close}>
          <ScheduledActions {...scheduled.props} />
        </Modal>
      )}
      {execution.request && (
        <Modal
          title={execution.request.action === 'stop' ? '停止任务' : '再次执行'}
          close={() => execution.ask(undefined)}
        >
          <ExecutionPrompt model={execution} />
        </Modal>
      )}
      {manualCopy && (
        <Modal title="复制名称" close={() => showCopy('')}>
          <div className="dialogtext">
            <input
              title="按 Ctrl+C 复制任务名"
              readOnly
              autoFocus
              onFocus={(e) => e.target.select()}
              value={manualCopy}
            />
          </div>
        </Modal>
      )}
      {detail && (
        <Detail
          r={detail}
          section={section}
          phase={retries[detail.id]}
          repeatPending={pendingOps.has(detail.id)}
          retry={() => retry(detail)}
          canRun={canRun}
          mark={mark(detail)}
          act={(to) => act(detail, to)}
          close={() => select(undefined)}
          {...{ notify, config, save }}
        />
      )}
      {confirm && (
        <ConfirmRetry config={config} r={confirm} confirm={submitRetry} cancel={() => ask(undefined)} />
      )}
      {modal && (
        <Modal
          title={
            (
              {
                search: '快速查找',
                about: '本地演示环境',
                sync: '核对全部待处理异常',
                log: '通知中心',
                reset: '重置演示数据',
              } as Record<string, string>
            )[modal]
          }
          close={() => dialog('')}
        >
          <div className="dialogtext">
            {modal === 'search' ? (
              <>
                <input
                  type="search"
                  title="快速查找页面或任务"
                  placeholder="输入页面或任务名称"
                  autoFocus
                  value={key}
                  onChange={(e) => seek(e.target.value)}
                />
                {nav.map(
                  ([label, Icon], i) =>
                    label.includes(key) && (
                      <button title={'打开' + label} className="hit" key={label} onClick={() => go(i)}>
                        <Icon size={16} />
                        {label}
                        <ChevronRight size={14} />
                      </button>
                    ),
                )}
                {key && (
                  <button title="在执行记录中搜索此词" className="hit" onClick={() => go(2, { search: key })}>
                    <Search size={16} />
                    在全部记录中搜索“{key}”
                  </button>
                )}
              </>
            ) : modal === 'log' ? (
              <AlertCenter
                {...{ alerts, events, canRun, robotUnread, clearRobot }}
                robotLog={robotModel.controller.snapshot().log}
                openRobots={() => go(7)}
                retryPending={pendingOps}
                system={system}
                handle={(r, action) => {
                  if (action === '重试') retry(r)
                  else {
                    alerts.ack([r.id])
                    act(r, action)
                  }
                }}
                open={openNotification}
                preview={() => {
                  dialog('')
                  alerts.preview()
                }}
              />
            ) : modal === 'sync' ? (
              <>
                <p>本次范围为所有日期的 {pendingAll} 条待处理异常，包含当前筛选之外和未达关注阈值的记录。</p>
                <p>演示只检查本地样例，不访问影刀、不触发重试。</p>
                <button
                  className="btn primary"
                  title="离线核对全部待处理记录"
                  onClick={() => {
                    dialog('')
                    notify('已核对 ' + pendingAll + ' 条模拟记录，没有新增恢复证据')
                  }}
                >
                  模拟核对 {pendingAll} 条
                </button>
              </>
            ) : modal === 'reset' ? (
              <>
                <p>
                  清除本浏览器保存的默认启动页，以及当前标签页的演示设置、机器人名单偏好、处理记录、计划草稿与模拟批次。
                </p>
                <button
                  className="btn primary"
                  title="清除本标签页全部哨兵模拟状态并刷新"
                  onClick={() => {
                    try {
                      Object.keys(sessionStorage)
                        .filter((k) => k.startsWith(storePrefix))
                        .forEach((k) => sessionStorage.removeItem(k))
                    } catch {}
                    saveLanding(null)
                    location.reload()
                  }}
                >
                  确认重置
                </button>
              </>
            ) : (
              <>
                {localConnected && (
                  <p>
                    飞书连接可读取本人资料和排班。机器人状态可读取真实名单，保存并启用监测后可触发真实通知。重置演示不会停止监测。
                  </p>
                )}
                <p>离线交互预览 · {day(today)} 16:20 的固定演示快照</p>
                <p>
                  10,000 条执行记录、300 条异常和 189 个计划均为模拟。页面不会发起巡检、调用模型或修改影刀。
                </p>
                <p>默认启动页保存在此浏览器，其他演示数据只在当前标签页保留。真实哨兵独立运行。</p>
                <button title="打开清除演示数据的确认窗口" className="btn" onClick={() => dialog('reset')}>
                  <RotateCcw size={15} />
                  重置演示数据
                </button>
              </>
            )}
          </div>
        </Modal>
      )}
      {msg && !scheduled.modal && !modal && !detail && !confirm && !execution.request && (
        <div role="status" className="toast" onClick={() => push('')}>
          <CircleCheck size={17} />
          {msg}
        </div>
      )}
    </div>
  )
}
createRoot(document.getElementById('root')!).render(<App />)
