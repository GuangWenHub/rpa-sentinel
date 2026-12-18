import { useMemo, useState, useRef } from 'react'
import { ChevronDown, SlidersHorizontal, X, Search, ChevronRight } from 'lucide-react'
import { type Run, type Scope, read, remember } from './data'
import './stats.css'

const iso = (d: Date) => d.toISOString().slice(0, 10)
const day = (t: number) => iso(new Date(t + 8 * 3600000))
const shift = (s: string, days: number) => iso(new Date(Date.parse(s) + days * 86400000))
const monday = (s: string) => shift(s, -((new Date(s).getUTCDay() + 6) % 7))
const monthDays = (m: string) => new Date(Date.UTC(+m.slice(0, 4), +m.slice(5), 0)).getUTCDate()
const week = (s: string) => {
  const first = monday(s),
    year = shift(first, 3).slice(0, 4)
  return (
    year +
    '-W' +
    String(1 + (Date.parse(first) - Date.parse(monday(year + '-01-04'))) / 604800000).padStart(2, '0')
  )
}
const pct = (x: number) => (Number.isFinite(x) ? Number(x.toFixed(2)) + '%' : '—')
const options = ['剔除循环任务', '剔除高级任务', '已停止计为失败', '重试恢复计为成功']
let saved: number[] = read<number[]>('statsRules', [])
function Tabs({ labels, val, change }: { labels: string[]; val: number; change: (n: number) => void }) {
  return (
    <div className="st-tabs">
      {labels.map((x, i) => (
        <button key={x} title={'切换为' + x} aria-pressed={i === val} onClick={() => change(i)}>
          {x}
        </button>
      ))}
    </div>
  )
}

export default function Stats({
  notify,
  runs,
  open,
  initialScope,
}: {
  initialScope?: Scope
  notify: (s: string) => void
  runs: Run[]
  open: (r: Run) => void
}) {
  const today = day(Date.now()),
    current = today.slice(0, 7)
  const [mode, period] = useState(0),
    [rank, sort] = useState(0),
    [granularity, bucket] = useState(0)
  const [month, setMonth] = useState(current),
    [weekKey, setWeek] = useState(week(today))
  const [from, setFrom] = useState(shift(today, -29)),
    [to, setTo] = useState(today),
    [cal, setCal] = useState(current)
  const [rules, adjust] = useState(() =>
      initialScope
        ? [...(initialScope.excludeLoop ? [0] : []), ...(initialScope.excludeAdvanced ? [1] : [])]
        : saved,
    ),
    [query, search] = useState(''),
    [picked, select] = useState<string[]>([])
  const [popup, show] = useState(''),
    [title, setTitle] = useState(''),
    [limit, expand] = useState(50)
  const [detail, setDetail] = useState<Run[]>([]),
    dialog = useRef<HTMLDialogElement>(null)
  const names = useMemo(() => Array.from(new Set(runs.map((x) => x.name))).sort(), [runs])
  const candidates = names.filter((n) => n.toLowerCase().includes(query.trim().toLowerCase()))
  const weekStart = weekKey ? shift(monday(weekKey.slice(0, 4) + '-01-04'), (+weekKey.slice(-2) - 1) * 7) : ''
  const start = [month + '-01', weekStart, from][mode]
  const end = [month + '-' + monthDays(month), shift(weekStart, 6), to][mode]
  const valid = start && end && start <= end && end.slice(0, 4) <= '2100' && start.slice(0, 4) >= '2000'
  const pool = useMemo(
    () =>
      runs.filter(
        (r) =>
          (!picked.length || picked.includes(r.name)) &&
          !(rules.includes(0) && r.loop) &&
          !(rules.includes(1) && r.advanced),
      ),
    [runs, picked, rules],
  )
  const counted = (r: Run) =>
    (r.state === '异常' && !(r.recovered && rules.includes(3))) || (r.state === '已停止' && rules.includes(2))
      ? '失败'
      : r.state === '完成' || r.recovered
        ? '成功'
        : '其他'
  function summary(rows: Run[]) {
    let ok = 0,
      bad = 0
    for (const r of rows) {
      const s = counted(r)
      if (s === '成功') ok++
      if (s === '失败') bad++
    }
    return {
      rows,
      ok,
      bad,
      rate: (100 * ok) / (ok + bad),
      failure: (100 * bad) / (ok + bad),
      recovered: rows.filter((r) => r.recovered).length,
    }
  }
  const groups = useMemo(() => {
    const byName = new Map<string, Run[]>(),
      byDay = new Map<string, Run[]>(),
      active: Run[] = [],
      now: Run[] = []
    for (const r of pool) {
      const d = day(r.time)
      if (d === today) now.push(r)
      if (!valid || d < start || d > end) continue
      active.push(r)
      if (!byName.has(r.name)) byName.set(r.name, [])
      if (!byDay.has(d)) byDay.set(d, [])
      byName.get(r.name)!.push(r)
      byDay.get(d)!.push(r)
    }
    return { byName, byDay, active, now }
  }, [pool, start, end, today, valid])
  const all = summary(groups.active),
    now = summary(groups.now)
  const ranking = Array.from(groups.byName, ([name, rows]) => ({ name, ...summary(rows) }))
    .filter((r) => r.bad || r.recovered)
    .sort(
      (a, b) =>
        (rank ? b.bad - a.bad : b.failure - a.failure) ||
        b.bad - a.bad ||
        b.failure - a.failure ||
        a.name.localeCompare(b.name),
    )
  const metric = (r: typeof all) => (rank ? r.bad : r.failure)
  const calendar = Array.from({ length: monthDays(cal) }, (_, i) => {
    const d = shift(cal + '-01', i)
    return { d, ...summary(groups.byDay.get(d) ?? []) }
  })
  const max = Math.max(1, ...calendar.map((r) => r.bad))
  const trend = useMemo(() => {
    const map = new Map<string, Run[]>()
    if (!groups.active.length) return []
    const dates = Array.from(groups.byDay.keys()).sort()
    for (let d = dates[0]; d <= dates[dates.length - 1]; d = shift(d, 1)) {
      const key = [d, monday(d), d.slice(0, 7)][granularity]
      if (!map.has(key)) map.set(key, [])
      map.get(key)!.push(...(groups.byDay.get(d) || []))
    }
    return Array.from(map, ([key, rows]) => ({ key, ...summary(rows) }))
  }, [groups, granularity])
  const minY = Math.max(
    0,
    Math.floor(Math.min(95, ...trend.map((x) => (Number.isFinite(x.rate) ? x.rate : 100))) / 5) * 5 - 5,
  )
  const y = (rate: number) => 28 + ((100 - rate) * 132) / (100 - minY)
  const point = (i: number) => ((i + 0.5) * 100) / trend.length + '%'
  const periodTitle = (key: string) =>
    granularity === 1
      ? week(key) +
        ' 周 ' +
        (key < start ? start : key) +
        ' 至 ' +
        (shift(key, 6) > end ? end : shift(key, 6))
      : key
  function inspect(label: string, rows: Run[]) {
    setTitle(label)
    setDetail(rows)
    expand(50)
    dialog.current?.showModal()
  }
  const info = summary(detail)
  const changePeriod = (m: number) => {
    period(m)
    const date = [month, weekStart, from][m]
    if (date) setCal(date.slice(0, 7))
  }
  return (
    <div
      className="page st-root"
      onKeyDown={(e) => {
        if (e.key === 'Escape') show('')
      }}
    >
      <div className="heading">
        <div>
          <h1>运行统计</h1>
          <p>
            {valid ? start + ' 至 ' + end : '请检查日期范围'} · 北京时间 ·{' '}
            {rules.includes(3) ? '最终结果' : '原始执行'} · {rules.includes(2) ? '停止计失败' : '停止不计入'}
            {rules.includes(0) && ' · 排除循环'}
            {rules.includes(1) && ' · 排除高级'}
          </p>
        </div>
        <div className="actions st-tools">
          {popup && <div className="st-mask" onClick={() => show('')} />}
          <Tabs labels={['月度', '周度', '自定义']} val={mode} change={changePeriod} />
          {mode === 0 ? (
            <input
              type="month"
              value={month}
              min="2000-01"
              max="2100-12"
              title="选择完整自然月"
              onChange={(e) => {
                if (e.target.value) {
                  setMonth(e.target.value)
                  setCal(e.target.value)
                }
              }}
            />
          ) : mode === 1 ? (
            <input
              type="week"
              value={weekKey}
              title="选择周一至周日"
              onChange={(e) => {
                const k = e.target.value
                if (k) {
                  setWeek(k)
                  setCal(shift(monday(k.slice(0, 4) + '-01-04'), (+k.slice(-2) - 1) * 7 + 3).slice(0, 7))
                }
              }}
            />
          ) : (
            <>
              <input
                type="date"
                title="起始日期"
                value={from}
                onChange={(e) => {
                  setFrom(e.target.value)
                  if (e.target.value) setCal(e.target.value.slice(0, 7))
                }}
              />
              至<input type="date" title="结束日期" value={to} onChange={(e) => setTo(e.target.value)} />
            </>
          )}
          <button className="btn" title="搜索和多选 RPA" onClick={() => show('pick')}>
            {picked.length ? '已选 ' + picked.length + ' 个 RPA' : '全部 RPA'}
            <ChevronDown size={15} />
          </button>
          <button className="btn" title="设置当前演示统计口径" onClick={() => show('rules')}>
            <SlidersHorizontal size={15} />
            统计口径
          </button>
          {popup && (
            <div className="card st-pop">
              {popup === 'pick' ? (
                <>
                  <div className="st-flex">
                    <Search size={15} />
                    <input
                      autoFocus
                      placeholder="搜索 RPA 名称"
                      title="搜索只过滤候选，跨关键词保留勾选"
                      value={query}
                      onChange={(e) => search(e.target.value)}
                    />
                  </div>
                  <div className="st-list">
                    {candidates.map((n) => (
                      <label key={n}>
                        <input
                          type="checkbox"
                          title={n}
                          checked={picked.includes(n)}
                          onChange={() =>
                            select(picked.includes(n) ? picked.filter((x) => x !== n) : [...picked, n])
                          }
                        />
                        {n}
                      </label>
                    ))}
                    {!candidates.length && '没有匹配任务'}
                  </div>
                  <button className="btn ghost" title="统计全部任务" onClick={() => select([])}>
                    清空选择
                  </button>
                  <button className="btn primary" title="返回图表" onClick={() => show('')}>
                    完成 · {picked.length || '全部'}
                  </button>
                </>
              ) : (
                <>
                  <h3>统计口径</h3>
                  {options.map((label, i) => (
                    <label key={i}>
                      <input
                        title={label}
                        type="checkbox"
                        checked={rules.includes(i)}
                        onChange={() => {
                          saved = rules.includes(i) ? rules.filter((x) => x !== i) : [...rules, i]
                          adjust(saved)
                          remember('statsRules', saved)
                        }}
                      />
                      {label}
                    </label>
                  ))}
                  <button
                    className="btn primary"
                    title="仅影响本次演示"
                    onClick={() => {
                      show('')
                      notify('已更新本次演示的统计口径')
                    }}
                  >
                    完成
                  </button>
                </>
              )}
            </div>
          )}
        </div>
      </div>
      <div className="st-kpis card">
        {[
          ['区间成功率', pct(all.rate)],
          ['区间失败', all.bad],
          ['重试已恢复', all.recovered],
          ['今日成功率', pct(now.rate)],
          ['今日运行数', now.rows.length],
        ].map(([label, value], i) => (
          <button
            key={label}
            title="查看统计明细"
            onClick={() =>
              inspect(
                String(label),
                i >= 3
                  ? now.rows
                  : i === 1
                    ? all.rows.filter((r) => counted(r) === '失败')
                    : i === 2
                      ? all.rows.filter((r) => r.recovered)
                      : all.rows,
              )
            }
          >
            {label}
            <strong>{value}</strong>
          </button>
        ))}
      </div>
      <div className="st-split">
        <section className="card st-panel">
          <div className="st-flex">
            <h2>失败 RPA 排行</h2>
            <Tabs labels={['失败率', '失败次数']} val={rank} change={sort} />
          </div>
          <div className="st-rank">
            {ranking.map((r, i) => (
              <button
                key={r.name}
                title={
                  r.name +
                  ' · 失败 ' +
                  r.bad +
                  ' / ' +
                  (r.bad + r.ok) +
                  ' · 已恢复 ' +
                  r.recovered +
                  ' · 查看执行明细'
                }
                onClick={() => inspect(r.name, r.rows)}
              >
                <small>{String(i + 1).padStart(2, '0')}</small>
                <span>{r.name}</span>
                <b>
                  <i style={{ width: (100 * metric(r)) / (metric(ranking[0]) || 1) + '%' }} />
                </b>
                <strong>{rank ? r.bad : pct(r.failure)}</strong>
                <ChevronRight size={14} />
              </button>
            ))}
            {!ranking.length && <p>{all.rows.length ? '区间内无失败记录' : '区间内无样本'}</p>}
          </div>
        </section>
        <section className="card st-panel">
          <div className="st-flex">
            <h2>每日失败分布</h2>
            <input
              type="month"
              value={cal}
              title="查看所选统计区间内的月份"
              onChange={(e) => {
                if (e.target.value) setCal(e.target.value)
              }}
            />
          </div>
          <div className="st-grid">
            {'一二三四五六日'.split('').map((x) => (
              <small key={x}>{x}</small>
            ))}
            {calendar.map(({ d, rows, ok, bad, recovered }, i) => (
              <button
                key={d}
                title={
                  d +
                  (rows.length
                    ? ' · 成功 ' + ok + ' · 失败 ' + bad + ' · 已恢复 ' + recovered
                    : ' · 无样本或超出区间')
                }
                disabled={!rows.length}
                onClick={() => inspect(d, rows)}
                style={{
                  gridColumn: i ? undefined : ((new Date(d).getUTCDay() + 6) % 7) + 1,
                  background: rows.length
                    ? bad
                      ? 'color-mix(in srgb,var(--red) ' + (14 + (70 * bad) / max) + '%,var(--card))'
                      : 'color-mix(in srgb,var(--green) 15%,var(--card))'
                    : 'var(--soft)',
                  color: bad > max * 0.65 ? 'white' : undefined,
                }}
              >
                {i + 1}
                <b>{rows.length ? bad : '–'}</b>
              </button>
            ))}
          </div>
          <small>灰色无样本或超出范围 · 绿色零失败 · 红色越深失败越多</small>
        </section>
      </div>
      <section className="card st-panel">
        <div className="st-flex">
          <h2>成功率变化</h2>
          <span className="st-sub">
            成功 {all.ok.toLocaleString()} / {(all.ok + all.bad).toLocaleString()} · 未计入{' '}
            {all.rows.length - all.ok - all.bad}
          </span>
          <Tabs labels={['按日', '按周', '按月']} val={granularity} change={bucket} />
        </div>
        {!trend.length ? (
          <p>区间内无样本</p>
        ) : (
          <div className="st-plot">
            <div>
              {[100, (100 + minY) / 2, minY].map((v) => (
                <span key={v} style={{ top: y(v) }}>
                  {v}%
                </span>
              ))}
            </div>
            <div>
              <div style={{ minWidth: trend.length * 66 }}>
                <svg height={202} width="100%" aria-hidden="true">
                  {[28, 94, 160].map((v) => (
                    <line key={v} x1={0} x2="100%" y1={v} y2={v} stroke="var(--line)" strokeDasharray="4 4" />
                  ))}
                  {trend.map(
                    ({ key, rate }, i) =>
                      Number.isFinite(rate) && (
                        <g key={key}>
                          {i > 0 && Number.isFinite(trend[i - 1].rate) && (
                            <line
                              x1={point(i - 1)}
                              y1={y(trend[i - 1].rate)}
                              x2={point(i)}
                              y2={y(rate)}
                              stroke="var(--blue)"
                              strokeWidth={2.5}
                            />
                          )}
                          <circle
                            cx={point(i)}
                            cy={y(rate)}
                            r="4"
                            fill="var(--card)"
                            stroke="var(--blue)"
                            strokeWidth={2.5}
                          />
                        </g>
                      ),
                  )}
                </svg>
                {trend.map(({ key, rate, rows, ok, bad }, i) => (
                  <button
                    key={key}
                    title={periodTitle(key) + ' · 成功 ' + ok + ' · 失败 ' + bad + ' · 分母 ' + (ok + bad)}
                    disabled={!rows.length}
                    onClick={() => inspect(periodTitle(key), rows)}
                    style={{ left: point(i), width: 100 / trend.length + '%' }}
                  >
                    <strong style={{ top: Number.isFinite(rate) ? y(rate) - 25 : 130 }}>{pct(rate)}</strong>
                    {granularity === 1 ? week(key).slice(-3) : granularity === 2 ? key : key.slice(5)}
                  </button>
                ))}
              </div>
            </div>
          </div>
        )}
      </section>
      <dialog ref={dialog} className="st-modal">
        <div className="st-flex">
          <h2>{title}</h2>
          <button className="icon-btn" title="关闭执行明细" onClick={() => dialog.current?.close()}>
            <X size={18} />
          </button>
        </div>
        <p>
          共 {detail.length} 条 · 成功 {info.ok} · 失败 {info.bad} · 其他 {detail.length - info.ok - info.bad}{' '}
          · 重试已恢复 {info.recovered}
        </p>
        <div className="st-body">
          {detail.slice(0, limit).map((r) => (
            <div key={r.id}>
              <span>
                {day(r.time)} {new Date(r.time + 8 * 3600000).toISOString().slice(11, 16)}
              </span>
              <button
                className="st-task"
                title={r.state === '异常' ? '直接查看错误摘要' : '直接查看本次执行'}
                onClick={() => open(r)}
              >
                {r.name}
              </button>
              <span>{r.robot}</span>
              <span>{r.recovered ? '重试恢复' : r.state}</span>
              <strong
                style={{
                  color:
                    counted(r) === '失败'
                      ? 'var(--red)'
                      : counted(r) === '成功'
                        ? 'var(--green)'
                        : 'var(--muted)',
                }}
              >
                {counted(r)}
              </strong>
            </div>
          ))}
          {limit < detail.length && (
            <button className="btn" title="再加载 50 条" onClick={() => expand(limit + 50)}>
              加载更多
            </button>
          )}
        </div>
      </dialog>
    </div>
  )
}
