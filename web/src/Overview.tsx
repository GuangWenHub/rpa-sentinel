import {
  useState,
  useMemo,
  useRef,
  useEffect,
  type ReactNode,
  type MouseEvent,
  type KeyboardEvent,
  type FocusEvent,
} from 'react'
import {
  ArrowRight,
  CalendarDays,
  CircleCheck,
  Clock3,
  Layers3,
  LoaderCircle,
  MoveUpRight,
  Play,
  Search,
  TriangleAlert,
  Activity,
  SlidersHorizontal,
  X,
} from 'lucide-react'
import {
  type Mark,
  type Run,
  type Scope,
  failureTime,
  halfHour,
  demoTime,
  demoDate,
  pad,
  clock,
  day,
} from './data'
import './overview.css'

function line(points: number[], width: number, height: number, max: number, min = 0) {
  const xy = points.map((p, i) => [
    (i * width) / (points.length - 1),
    height - (height * (p - min)) / (max - min || 1),
  ])
  return xy
    .map(([x, y], i) => {
      if (!i) return 'M0 ' + y
      const [a, b] = xy[i - 1],
        d = (x - a) * 0.41
      return 'C' + (a + d) + ' ' + b + ' ' + (x - d) + ' ' + y + ' ' + x + ' ' + y
    })
    .join(' ')
}
const toHour = (t: number) => new Date(t).getHours()
function Spark({ points, i }: { points: number[]; i: number }) {
  const d = line(points, 96, 32, Math.max(...points), Math.min(...points))
  return (
    <svg className="spark" viewBox="-1 -3 98 42" aria-hidden="true">
      <defs>
        <linearGradient id={'g' + i} x2="0" y2="1">
          <stop stopColor="currentColor" stopOpacity=".21" />
          <stop offset="1" stopColor="currentColor" stopOpacity="0" />
        </linearGradient>
      </defs>
      <path d={d + ' L96 39 H0 Z'} fill={'url(#g' + i + ')'} />
      <path d={d} stroke="currentColor" fill="none" strokeWidth="2.2" strokeLinecap="round" />
    </svg>
  )
}
function ScopeControl({ scope, setScope }: Pick<Props, 'scope' | 'setScope'>) {
  const modal = useRef<HTMLDialogElement>(null)
  const [draft, edit] = useState(scope)
  const n = Number(scope.excludeLoop) + Number(scope.excludeAdvanced)
  return (
    <>
      <button
        className="btn"
        aria-label="统计口径"
        title="调整本看板的指标、异常趋势、处理进度和重试列表，保留运行统计页设置"
        onClick={() => {
          edit(scope)
          modal.current?.showModal()
        }}
      >
        <SlidersHorizontal size={16} /> 统计口径 {n > 0 && <span className="ov-badge">{n}</span>}
      </button>
      <dialog className="popup ov-scope" aria-label="看板统计口径" ref={modal}>
        <header>
          <h2>看板统计口径</h2>
          <button className="icon-btn" title="关闭，不应用修改" onClick={() => modal.current?.close()}>
            <X size={18} />
          </button>
        </header>
        <div className="dialogtext">
          <small>同时调整本页指标、趋势、处理进度和重试列表。其他页面和实际巡检规则保持不变。</small>
          {(
            [
              ['excludeLoop', '剔除循环任务', '以巡检设置中当前勾选的循环任务为准'],
              ['excludeAdvanced', '剔除高级任务', '过滤被标记为高级任务的执行记录'],
            ] as const
          ).map(([key, label, hint]) => (
            <label key={key} title={hint}>
              <input
                type="checkbox"
                aria-label={label}
                title={hint}
                checked={draft[key]}
                onChange={(e) => edit({ ...draft, [key]: e.target.checked })}
              />
              <span>
                {label}
                <small>{hint}</small>
              </span>
            </label>
          ))}
          <small>异常次数按原始执行记录统计，手动标为已解决仍保留首次异常。</small>
        </div>
        <footer className="actions">
          <button
            className="btn"
            title="清除两项剔除规则，点击应用后生效"
            onClick={() => edit({ excludeLoop: false, excludeAdvanced: false })}
          >
            恢复默认
          </button>
          <button
            className="btn primary"
            title="保存并刷新整个看板"
            onClick={() => {
              setScope(draft)
              modal.current?.close()
            }}
          >
            应用口径
          </button>
        </footer>
      </dialog>
    </>
  )
}

const slotNumbers = Array.from({ length: 48 }, (_, i) => i)
const slotTime = (slot: number) => pad(Math.floor(slot / 2)) + (slot % 2 ? ':30' : ':00')
const interval = (slot: number) => slotTime(slot) + ' – ' + slotTime(slot + 1)
const midnight = (time: number) => new Date(time).setHours(0, 0, 0, 0)
const week = (today: number) =>
  Array.from({ length: 7 }, (_, i) => {
    const at = today - i * 86400000
    const key = day(at)
    return {
      i,
      key,
      label: i === 0 ? '今天' : i === 1 ? '昨天' : key.slice(5).replace('-', '/'),
      weekday: '周' + '日一二三四五六'[new Date(at).getDay()],
    }
  })
const allDays = [0, 1, 2, 3, 4, 5, 6]
function slotData(runs: Run[], now: number) {
  const today = midnight(now),
    todaySlot = halfHour(now),
    days = week(today)
  const series = days.map((d) => ({
    ...d,
    total: 0,
    buckets: slotNumbers.map((slot) => ({
      future: d.i === 0 && slot > todaySlot,
      observed: false,
      rows: [] as Run[],
    })),
  }))
  const atTime = (at: number) => {
    if (at > now || at < today - 6 * 86400000) return
    const seriesDay = series[Math.ceil((today - at) / 86400000)]
    const bucket = seriesDay.buckets[halfHour(at)]
    bucket.observed = true
    return { seriesDay, bucket }
  }
  for (const r of runs) {
    atTime(r.time)
    if (r.state !== '异常') continue
    const report = atTime(failureTime(r))
    if (report) {
      report.bucket.rows.push(r)
      report.seriesDay.total++
    }
  }
  for (const d of series)
    for (const bucket of d.buckets) bucket.rows.sort((a, b) => failureTime(b) - failureTime(a))
  return series
}
type Bucket = ReturnType<typeof slotData>[number]['buckets'][number]
const kind = (b: Bucket) => (b.future ? 'future' : !b.observed ? 'empty' : b.rows.length ? 'failure' : 'zero')
const status = (b: Bucket) =>
  b.future ? '未到时间' : !b.observed ? '无记录' : b.rows.length ? b.rows.length + ' 次异常' : '无异常'

function FailureTrend({ runs, go, now, trend }: Pick<Props, 'runs' | 'go' | 'trend'> & { now: number }) {
  const todaySlot = halfHour(now)
  const series = useMemo(() => slotData(runs, now), [runs, now])
  const days = series
  const [selected, choose] = useState(() => {
    const stored = trend.days
    const valid = allDays.filter((i) => Array.isArray(stored) && stored.includes(i))
    return valid.length ? valid : allDays
  })
  const update = (ids: number[]) => {
    choose(ids)
    trend.choose(ids)
  }
  const [hint, setHint] = useState<{
    date: number
    slot: number
    left: number
    top: number
    width: number
  } | null>(null)
  const [focused, focus] = useState({ date: 0, slot: 0 })
  const [detail, inspect] = useState({ date: 0, slot: 0 })
  const modal = useRef<HTMLDialogElement>(null)
  const chosen = useMemo(() => series.filter((d) => selected.includes(d.i)), [series, selected])
  const activeDate = focused.date === -1 || selected.includes(focused.date) ? focused.date : chosen[0].i
  const show = (date: number, slot: number, el: HTMLButtonElement) => {
    const rect = el.getBoundingClientRect()
    const width = Math.min(420, window.innerWidth - 24)
    const left =
      rect.right + 12 + width < window.innerWidth - 8 ? rect.right + 12 : Math.max(12, rect.left - width - 12)
    const center = rect.top + rect.height / 2
    const margin = Math.min(window.innerHeight / 2, 212)
    setHint({ date, slot, left, top: Math.max(margin, Math.min(center, window.innerHeight - margin)), width })
  }
  const close = () => setHint(null)
  useEffect(() => {
    if (!hint) return
    window.addEventListener('scroll', close, true)
    window.addEventListener('resize', close)
    return () => {
      window.removeEventListener('scroll', close, true)
      window.removeEventListener('resize', close)
    }
  }, [!!hint])

  const profile = useMemo(() => {
    const totals = slotNumbers.map((slot) => chosen.reduce((n, d) => n + d.buckets[slot].rows.length, 0))
    const observed = slotNumbers.map((slot) => chosen.some((d) => d.buckets[slot].observed))
    const summary = totals.map((n, slot) =>
      observed[slot]
        ? '共 ' + n + ' 次'
        : chosen.every((d) => d.buckets[slot].future)
          ? '未到时间'
          : '无记录',
    )
    const total = observed.some(Boolean) ? totals.reduce((a, b) => a + b, 0) : '—'
    const max = Math.max(...totals)
    const peak = totals.indexOf(max)
    const highest = Math.max(...chosen.flatMap((d) => d.buckets.map((b) => b.rows.length)))
    return { totals, summary, observed, total, max, peak, highest }
  }, [chosen])
  const open = (date: number, slot: number) => {
    inspect({ date, slot })
    close()
    modal.current?.showModal()
  }
  const aggregate = chosen.length > 1
  const focusCell = (date: number, slot: number, row: number) => ({
    tabIndex: date === activeDate && slot === focused.slot ? 0 : -1,
    'aria-describedby': hint?.slot === slot && hint.date === date ? 'ov-tooltip' : undefined,
    onMouseEnter: (e: MouseEvent<HTMLButtonElement>) => show(date, slot, e.currentTarget),
    onFocus: (e: FocusEvent<HTMLButtonElement>) => {
      focus({ date, slot })
      show(date, slot, e.currentTarget)
    },
    onBlur: close,
    onKeyDown: (e: KeyboardEvent<HTMLButtonElement>) => {
      if (e.key === 'Escape') close()
      if (!['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', 'Home', 'End'].includes(e.key)) return
      e.preventDefault()
      const column =
        e.key === 'Home'
          ? 0
          : e.key === 'End'
            ? 47
            : slot + Number(e.key === 'ArrowRight') - Number(e.key === 'ArrowLeft')
      const target = row + Number(e.key === 'ArrowDown') - Number(e.key === 'ArrowUp')
      const dest = target === -1 ? 'total' : chosen[target]?.key
      if (dest)
        e.currentTarget
          .closest('.ov-plot')
          ?.querySelector<HTMLButtonElement>('[data-date="' + dest + '"] [data-slot="' + column + '"]')
          ?.focus()
    },
    onClick: () => open(date, slot),
  })
  const singleToday = selected.length === 1 && selected[0] === 0
  return (
    <section className="card trend ov-trend">
      <div className="ov-head">
        <h2 title="以首次报错时间为准，按每 30 分钟统计">异常热力图</h2>
        <small className="ov-unit">每 30 分钟</small>
        <div className="ov-legend" role="group" aria-label="选择要展示的日期">
          {days.map((d) => {
            const checked = selected.includes(d.i)
            const only = checked && selected.length === 1
            return (
              <button
                key={d.key}
                className="ov-day"
                aria-pressed={checked}
                title={
                  d.key +
                  ' ' +
                  d.weekday +
                  (only ? ' · 至少保留一个日期' : checked ? ' · 隐藏这天的异常' : ' · 显示这天的异常')
                }
                aria-disabled={only}
                onClick={() => {
                  if (!only) update(checked ? selected.filter((i) => i !== d.i) : [...selected, d.i])
                }}
              >
                {d.label}
              </button>
            )
          })}
        </div>
        <button
          className="link"
          title={singleToday ? '重新显示最近七天' : '仅显示今天，可点日期单独增减'}
          onClick={() => update(singleToday ? allDays : [0])}
        >
          {singleToday ? '查看近 7 天' : '只看今天'}
        </button>
      </div>
      <div className="ov-scroll">
        <div
          className="ov-plot"
          style={{
            gridTemplateRows:
              'minmax(var(--bar),1.48fr) repeat(' + chosen.length + ',minmax(var(--cell),1fr)) 15px',
          }}
          role="group"
          aria-label="半小时异常次数。左右箭头切换时间，上下切换日期，回车查看明细"
          onMouseLeave={close}
        >
          <header className="ov-axis" data-date="total">
            <span title="所选日期每半小时累计的异常次数">{aggregate ? '累计' : '趋势'}</span>
            {profile.totals.map((n, slot) => (
              <button
                type="button"
                key={slot}
                className="ov-bar"
                data-slot={slot}
                aria-label={interval(slot) + '，' + profile.summary[slot] + '，查看明细'}
                data-column={hint?.slot === slot || undefined}
                data-peak={(!!n && n === profile.max) || undefined}
                {...focusCell(-1, slot, -1)}
              >
                {profile.observed[slot] && (
                  <i style={{ height: n ? Math.max(9, (n * 100) / profile.max) + '%' : '1px' }} />
                )}
              </button>
            ))}
            <strong title="所选日期异常总数">{profile.total}</strong>
          </header>
          {chosen.map((d, row) => (
            <div
              className="ov-row"
              key={d.key}
              data-date={d.key}
              data-today={d.i === 0 || undefined}
              role="group"
              aria-label={d.key + ' ' + d.weekday}
            >
              <span title={d.key + ' ' + d.weekday}>{d.i < 2 ? d.label : d.weekday}</span>
              {d.buckets.map((b, slot) => {
                const count = b.rows.length

                return (
                  <button
                    key={slot}
                    className="ov-slot"
                    data-slot={slot}
                    data-count={count}
                    data-kind={kind(b)}
                    data-level={Math.min(count, 4)}
                    data-column={hint?.slot === slot || undefined}
                    data-peak={(count > 0 && count === profile.highest) || undefined}
                    aria-label={d.key + ' ' + interval(slot) + ' · ' + status(b) + '，查看任务'}
                    {...focusCell(d.i, slot, row)}
                  >
                    {count > 99 ? '+' : count || ''}
                  </button>
                )
              })}
              <strong
                title={d.key + (d.buckets.some((b) => b.observed) ? ' 共 ' + d.total + ' 次异常' : ' 无记录')}
              >
                {d.buckets.some((b) => b.observed) ? d.total : '—'}
              </strong>
            </div>
          ))}

          <footer className="ov-times" aria-hidden="true">
            <span />
            <div>
              {[0, 6, 12, 18, 24, 30, 36, 42, 48].map((slot) => (
                <span key={slot} style={{ left: (100 * slot) / 48 + '%' }}>
                  {slotTime(slot)}
                </span>
              ))}
            </div>
          </footer>
        </div>
      </div>
      <div className="ov-key">
        {profile.max ? (
          <button
            type="button"
            className="ov-peak"
            onClick={() => open(-1, profile.peak)}
            title="按首次报错时间统计所选日期，每半小时累计。点击查看峰值明细"
          >
            <Activity size={15} />
            {aggregate ? '累计峰值' : '峰值'}
            <b>
              {slotTime(profile.peak)}–{slotTime(profile.peak + 1)}
            </b>
            <strong>{profile.max} 次</strong>
            <MoveUpRight size={13} />
          </button>
        ) : (
          <small>
            {chosen.some((d) => d.buckets.some((b) => b.observed)) ? '所选日期无异常' : '所选日期无记录'}
          </small>
        )}
        <div className="ov-scale">
          <span>
            <i data-kind="empty" />
            无记录
          </span>
          <span>
            <i data-kind="future" />
            未到时间
          </span>
          <span aria-label="每格异常次数，颜色越深次数越多">
            0
            <i data-kind="zero" title="有执行记录，无异常" />
            {[1, 2, 3, 4].map((n) => (
              <i key={n} data-level={n} title={n === 4 ? '4 次及以上' : n + ' 次'} />
            ))}
            4+ 次
          </span>
        </div>
      </div>
      {hint && (
        <div
          className="ov-tooltip"
          id="ov-tooltip"
          role="tooltip"
          style={{ left: hint.left, top: hint.top, width: hint.width }}
        >
          <div className="splitline">
            <b>
              {interval(hint.slot)} · {profile.summary[hint.slot]}
            </b>
            <span>点击查看明细</span>
          </div>
          {chosen.map((d) => {
            const bucket = d.buckets[hint.slot]
            return (
              <div className="ov-hit" data-active={hint.date === d.i} key={d.key}>
                <span>{d.key.slice(5)}</span>
                <b>{bucket.observed ? bucket.rows.length + ' 次' : '—'}</b>
                <span>{bucket.rows.length ? bucket.rows.map((r) => r.name).join('、') : status(bucket)}</span>
              </div>
            )
          })}
          {hint.slot === todaySlot && selected.includes(0) && (
            <small>今天统计至 {clock(now).slice(0, 5)}</small>
          )}
        </div>
      )}
      <dialog className="popup ov-detail" ref={modal} aria-label="半小时异常明细" onClose={close}>
        <header>
          <h2>{interval(detail.slot)} · 异常明细</h2>
          <button className="icon-btn" title="关闭时间段明细" onClick={() => modal.current?.close()}>
            <X size={18} />
          </button>
        </header>
        <div className="dialogtext">
          {[...chosen]
            .sort((a, b) => Number(b.i === detail.date) - Number(a.i === detail.date))
            .map((d) => {
              const bucket = d.buckets[detail.slot]
              return (
                <section key={d.key}>
                  <div className="splitline">
                    <b>
                      {d.key} {d.weekday}
                      {d.i === 0 && detail.slot === todaySlot ? ' · 截至 ' + clock(now).slice(0, 5) : ''}
                    </b>
                    {bucket.rows.length ? (
                      <button
                        className="link ov-drill"
                        title={'查看 ' + d.key + ' 此半小时的异常执行记录'}
                        onClick={() => {
                          modal.current?.close()
                          go(2, { exactDay: d.key, slot: detail.slot, state: '异常' })
                        }}
                      >
                        {bucket.rows.length} 次异常 <ArrowRight size={14} />
                      </button>
                    ) : (
                      <small>{status(bucket)}</small>
                    )}
                  </div>
                  {bucket.rows.map((r) => (
                    <div key={r.id} className="ov-record">
                      <small>
                        {clock(failureTime(r))} · {r.robot}
                      </small>
                      <span>{r.name}</span>
                    </div>
                  ))}
                </section>
              )
            })}
        </div>
      </dialog>
    </section>
  )
}

type Props = {
  live?: { now: number; last: string }
  trend: { days: number[]; choose: (ids: number[]) => void }
  scope: Scope
  setScope: (v: Scope) => void
  runs: Run[]
  errors: Run[]
  mark: (r: Run) => Mark
  activeRetries: Run[]
  canRun: boolean
  go: (
    n: number,
    v?: {
      date?: string
      exactDay?: string
      slot?: number
      view?: string
      state?: string
      status?: string
      search?: string
    },
  ) => void
  scan: () => void
  scanned: boolean
  busy: boolean
  render: (rows: Run[]) => ReactNode
}
export function Overview({
  live,
  trend,
  runs,
  errors,
  mark,
  activeRetries,
  canRun,
  scope,
  setScope,
  go,
  scan,
  scanned,
  busy,
  render,
}: Props) {
  const [q, search] = useState('')
  const now = live?.now ?? demoTime
  const recent = runs.filter((r) => r.time >= midnight(now) && r.time <= now)
  const pending = errors.filter((r) => mark(r) === '待处理')
  const count = (r: Run[]) => r.filter((x) => x.state === '异常').length
  const rate = (r: Run[]) => {
    const ok = r.filter((x) => x.state === '完成').length
    return (100 * ok) / (ok + count(r) || 1)
  }
  const total = count(recent)
  const detail = activeRetries.filter((r) =>
    [r.name, r.robot].join(' ').toLowerCase().includes(q.toLowerCase().trim()),
  )
  const ranges = Array.from({ length: Math.max(2, toHour(now) + 1) }, (_, i) =>
    recent.filter((r) => toHour(r.time) === i),
  )
  const metrics = [
    {
      label: '今日运行',
      count: recent.length,
      unit: '次',
      icon: Layers3,
      cls: 'blue',
      hint: '查看今日执行记录',
      open: () => go(2, { date: '今天' }),
      pts: ranges.map((x) => x.length),
    },
    {
      label: '运行成功率',
      count: recent.some((r) => r.state === '完成' || r.state === '异常') ? rate(recent).toFixed(2) : '—',
      unit: '%',
      icon: CircleCheck,
      cls: 'green',
      hint: '按原始执行统计，完成 ÷ 完成与异常合计。查看区间统计',
      open: () => go(3),
      pts: ranges.map(rate),
    },
    {
      label: '今日异常',
      count: total,
      unit: '次',
      icon: TriangleAlert,
      cls: 'red',
      hint: '含已解决与已归档的首次失败。查看原始执行',
      open: () => go(2, { date: '今天', state: '异常' }),
      pts: ranges.map(count),
    },
    {
      label: '待处理异常',
      count: pending.length,
      unit: '条',
      icon: Clock3,
      cls: 'orange',
      hint: '今日未移入回收站的待处理记录',
      open: () => go(1, { date: '今天', view: '全部异常', status: '待处理' }),
      pts: ranges.map((x) => x.filter((r) => r.state === '异常' && mark(r) === '待处理').length),
    },
  ]
  const labels = ['待处理', '已解决', '无需处理'] as const
  const colors = ['#ff9855', '#3678fc', '#c5d2ea']
  let offset = 0
  const slices = labels.map((label, i) => {
    const n = errors.filter((x) => mark(x) === label).length
    const pct = (100 * n) / (errors.length || 1)
    const s = { label, n, pct, offset, color: colors[i] }
    offset += pct
    return s
  })
  return (
    <div className="page dashboard">
      <div className="heading">
        <div>
          <h1>运行看板</h1>
          <p>
            <CalendarDays size={14} />
            {live ? new Date(now).toLocaleDateString('zh-CN', { dateStyle: 'full' }) : demoDate}
            <span className="middot">·</span>上次巡检{' '}
            {live ? live.last || '暂无记录' : scanned ? '16:20' : '16:10'}
          </p>
        </div>
        <div className="actions">
          <ScopeControl scope={scope} setScope={setScope} />
          <button className="btn" title="查看符合当前统计口径的执行记录" onClick={() => go(2)}>
            <Activity size={16} />
            执行记录
          </button>
          <button
            className="btn primary"
            onClick={scan}
            disabled={busy || !canRun}
            title={
              live
                ? '立即巡检真实影刀任务，跳过本轮排班和时间限制，遵循已保存的 AI 与重试设置'
                : '回放一次演示巡检，仅使用模拟数据'
            }
          >
            {busy ? <LoaderCircle className="spin" size={16} /> : <Play fill="currentColor" size={15} />}
            {busy ? '巡检中…' : '立即巡检'}
          </button>
        </div>
      </div>
      <div className="metrics">
        {metrics.map(({ label, icon: Icon, cls, unit, count, hint, pts, open }, i) => (
          <button key={label} className={'card metric ' + cls} title={hint} onClick={open}>
            <span>
              <em>
                <Icon size={17} />
              </em>
              {label}
            </span>
            <div>
              <b>{count}</b>
              <small>{unit}</small>
            </div>
            <Spark points={pts} i={i} />
          </button>
        ))}
      </div>
      <div className="charts">
        <FailureTrend trend={trend} runs={runs} go={go} now={now} />
        <section className="card breakdown">
          <div className="splitline">
            <h2>异常处理进度</h2>
            <button
              className="icon-btn"
              title="查看今日全部异常"
              onClick={() => go(1, { view: '全部异常', date: '今天' })}
            >
              <MoveUpRight size={18} />
            </button>
          </div>
          <div className="donuts">
            <div className="ring">
              <svg viewBox="0 0 112 112">
                <circle cx="56" cy="56" r="47" stroke="var(--soft)" strokeWidth="13" fill="none" />
                {slices.map(
                  (s) =>
                    s.n > 0 && (
                      <circle
                        key={s.label}
                        cx="56"
                        cy="56"
                        r="47"
                        pathLength="100"
                        strokeDasharray={Math.max(s.pct - (s.pct < 100 ? 1 : 0), 0) + ' 100'}
                        strokeDashoffset={-s.offset}
                        stroke={s.color}
                        strokeWidth="13"
                        fill="none"
                        transform="rotate(-90 56 56)"
                        onClick={() => go(1, { view: '全部异常', date: '今天', status: s.label })}
                      >
                        <title>
                          {s.label} {s.n} 条
                        </title>
                      </circle>
                    ),
                )}
              </svg>
              <div>
                <strong>{errors.length}</strong>
                <span>异常总数</span>
              </div>
            </div>
            <div className="ringlist">
              {slices.map((s) => (
                <button
                  key={s.label}
                  title={'查看今日' + s.label + '的异常'}
                  onClick={() => go(1, { view: '全部异常', date: '今天', status: s.label })}
                >
                  <i style={{ background: s.color }} />
                  {s.label}
                  <b>{s.n}</b>
                </button>
              ))}
            </div>
          </div>
          <div className="progressLine">
            今日已处理{' '}
            <span>
              {errors.length - pending.length} / {errors.length}
            </span>
            <b>{errors.length ? Math.round(100 * (1 - pending.length / errors.length)) + '%' : '—'}</b>
          </div>
        </section>
      </div>
      <section className="card focuslist">
        <div className="splitline">
          <div className="actions">
            <h2>重试中的异常</h2>
            <span className="num">{detail.length}</span>
          </div>
          <div className="actions">
            <label className="finder">
              <Search size={15} />
              <input
                type="search"
                title="搜索已受理、等待调度或运行中的重试"
                placeholder="搜索任务或机器人"
                value={q}
                onChange={(e) => search(e.target.value)}
              />
            </label>
            <button
              className="link"
              title="查看所有日期的重试中异常"
              onClick={() => go(1, { date: '全部日期', view: '全部异常', status: '重试中', search: q })}
            >
              查看全部
              <ArrowRight size={15} />
            </button>
          </div>
        </div>
        {render(detail)}
      </section>
    </div>
  )
}
