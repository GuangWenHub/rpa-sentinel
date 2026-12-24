import { useEffect, useRef, useState } from 'react'
import { ChevronDown, ChevronRight, RefreshCw, Search, SlidersHorizontal, Trash2, X } from 'lucide-react'
import type { ConsoleProps } from './LiveSettings'
import { peek, remember, pref, savePref, usePreference } from './viewCache'
import { postLocal } from './localClient'
import { clearViews, type CachePreview } from './LocalCache'
import './stats.css'
import './live-settings.css'

type Counts = {
  total: number
  success: number
  failure: number
  other: number
  denominator: number
  successRate: number | null
  historicalFailure: number
  recovered: number
}
type Task = Counts & { name: string; failureRate: number | null }
type Bucket = Counts & { label: string; start: string; end: string }
type Rules = {
  exclude_loops: boolean
  exclude_advanced: boolean
  retry_mode: 'attempts' | 'final'
  stopped_as_failure: boolean
}
type Report = {
  detailId?: string
  revision: string
  rules: Rules
  start: string
  end: string
  selectedRpas: string[]
  availableRpas: string[]
  summary: Counts
  today: Counts & { date: string }
  rankings: { rate: Task[]; count: Task[] }
  failureDetails: { rate: Task[]; count: Task[] }
  trends: { day: Bucket[]; week: Bucket[]; month: Bucket[] }
  excludedLoops: number
  excludedAdvanced: number
  invalidDates: number
  incompleteChainRecords: number
  coverageStart: string
  coverageEnd: string
}
type Interval = { start: string; end: string }
type StatsQuery = Interval & { mode: number; selected: string[] }
type Sample = {
  id: string
  name: string
  time: number
  robot: string
  state: string
  final: string
  duration: number | null
  outcome: string
  historicalFailure: number
  recovered: number
}
type Locate = { locate: (id: string) => void }
const iso = (date: Date) => date.toISOString().slice(0, 10)
const shift = (day: string, n: number) => iso(new Date(Date.parse(day) + n * 86400000))
const monday = (s: string) => shift(s, -((new Date(s).getUTCDay() + 6) % 7))
function weekCode(date: string) {
  const start = monday(date),
    year = shift(start, 3).slice(0, 4)
  const n = 1 + (Date.parse(start) - Date.parse(monday(year + '-01-04'))) / 604800000
  return year + '-W' + String(n).padStart(2, '0')
}
const daysInMonth = (m: string) => new Date(Date.UTC(+m.slice(0, 4), +m.slice(5), 0)).getUTCDate()
const percent = (n: number | null) => (n === null ? '—' : n + '%')
const hint = (r: Counts) =>
  '成功 ' + r.success + ' · 失败 ' + r.failure + ' · 分母 ' + r.denominator + ' · 已恢复 ' + r.recovered
const errorText = (e: unknown) => (e instanceof Error ? e.message : '读取统计失败，请重试。')
function period(mode: number, month: string, week: string, from: string, to: string): Interval | null {
  if (mode === 0) {
    if (!/^(20\d\d|2100)-\d\d$/.test(month)) return null
    return { start: month + '-01', end: month + '-' + daysInMonth(month) }
  }
  if (mode === 1) {
    if (!/^(20\d\d|2100)-W\d\d$/.test(week)) return null
    const start = shift(monday(week.slice(0, 4) + '-01-04'), (+week.slice(-2) - 1) * 7)
    return weekCode(start) === week ? { start, end: shift(start, 6) } : null
  }
  return from && to && from <= to ? { start: from, end: to } : null
}

function Tabs({ items, value, set }: { items: string[]; value: number; set: (n: number) => void }) {
  return (
    <div className="st-tabs">
      {items.map((label, i) => (
        <button key={label} title={'切换到' + label} aria-pressed={value === i} onClick={() => set(i)}>
          {label}
        </button>
      ))}
    </div>
  )
}

function Trend({ report, open }: { report: Report; open: (title: string, item: Counts) => void }) {
  const [unit, set] = usePreference('statsUnit', 0)
  const series = report.trends[(['day', 'week', 'month'] as const)[unit]]
  const rates = series.flatMap((r) => (r.successRate === null ? [] : [r.successRate]))
  const min = Math.max(0, Math.min(90, Math.floor(Math.min(...rates) / 10) * 10 - 10))
  const point = (i: number) => ((i + 0.5) * 100) / series.length + '%'
  const y = (value: number) => 28 + ((100 - value) * 132) / (100 - min)
  return (
    <section className="card st-panel">
      <div className="st-flex">
        <h2>成功率变化</h2>
        <small>{hint(report.summary)}</small>
        <Tabs items={['按日', '按周', '按月']} value={unit} set={set} />
      </div>
      {!rates.length ? (
        <p>区间内没有可计算成功率的样本</p>
      ) : (
        <div className="st-plot">
          <div>
            {[100, (100 + min) / 2, min].map((n) => (
              <span key={n} style={{ top: y(n) }}>
                {n}%
              </span>
            ))}
          </div>
          <div>
            <div style={{ minWidth: series.length * 70 }}>
              <svg height="202" width="100%" aria-hidden="true">
                {[28, 94, 160].map((n) => (
                  <line key={n} x1={0} x2="100%" y1={n} y2={n} stroke="var(--line)" strokeDasharray="4 4" />
                ))}
                {series.map(({ label, successRate }, i) => {
                  const previous = series[i - 1]?.successRate
                  return (
                    successRate !== null && (
                      <g key={label}>
                        {previous != null && (
                          <line
                            x1={point(i - 1)}
                            y1={y(previous)}
                            x2={point(i)}
                            y2={y(successRate)}
                            stroke="var(--blue)"
                            strokeWidth={2.5}
                          />
                        )}
                        <circle
                          cx={point(i)}
                          cy={y(successRate)}
                          r={4}
                          fill="var(--card)"
                          stroke="var(--blue)"
                          strokeWidth={2.5}
                        />
                      </g>
                    )
                  )
                })}
              </svg>
              {series.map((r, i) => {
                const label = r.start === r.end ? r.start : r.start + ' 至 ' + r.end
                return (
                  <button
                    key={r.label}
                    title={label + ' · ' + hint(r)}
                    disabled={!r.total}
                    onClick={() => open(label, r)}
                    style={{ left: point(i), width: 100 / series.length + '%' }}
                  >
                    <strong style={{ top: r.successRate === null ? 130 : y(r.successRate) - 25 }}>
                      {percent(r.successRate)}
                    </strong>
                    {unit === 0 ? r.label.slice(5) : unit === 1 ? r.label.slice(-3) : r.label}
                  </button>
                )
              })}
            </div>
          </div>
        </div>
      )}
    </section>
  )
}

function Daily({ report, open }: { report: Report; open: (label: string, item: Counts) => void }) {
  const [month, pick] = useState(report.start.slice(0, 7))
  const days = new Map(report.trends.day.map((r) => [r.start, r]))
  const max = Math.max(1, ...report.trends.day.filter((r) => r.start.startsWith(month)).map((r) => r.failure))
  return (
    <section className="card st-panel">
      <div className="st-flex">
        <h2>每日失败分布</h2>
        <input
          type="month"
          aria-label="热力图月份"
          title="显示区间内某个月的每日失败次数"
          min={report.start.slice(0, 7)}
          max={report.end.slice(0, 7)}
          value={month}
          onChange={(e) => {
            const m = e.target.value
            if (m >= report.start.slice(0, 7) && m <= report.end.slice(0, 7)) pick(m)
          }}
        />
      </div>
      <div className="st-grid">
        {'一二三四五六日'.split('').map((d) => (
          <small key={d}>{d}</small>
        ))}
        {Array.from({ length: daysInMonth(month) }, (_, i) => {
          const day = month + '-' + String(i + 1).padStart(2, '0')
          const row = days.get(day)
          const count = row?.failure || 0
          return (
            <button
              key={day}
              disabled={!row?.total}
              title={day + ' · ' + (row?.total ? hint(row) : '无样本或超出区间')}
              onClick={() => row && open(day, row)}
              style={{
                gridColumn: i ? undefined : ((new Date(day).getUTCDay() + 6) % 7) + 1,
                background: !row?.total
                  ? 'var(--soft)'
                  : count
                    ? 'color-mix(in srgb,var(--red) ' + (14 + (70 * count) / max) + '%,var(--card))'
                    : 'color-mix(in srgb,var(--green) 15%,var(--card))',
                color: count > max * 0.65 ? 'white' : undefined,
              }}
            >
              {i + 1}
              <b>{row?.total ? count : '–'}</b>
            </button>
          )
        })}
      </div>
      <small>灰色无样本或超出范围 · 绿色零失败 · 红色越深失败越多</small>
    </section>
  )
}

function DetailRows({ label, row, report, locate }: { label: string; row: Counts; report: Report } & Locate) {
  const [offset, turn] = useState(0)
  const [match, select] = useState(
    label.startsWith('区间失败 · ') ? 'failure' : label.startsWith('重试已恢复 · ') ? 'recovered' : '',
  )
  const [snapshot, show] = useState<{ rows: Sample[]; total: number }>()
  const [error, warn] = useState('')
  const today = row === report.today
  const start = today ? report.today.date : 'start' in row ? row.start : report.start
  const end = today ? report.today.date : 'end' in row ? row.end : report.end
  const name = 'name' in row ? row.name : ''
  const id = report.detailId
  useEffect(() => {
    if (!id) return
    let active = true
    warn('')
    show(undefined)
    postLocal<{ rows: Sample[]; total: number }>('stats-detail', {
      detailId: id,
      offset,
      start,
      end,
      name,
      outcome: match,
    })
      .then((r) => {
        if (active) show(r)
      })
      .catch((e) => {
        if (active) warn(errorText(e))
      })
    return () => {
      active = false
    }
  }, [start, end, name, id, offset, match])
  return (
    <>
      <div className="st-flex ls-paging">
        <select
          title="按本次统计结果筛选执行明细"
          value={match}
          onChange={(e) => {
            turn(0)
            select(e.target.value)
          }}
        >
          <option value="">全部执行</option>
          <option value="failure">失败</option>
          <option value="success">成功</option>
          <option value="recovered">重试已恢复</option>
          <option value="other">未计入分母</option>
        </select>
        <small>{snapshot ? '共 ' + snapshot.total + ' 条 · 每页 50 条' : '执行明细'}</small>
        <button className="btn" disabled={!offset} onClick={() => turn(offset - 50)}>
          上一页
        </button>
        <button
          className="btn"
          disabled={!snapshot || offset + 50 >= snapshot.total}
          onClick={() => turn(offset + 50)}
        >
          下一页
        </button>
      </div>
      <div className="st-body" key={offset + match}>
        {error ||
          (!id
            ? '本机图表快照暂无明细，请刷新统计。'
            : !snapshot
              ? '正在读取明细…'
              : !snapshot.total
                ? '没有符合条件的执行记录'
                : '')}
        {snapshot?.rows.map((r) => (
          <div key={r.id}>
            <span>{new Date(r.time + 28800000).toISOString().slice(0, 16).replace('T', ' ')}</span>
            <button className="st-task" onClick={() => locate(r.id)} title={r.name + ' · 定位本次执行'}>
              {r.name}
            </button>
            <span title={r.robot}>{r.robot || '—'}</span>
            <span
              title={
                '最新状态 ' +
                r.final +
                ' · 曾失败 ' +
                r.historicalFailure +
                ' 次' +
                (r.duration != null ? ' · 执行 ' + r.duration + ' 秒' : '')
              }
            >
              {r.recovered ? '已恢复 ×' + r.recovered : r.state}
            </span>
            <strong
              style={{
                color:
                  r.outcome === 'failure'
                    ? 'var(--red)'
                    : r.outcome === 'success'
                      ? 'var(--green)'
                      : 'var(--muted)',
              }}
            >
              {r.outcome === 'failure' ? '失败' : r.outcome === 'success' ? '成功' : '其他'}
            </strong>
          </div>
        ))}
      </div>
    </>
  )
}

function Charts({ report, locate }: { report: Report } & Locate) {
  const [sort, order] = usePreference('statsOrder', 0)
  const [detail, setDetail] = useState<{ label: string; row: Counts }>()
  const dialog = useRef<HTMLDialogElement>(null)
  const open = (label: string, row: Counts) => {
    setDetail({ label, row })
    dialog.current?.showModal()
  }
  const by = sort ? 'count' : 'rate'
  const rows = report.rankings[by]
  const metric = (r: Task) => (sort ? r.failure : r.failureRate || 0)
  const maximum = rows.length ? metric(rows[0]) || 1 : 1
  const kpis: [string, string | number, Counts][] = [
    ['区间成功率', percent(report.summary.successRate), report.summary],
    ['区间失败', report.summary.failure, report.summary],
    ['重试已恢复', report.summary.recovered, report.summary],
    ['今日成功率', percent(report.today.successRate), report.today],
    ['今日运行数', report.today.total, report.today],
  ]
  return (
    <>
      <div className="st-kpis card">
        {kpis.map(([label, n, item]) => (
          <button
            key={label}
            title={hint(item)}
            onClick={() =>
              open(
                label +
                  ' · ' +
                  (item === report.today ? report.today.date : report.start + ' 至 ' + report.end),
                item,
              )
            }
          >
            {label}
            <strong>{n}</strong>
          </button>
        ))}
      </div>
      <div className="st-split">
        <section className="card st-panel">
          <div className="st-flex">
            <h2>失败 RPA 排行</h2>
            <Tabs items={['失败率', '失败次数']} value={sort} set={order} />
          </div>
          <div className="st-rank">
            {rows.map((r, i) => (
              <button key={r.name} title={r.name + ' · ' + hint(r)} onClick={() => open(r.name, r)}>
                <small>{String(i + 1).padStart(2, '0')}</small>
                <span>{r.name}</span>
                <b>
                  <i style={{ width: (metric(r) * 100) / maximum + '%' }} />
                </b>
                <strong>{sort ? r.failure : percent(r.failureRate)}</strong>
                <ChevronRight size={14} />
              </button>
            ))}
            {!rows.length && <p>{report.summary.total ? '区间内无失败记录' : '区间内无样本'}</p>}
          </div>
          {!!report.failureDetails[by].length && (
            <details className="ls-detail">
              <summary title="显示全部失败及曾经失败后已恢复的 RPA">
                查看全部失败明细 · {report.failureDetails[by].length}
              </summary>
              <div className="ls-list">
                {report.failureDetails[by].map((r) => (
                  <button key={r.name} title={hint(r)} onClick={() => open(r.name, r)}>
                    <span>{r.name}</span>
                    <small>
                      失败 {r.failure} · 曾失败 {r.historicalFailure} · 已恢复 {r.recovered}
                    </small>
                  </button>
                ))}
              </div>
            </details>
          )}
        </section>
        <Daily key={report.start + '-' + report.end} report={report} open={open} />
      </div>
      <Trend report={report} open={open} />
      <p className="ls-meta">
        本地记录 {report.coverageStart || '—'} 至 {report.coverageEnd || '—'} · 已剔除循环{' '}
        {report.excludedLoops}、高级任务 {report.excludedAdvanced} · 日期无效 {report.invalidDates} ·
        缺失根执行 {report.incompleteChainRecords}
      </p>
      <dialog className="st-modal ls-summary" ref={dialog} onClose={() => setDetail(undefined)}>
        <div className="st-flex">
          <h2>{detail?.label}</h2>
          <button className="icon-btn" title="关闭统计明细" onClick={() => dialog.current?.close()}>
            <X size={18} />
          </button>
        </div>
        {detail && (
          <>
            <p>{hint(detail.row)}</p>
            <div className="ls-facts">
              {Object.entries({
                运行数: detail.row.total,
                成功率: percent(detail.row.successRate),
                失败次数: detail.row.failure,
                未计入分母: detail.row.other,
                曾失败执行: detail.row.historicalFailure,
                已恢复执行: detail.row.recovered,
              }).map(([name, n]) => (
                <div key={name}>
                  <small>{name}</small>
                  <b>{n}</b>
                </div>
              ))}
            </div>
            <p>
              按执行证据计算。人工标为已解决不会改变成功率。已恢复按失败执行计数，合并后同一行可含多次恢复。
            </p>
            <DetailRows key={detail.label} {...detail} report={report} locate={locate} />
          </>
        )}
      </dialog>
    </>
  )
}

export function LiveStats({ api, notify, locate }: ConsoleProps & Locate) {
  const today = iso(new Date(Date.now() + 28800000))
  const initial = useRef(
    pref<StatsQuery>('statsQuery', { mode: 0, ...period(0, today.slice(0, 7), '', '', '')!, selected: [] }),
  ).current
  const [mode, setMode] = useState(initial.mode)
  const [month, setMonth] = useState(initial.start.slice(0, 7))
  const [week, setWeek] = useState(weekCode(initial.mode === 1 ? initial.start : today))
  const [from, setFrom] = useState(initial.mode === 2 ? initial.start : today.slice(0, 7) + '-01')
  const [to, setTo] = useState(initial.mode === 2 ? initial.end : today)
  const [request, setRequest] = useState(() => ({
    start: initial.start,
    end: initial.end,
    selected: initial.selected,
  }))
  const [report, store] = useState(() => peek<Report>('stats', request))
  const [query, search] = useState('')
  const [selected, pick] = useState<string[]>(initial.selected)
  const [rules, setRules] = useState<Rules>()
  const [popup, show] = useState<'rules' | 'pick' | ''>('')
  const [cache, setCache] = useState<CachePreview>()
  const [busy, wait] = useState(false)
  const [error, warn] = useState('')
  const interval = period(mode, month, week, from, to)

  const matches = (report?.availableRpas || []).filter((name) =>
    name.toLowerCase().includes(query.toLowerCase().trim()),
  )
  const selectChanged = JSON.stringify(selected) !== JSON.stringify(request.selected)
  const changed = selectChanged || interval?.start !== request.start || interval?.end !== request.end
  useEffect(() => {
    let active = true
    wait(true)
    warn('')
    api<Report>('stats', request)
      .then((r) => {
        if (active) {
          remember('stats', request, r)
          store(r)
          setRules(r.rules)
        }
      })
      .catch((e) => {
        if (active) warn(errorText(e))
      })
      .finally(() => {
        if (active) wait(false)
      })
    return () => {
      active = false
    }
  }, [request])
  function apply() {
    if (!interval) return
    show('')
    savePref('statsQuery', { mode, ...interval, selected })
    setRequest({ ...interval, selected })
  }
  async function saveRules() {
    if (!report || !rules || busy) return
    wait(true)
    warn('')
    try {
      await api('stats-rules', { revision: report.revision, rules })
      notify('统计口径已保存')
      apply()
    } catch (e) {
      warn(errorText(e))
      show('')
    } finally {
      wait(false)
    }
  }
  async function clear() {
    if (busy) return
    wait(true)
    warn('')
    try {
      if (!cache) {
        setCache(await api<CachePreview>('cache-preview', { groups: ['statistics'] }))
        return
      }
      const result = await clearViews(cache)
      store({ ...report!, detailId: undefined })
      notify('已清理 ' + result.cleared + ' 份统计缓存，保留执行证据。')
      setCache(undefined)
    } catch (e) {
      warn(errorText(e))
      show('')
      setCache(undefined)
    } finally {
      wait(false)
    }
  }
  return (
    <div className="page st-root ls-stats">
      <div className="heading">
        <div>
          <h1>运行统计</h1>
          <p>
            {interval ? interval.start + ' 至 ' + interval.end : '请填写有效日期范围'} ·{' '}
            {selected.length ? '已选 ' + selected.length + ' 个 RPA' : '不勾选即统计全部'}
          </p>
        </div>
        <div className="actions st-tools">
          {popup && <div className="st-mask" onClick={() => !busy && show('')} />}
          <Tabs items={['月度', '周度', '自定义']} value={mode} set={setMode} />
          {mode === 0 ? (
            <input
              type="month"
              title="选择完整自然月"
              min="2000-01"
              max="2100-12"
              value={month}
              onChange={(e) => setMonth(e.target.value)}
            />
          ) : mode === 1 ? (
            <input
              type="week"
              title="选择 ISO 周，周一到周日"
              value={week}
              onChange={(e) => setWeek(e.target.value)}
            />
          ) : (
            <>
              <input type="date" title="起始日期" value={from} onChange={(e) => setFrom(e.target.value)} />至
              <input type="date" title="结束日期" value={to} onChange={(e) => setTo(e.target.value)} />
            </>
          )}
          <button
            className="btn"
            title="按关键词搜索并多选 RPA"
            disabled={!report || busy}
            onClick={() => show('pick')}
          >
            {selected.length ? '已选 ' + selected.length + ' 个 RPA' : '全部 RPA'}
            <ChevronDown size={15} />
          </button>
          <button
            className="btn"
            title="配置统计口径或清理派生缓存"
            disabled={!report || busy}
            onClick={() => {
              setRules(report?.rules)
              setCache(undefined)
              show('rules')
            }}
          >
            <SlidersHorizontal size={15} />
            统计口径
          </button>
          <button
            className="btn primary"
            title="按所选时段和任务重新计算统计"
            disabled={!interval || busy}
            onClick={apply}
          >
            <RefreshCw size={15} />
            {busy ? '处理中…' : changed ? '查询' : '刷新'}
          </button>
          {popup && (
            <div
              className="card st-pop"
              onKeyDown={(e) => {
                if (e.key === 'Escape' && !busy) show('')
              }}
            >
              {popup === 'pick' ? (
                <>
                  <div className="st-flex">
                    <Search size={15} />
                    <input
                      autoFocus
                      type="search"
                      title="搜索只筛选候选，不会清空其他勾选"
                      placeholder="搜索 RPA 名称"
                      value={query}
                      onChange={(e) => search(e.target.value)}
                    />
                  </div>
                  <div className="st-list">
                    {matches.map((name) => (
                      <label key={name}>
                        <input
                          type="checkbox"
                          title={name}
                          checked={selected.includes(name)}
                          onChange={(e) =>
                            pick(e.target.checked ? [...selected, name] : selected.filter((n) => n !== name))
                          }
                        />
                        {name}
                      </label>
                    ))}
                    {!matches.length && '没有匹配任务'}
                  </div>
                  <button className="btn" title="清空选择后查询所有 RPA" onClick={() => pick([])}>
                    清空选择
                  </button>
                  <button
                    className="btn primary"
                    title="立即查询已选任务"
                    disabled={!interval}
                    onClick={apply}
                  >
                    查询 · {selected.length || '全部'}
                  </button>
                </>
              ) : (
                rules && (
                  <>
                    <h3>统计口径</h3>
                    {(
                      [
                        ['exclude_loops', '剔除循环任务'],
                        ['exclude_advanced', '剔除高级任务'],
                        ['stopped_as_failure', '已停止计为失败'],
                      ] as const
                    ).map(([k, label]) => (
                      <label key={k}>
                        <input
                          type="checkbox"
                          disabled={busy}
                          title={label}
                          checked={rules[k]}
                          onChange={(e) => setRules({ ...rules, [k]: e.target.checked })}
                        />
                        {label}
                      </label>
                    ))}
                    <label>
                      <input
                        type="checkbox"
                        disabled={busy}
                        title="合并明确关联的重试链，以原执行触发日归组并按最新状态判断"
                        checked={rules.retry_mode === 'final'}
                        onChange={(e) =>
                          setRules({ ...rules, retry_mode: e.target.checked ? 'final' : 'attempts' })
                        }
                      />
                      重试恢复计为成功
                    </label>
                    <small>关闭时按原始执行计数，曾失败的执行仍计为失败。</small>
                    <div className="ls-buttons">
                      <button
                        className="btn"
                        title="取消本次口径修改"
                        disabled={busy}
                        onClick={() => show('')}
                      >
                        取消
                      </button>
                      <button
                        className="btn primary"
                        title="保存统计口径并重新计算"
                        disabled={busy || !interval}
                        onClick={saveRules}
                      >
                        保存并查询
                      </button>
                    </div>
                    <div className="ls-cache">
                      {cache && (
                        <p>
                          共 {cache.groups.statistics.count}{' '}
                          份统计缓存。清理后保留原始执行、历史证据和巡检进度。
                        </p>
                      )}
                      <button
                        className="link"
                        title="仅清理统计快照，先预览再确认"
                        disabled={busy || cache?.groups.statistics.count === 0}
                        onClick={clear}
                      >
                        <Trash2 size={14} />
                        {cache ? '确认清理统计缓存' : '预览并清理统计缓存'}
                      </button>
                    </div>
                  </>
                )
              )}
            </div>
          )}
        </div>
      </div>
      {error && (
        <div role="alert" className="cfg-error">
          {error} 请刷新后重新查询。
        </div>
      )}
      {busy && !report && <p role="status">正在核对本地执行与重试记录…</p>}
      {report && (
        <>
          <div className="ls-summary-line">
            {changed || busy || error ? '当前图表仍显示上次查询 · ' : ''}
            {report.start} 至 {report.end} ·{' '}
            {report.selectedRpas.length ? report.selectedRpas.length + ' 个 RPA' : '全部 RPA'} ·{' '}
            {report.rules.retry_mode === 'final' ? '按最终结果' : '按原始执行'}
            {report.rules.exclude_loops ? ' · 剔除循环' : ''}
            {report.rules.exclude_advanced ? ' · 剔除高级' : ''}
            {report.rules.stopped_as_failure ? ' · 已停止计失败' : ''}
          </div>
          <Charts key={report.detailId} report={report} locate={locate} />
        </>
      )}
    </div>
  )
}
