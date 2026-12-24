import { useEffect, useRef, useState } from 'react'
import { useVirtualizer } from '@tanstack/react-virtual'
import {
  ArrowRight,
  Clock3,
  History,
  PencilLine,
  Play,
  Search,
  Sparkles,
  Undo2,
  X,
  PlugZap,
  RefreshCw,
} from 'lucide-react'
import { postLocal } from './localClient'
import { peek, remember } from './viewCache'
import './plans.css'
import './live-plans.css'

type Field = {
  id: number
  name: string
  wait: boolean
  current: string
  minutes: number
  valid: boolean
  formula: number | null
  ai: number | null
  checked: boolean
  draft: string
  source: string
  edited: boolean
  adopted: boolean
  count: number | null
  days: number | null
  category: number
  reason: string
  note: string
  changed: boolean
}
type Plan = { id: string; name: string; enabled: boolean; fields: Field[] }
type Change = { plan: string; field: string; wait: boolean; before: string; after: string; source: string }
type Batch = { id: string; at: string; undo: string }
type Review = { text: string; changes: Change[] }
type Preview = { token: string; omitted: number; skipped: string[]; undo: string; changes: Change[] }
type Notice = { id: string; title: string; text: string }
type State = {
  version: string
  active: string
  elapsed: number
  busy: boolean
  idle: boolean
  writing: boolean
  connected: boolean
  renew: boolean
  pairing: boolean
  restricted: boolean
  reading: boolean
  canStop: boolean
  valid: boolean
  writable: boolean
  canCalculate: boolean
  salvage: boolean
  status: Record<string, string>
  notice: Notice | null
  preview: Preview | null
  groups: Plan[]
  advanced: { name: string; id: string }[]
}
type Ref = [string, number]
type Params = Record<string, unknown>
type Panel = 'history-report' | 'samples' | 'prompt' | 'ledger' | 'batch' | 'edit' | 'preview' | 'notice'
const tabs = ['已启用', '已停用', '高级任务']
const categories = [
  '全部结果',
  '已有建议',
  '无法推荐',
  '历史或公式未完成',
  'AI 未完成',
  'AI 建议人工复核',
  '已拟写',
]
const kinds = ['全部字段', '仅执行时间', '仅等待时间']
const steps = [
  ['plans', 'plan', '读取计划'],
  ['history', 'history', '核对历史'],
  ['formula', 'formula', '计算公式'],
  ['ai', 'ai', 'AI 分析'],
]
const label = (n: number | null) => (n ? n + ' 分钟' : '—')
const isReady = (f: Field) => f.category !== 3 && f.formula !== null
const adoptable = (f: Field) =>
  f.valid && f.checked && !f.edited && isReady(f) && (f.ai ?? f.formula ?? 0) > f.minutes
const refs = (plans: Plan[]) => plans.flatMap((g) => g.fields.map((f) => [g.id, f.id] as Ref))
const errorText = (error: unknown) =>
  error instanceof Error ? error.message : '计划操作失败，请刷新后再试。'

type HistoricalReport = {
  summary: string
  rows: {
    plan: string
    field: string
    count: number
    days: number
    wait: boolean
    formula: number | null
    matched: boolean
    ai: number | null
    reason: string
  }[]
}

function HistoryReport({ report }: { report: HistoricalReport }) {
  const [query, search] = useState('')
  const [type, kind] = useState('0')
  const [result, select] = useState('all')
  const term = query.trim().toLowerCase()
  const rows = report.rows.filter(
    (r) =>
      (r.plan + ' ' + r.field).toLowerCase().includes(term) &&
      (type === '0' || r.wait === (type === '2')) &&
      (result === 'all' ||
        (result === 'formula' && r.formula !== null) ||
        (result === 'ai' && r.matched) ||
        (result === 'review' && r.matched && !r.ai) ||
        (result === 'short' && !r.formula) ||
        (result === 'unknown' && r.formula && !r.matched)),
  )
  return (
    <div className="lp-history">
      <p>{report.summary}</p>
      <div className="lp-history-filters">
        <input
          type="search"
          placeholder="搜索历史计划或应用"
          aria-label="搜索历史计划或应用"
          title="仅筛选本地恢复记录"
          value={query}
          onChange={(e) => search(e.target.value)}
        />
        <select
          aria-label="恢复字段"
          title="选择等待或执行时间"
          value={type}
          onChange={(e) => kind(e.target.value)}
        >
          {kinds.map((s, i) => (
            <option key={s} value={i}>
              {s}
            </option>
          ))}
        </select>
        <select
          aria-label="恢复结果"
          title="按可核实的结果筛选"
          value={result}
          onChange={(e) => select(e.target.value)}
        >
          <option value="all">全部结果</option>
          <option value="formula">已有公式</option>
          <option value="ai">已匹配 AI</option>
          <option value="review">建议人工复核</option>
          <option value="unknown">AI 待核实</option>
          <option value="short">样本不足</option>
        </select>
        <span role="status">{rows.length} 项</span>
      </div>
      <div className="lp-history-list" key={JSON.stringify([term, type, result])}>
        {!rows.length && <p>没有匹配的恢复记录</p>}
        {rows.map((r, i) => (
          <article key={i}>
            <strong>{r.plan}</strong>
            <span>
              {r.field} · {r.days} 天 · {r.count} 条样本
            </span>
            <div>
              {r.formula ? '公式 ' + label(r.formula) : '样本不足 5 条'}
              {r.formula && (
                <b>{r.matched ? (r.ai ? 'AI 建议 ' + label(r.ai) : 'AI 建议人工复核') : 'AI 待核实'}</b>
              )}
            </div>
            {r.reason && <p>{r.reason}</p>}
          </article>
        ))}
      </div>
    </div>
  )
}

export function LivePlans({ notify }: { notify: (message: string) => void }) {
  const [data, set] = useState<State | undefined>(() => peek<State>('plans', {}))
  const [pending, working] = useState(false),
    [stale, fault] = useState(true)
  const [error, fail] = useState(''),
    [renew, toggleRenew] = useState(false),
    [ai, toggleAI] = useState(false)
  const [tab, switchTab] = useState(0),
    [term, search] = useState(''),
    [category, filter] = useState(0),
    [kind, limit] = useState(0)
  const [panel, show] = useState<Panel>(),
    [input, edit] = useState(''),
    [title, caption] = useState('')
  const [targets, focus] = useState<Ref[]>([]),
    [allowNone, allow] = useState(false)
  const [history, restore] = useState<HistoricalReport>()
  function showHistory() {
    void request<HistoricalReport>('salvage', {}, (report) => {
      restore(report)
      caption('历史恢复记录 · 只读')
      show('history-report')
    })
  }
  const [batches, log] = useState<Batch[]>([]),
    [batch, choose] = useState<Batch>(),
    [review, details] = useState<Review>()
  const [indices, select] = useState<number[]>([])
  const [advancedRows, advancedList] = useState<State['advanced']>([])
  const list = useRef<HTMLDivElement>(null),
    modal = useRef<HTMLDialogElement>(null)
  const active = useRef(false),
    epoch = useRef(0),
    blocking = useRef(false),
    draftVersion = useRef<string | undefined>(undefined),
    notice = useRef(''),
    preview = useRef('')
  const latest = useRef<State | undefined>(data)
  const scope = { version: data?.version, tab, term, category, kind }
  const advanced = tab === 2
  const all = data?.groups ?? []
  const advancedData = Array.from(
    new Map([...advancedRows, ...(data?.advanced ?? [])].map((a) => [a.id, a])).values(),
  )
  const match = term.trim().toLowerCase()
  const withFields = new Set(all.filter((g) => g.fields.length).map((g) => g.id))
  const groups: Plan[] = advanced
    ? advancedData
        .filter((g) => (g.name + ' ' + g.id).toLowerCase().includes(match))
        .map((g) => ({ ...g, fields: [], enabled: false }))
    : all
        .filter((g) => g.enabled === (tab === 0))
        .map((g) => ({
          ...g,
          fields: g.fields.filter(
            (f) =>
              (!kind || kind === (f.wait ? 2 : 1)) &&
              (g.name + ' ' + f.name).toLowerCase().includes(match) &&
              (!category ||
                (category === 6 ? !!f.draft : category === 1 ? isReady(f) : f.category === category)),
          ),
        }))
        .filter(
          (g) =>
            g.fields.length ||
            (!withFields.has(g.id) && [0, 3].includes(category) && g.name.toLowerCase().includes(match)),
        )
  const visible = groups.flatMap((g) => g.fields.filter((f) => f.valid))
  const selected = visible.filter((f) => f.checked)
  const hidden = all.flatMap((g) => g.fields).filter((f) => f.checked).length - selected.length
  const enabled = all.filter((g) => g.enabled).length
  const count = selected.filter((f) => f.changed).length
  const disabled = pending || stale || !!data?.writing
  const idle = !!data?.idle && !disabled
  const virtual = useVirtualizer({
    count: groups.length,
    getScrollElement: () => list.current,
    overscan: 5,
    estimateSize: (i) => 46 + 62 * groups[i].fields.length,
    getItemKey: (i) => groups[i].id,
  })
  const snapshot = (value: State) => {
    const next = { ...value, groups: value.groups ?? latest.current?.groups ?? [] }
    latest.current = next
    fault(false)
    fail('')
    set(next)
    remember('plans', {}, next)
  }
  async function refresh(initial = false) {
    if (blocking.current) return
    const seq = ++epoch.current
    try {
      const before = latest.current
      const next = await postLocal<State>('plans', initial || !before ? {} : { previous: before.version })
      if (active.current && seq === epoch.current) snapshot(next)
    } catch (e) {
      if (active.current && seq === epoch.current) {
        fault(true)
        fail(errorText(e))
      }
    }
  }
  useEffect(() => {
    active.current = true
    void refresh(true)
    return () => {
      active.current = false
      epoch.current++
    }
  }, [])
  useEffect(() => {
    if (pending) return
    const timer = window.setTimeout(() => void refresh(), !data || !data.idle || data.pairing ? 850 : 15000)
    return () => window.clearTimeout(timer)
  }, [data, pending, stale])
  useEffect(() => {
    list.current?.scrollTo(0, 0)
  }, [tab, term, kind, category])
  useEffect(() => {
    virtual.measure()
  }, [tab, term, kind, category, data?.version])
  useEffect(() => {
    if (panel) modal.current?.showModal()
    else modal.current?.close()
  }, [panel])
  useEffect(() => {
    if (panel || stale || pending) return
    if (data?.notice && notice.current !== data.notice.id) {
      notice.current = data.notice.id
      caption(data.notice.title)
      edit(data.notice.text)
      show('notice')
    } else if (data?.preview && preview.current !== data.preview.token) {
      preview.current = data.preview.token
      show('preview')
    }
  }, [data, panel, stale, pending])
  async function request<T>(action: string, args: Params, done: (x: T) => void) {
    if (blocking.current) return
    blocking.current = true
    epoch.current++
    working(true)
    try {
      const result = await postLocal<T>('plan-detail', { ...scope, action, ...args })
      if (active.current) done(result)
    } catch (e) {
      notify(errorText(e))
    } finally {
      blocking.current = false
      working(false)
    }
  }
  async function command(action: string, params: Params = {}, message = '') {
    if (blocking.current) return
    blocking.current = true
    epoch.current++
    working(true)
    try {
      const result = await postLocal<State>('plan-command', { ...scope, action, ...params })
      if (!active.current) return
      snapshot(result)
      if (panel) show(undefined)
      if (message) notify(message)
    } catch (e) {
      notify(errorText(e))
      if (action === 'confirm') show(undefined)
      if (active.current) {
        fault(true)
        fail(errorText(e))
      }
    } finally {
      blocking.current = false
      working(false)
      if (active.current && action !== 'dismiss' && latest.current === data) void refresh(true)
    }
  }
  function close() {
    show(undefined)
    if (panel === 'history-report') restore(undefined)
    if (panel === 'preview') void command('dismiss', { token: preview.current })
    if (panel === 'notice') void command('dismiss', { id: notice.current })
  }
  function openEdit(plans: Plan[]) {
    const fields = plans.flatMap((g) => g.fields)
    const f = fields.length === 1 ? fields[0] : undefined
    caption(f ? plans[0].name + ' · ' + f.name : '批量手填 · ' + fields.length + ' 项')
    draftVersion.current = data?.version
    focus(refs(plans))
    allow(fields.every((f) => f.wait))
    edit(f?.draft || String(f?.formula || f?.minutes || ''))
    show('edit')
  }
  function samples(g: Plan, f: Field) {
    void request<{ text: string }>('samples', { fields: [[g.id, f.id]] }, (r) => {
      caption('样本与分析明细')
      edit(r.text)
      show('samples')
    })
  }
  function switchTo(index: number) {
    switchTab(index)
    limit(0)
    filter(0)
    search('')
    if (index === 2)
      void request<{ advanced: State['advanced'] }>('advanced', {}, (r) => advancedList(r.advanced))
  }
  const readySteps = [
    !data?.restricted,
    data?.valid && visible.length > 0,
    data?.canCalculate,
    visible.some(isReady),
  ]
  const selectedFields = groups.map((g) => ({ ...g, fields: g.fields.filter((f) => f.checked && f.valid) }))
  const picker = (g: Plan, f: Field) => (
    <label title={f.name}>
      <input
        type="checkbox"
        checked={f.checked}
        disabled={disabled || !f.valid}
        title="决定是否纳入采纳和写入预览"
        onChange={() => command('check', { fields: [[g.id, f.id]], checked: !f.checked })}
      />
      <span>{f.name}</span>
    </label>
  )
  const legalEdit =
    !input || (input === '无' && allowNone) || (/^[1-9]\d*$/.test(input) && Number(input) <= 15840)
  return (
    <div className="page pl live-pl">
      <div className="heading">
        <div>
          <h1>计划超时建议</h1>
          <p>
            {data
              ? '共 ' +
                all.length +
                ' 个普通计划 · ' +
                (data.restricted ? '仅 API Key 模式，需启用插件才能读取计划' : data.status.connection)
              : '正在加载本机复核记录'}
          </p>
        </div>
        <div className="actions">
          <button
            className="btn"
            disabled={pending}
            title="查看本机批次及逐项回读结果，选择可撤回字段"
            onClick={() =>
              request<{ batches: Batch[] }>('ledger', {}, (r) => {
                log(r.batches)
                show('ledger')
              })
            }
          >
            <History size={16} />
            写入批次
          </button>
          {!advanced && (
            <button
              className="btn primary"
              title={
                data?.writable
                  ? '仅写入当前筛选中有变动的勾选项，预览后再确认'
                  : '请先手动连接影刀并重新读取计划'
              }
              disabled={!idle || !data?.writable || !count}
              onClick={() => command('preview')}
            >
              预览写入 ({count})<ArrowRight size={15} />
            </button>
          )}
        </div>
      </div>
      {error && (
        <div className="live-plan-error" role="alert">
          {error}
          <button className="btn" title="重新读取本机复核状态" onClick={() => refresh(true)}>
            刷新状态
          </button>
        </div>
      )}
      {!advanced && (
        <>
          <section className="card lp-steps">
            <div className="lp-step-grid">
              {steps.map(([action, key, name], i) => (
                <button
                  key={action}
                  className={data?.active === action ? 'running' : ''}
                  title={(data?.status[key] || name) + (i === 1 || i === 3 ? ' · 处理当前筛选范围' : '')}
                  disabled={!idle || !readySteps[i]}
                  onClick={() => command(action)}
                >
                  <b>{data?.active === action ? <RefreshCw size={15} /> : i + 1}</b>
                  <span>
                    <strong>{name}</strong>
                    <small>{data?.status[key]?.replace(/^\d+\. [^：]+：/, '') || '等待开始'}</small>
                  </span>
                </button>
              ))}
            </div>
            <div className="lp-toolbar">
              <button
                className="btn"
                disabled={
                  disabled || data?.restricted || data?.reading || (data?.busy && data.active !== 'history')
                }
                title="开启两分钟手动授权窗口，然后在配套插件中点手动授权给哨兵"
                onClick={() => command('connect', { renew })}
              >
                <PlugZap size={15} />
                {data?.connected ? '更新手动授权' : '连接影刀'}
              </button>
              <label title="仅允许原影刀标签在本轮读请求失败后续期，续期授权不能用于写入">
                <input
                  type="checkbox"
                  disabled={disabled || data?.pairing || data?.busy || data?.restricted}
                  checked={data?.pairing ? data.renew : renew}
                  onChange={(e) => toggleRenew(e.target.checked)}
                />
                本轮只读续期
              </label>
              <button
                className="btn"
                title="释放本机内存中的影刀授权并停止当前步骤"
                disabled={disabled}
                onClick={() => command('clear')}
              >
                断开
              </button>
              <span className="lp-spacer" />
              {data?.canStop && !data?.idle ? (
                <button
                  className="btn"
                  title="停止新查询并保留已完成的进度"
                  disabled={disabled}
                  onClick={() => command('stop')}
                >
                  停止当前步骤
                </button>
              ) : (
                <>
                  <label title="本次公式完成后自动继续 AI 分析，默认不调用模型">
                    <input
                      type="checkbox"
                      disabled={!idle}
                      checked={ai}
                      onChange={(e) => toggleAI(e.target.checked)}
                    />
                    接着做 AI 分析
                  </label>
                  <button
                    className="btn"
                    title="复用本机断点，按当前筛选核对未完成或过期的历史，再计算公式"
                    disabled={!idle || !data?.valid || !visible.length}
                    onClick={() => {
                      void command('continue', { includeAI: ai })
                      toggleAI(false)
                    }}
                  >
                    <Play size={14} />
                    继续未完成项
                  </button>
                </>
              )}
            </div>
            <div className="lp-meta">
              {data?.salvage && (
                <button
                  title="查看已核实的本地历史样本、公式及匹配的模型结果，只读且不进入草稿"
                  disabled={pending}
                  onClick={showHistory}
                >
                  查看恢复记录
                </button>
              )}
              <button
                title="设置每次分析都会附加的要求"
                disabled={!idle}
                onClick={() =>
                  request<{ text: string }>('prompt', {}, (r) => {
                    edit(r.text)
                    show('prompt')
                  })
                }
              >
                AI 提示词
              </button>
              <button
                title="使用历史缓存复算并查阅历史模型复核记录，无须连接"
                disabled={!idle}
                onClick={() => command('replay')}
              >
                离线历史回测 / AI 复核记录
              </button>
              <span>
                {data?.writing
                  ? '正在写入并回读，请勿退出'
                  : data?.busy
                    ? '距上次进展 ' + data.elapsed + ' 秒'
                    : data?.writable
                      ? '已核对手动授权，可预览提交'
                      : '当前仅可编辑草稿'}
              </span>
            </div>
          </section>
        </>
      )}
      <section className="card pl-panel">
        <div className="pl-tabs">
          {tabs.map((name, i) => (
            <button
              key={name}
              title={'只显示' + name}
              disabled={pending}
              aria-pressed={tab === i}
              onClick={() => switchTo(i)}
            >
              {name} <small>{[enabled, all.length - enabled, advancedData.length][i]}</small>
            </button>
          ))}
        </div>
        <div className="pl-tools">
          <label>
            <Search size={16} />
            <input
              type="search"
              title="按名称查找计划或应用，保留隐藏勾选项"
              placeholder="搜索计划或应用"
              value={term}
              onChange={(e) => search(e.target.value)}
            />
          </label>
          {advanced ? (
            <span>本机历史中已观察到的高级任务 · 仅供查看</span>
          ) : (
            <>
              <select title="过滤执行时间或等待时间" value={kind} onChange={(e) => limit(+e.target.value)}>
                {kinds.map((n, i) => (
                  <option value={i} key={n}>
                    {n}
                  </option>
                ))}
              </select>
              <select title="按建议状态查看" value={category} onChange={(e) => filter(+e.target.value)}>
                {categories.map((n, i) => (
                  <option value={i} key={n}>
                    {n}
                  </option>
                ))}
              </select>
              <button
                className="btn"
                title="采纳筛选内勾选的上调建议，手填值保持不变"
                disabled={disabled || !selected.some(adoptable)}
                onClick={() => command('adopt', {}, '已采纳至本机草稿')}
              >
                采纳勾选 ({selected.filter(adoptable).length})
              </button>
              <button
                className="btn"
                title="修改所有勾选项的拟写值，不含隐藏项"
                disabled={disabled || !selected.length}
                onClick={() => openEdit(selectedFields.filter((g) => g.fields.length))}
              >
                批量手填
              </button>
            </>
          )}
        </div>
        {!advanced && (
          <div className="pl-scope">
            <label>
              <input
                type="checkbox"
                title="全选或取消当前筛选内的字段"
                checked={!!selected.length && selected.length === visible.length}
                ref={(el) => {
                  if (el) el.indeterminate = !!selected.length && selected.length < visible.length
                }}
                disabled={disabled || !visible.length}
                onChange={(e) => command('check', { checked: e.target.checked })}
              />
              已勾选 {selected.length} 项
            </label>
            <span>
              执行 {selected.filter((f) => !f.wait).length} · 等待 {selected.filter((f) => f.wait).length}
            </span>
            <button
              title="只对已勾选字段进行模型复核"
              disabled={!idle || !selected.some(isReady)}
              onClick={() => command('ai', { fields: refs(selectedFields) })}
            >
              仅分析勾选
            </button>
            <button
              title="恢复筛选内已勾选字段的采纳前拟写值"
              disabled={disabled || !selected.some((f) => f.adopted)}
              onClick={() => command('undo-adopt', { fields: refs(selectedFields) })}
            >
              撤销勾选采纳
            </button>
            <span>{hidden ? '已排除隐藏勾选 ' + hidden + ' 项' : '仅预览当前筛选内有变动的勾选项'}</span>
          </div>
        )}
        <div className="pl-scroll">
          {!advanced && (
            <div className="pl-grid pl-head">
              {['计划 / 字段', '当前', '公式', 'AI 建议', '拟写值', '样本', '操作'].map((x) => (
                <span key={x}>{x}</span>
              ))}
            </div>
          )}
          <div ref={list} className="pl-list">
            {!groups.length ? (
              <div className="pl-empty">
                {!data ? (
                  '正在加载本机记录'
                ) : !advanced && !all.length ? (
                  data.salvage ? (
                    <div className="lp-recovery">
                      <strong>当前没有可用草稿，已找到本机历史记录</strong>
                      <p>
                        可以只读查看历史公式和 AI
                        建议。新草稿请从「读取计划」开始，手填值和勾选状态需重新核对。
                      </p>
                      <button
                        className="btn"
                        title="打开独立只读报告，不读取线上计划"
                        disabled={pending}
                        onClick={showHistory}
                      >
                        <History size={16} /> 浏览历史结果
                      </button>
                    </div>
                  ) : (
                    '尚无复核草稿，请先读取计划'
                  )
                ) : (
                  '没有符合筛选条件的计划'
                )}
              </div>
            ) : (
              <div style={{ height: virtual.getTotalSize(), position: 'relative' }}>
                {virtual.getVirtualItems().map((v) => {
                  const g = groups[v.index],
                    fields = g.fields
                  return (
                    <div key={v.key} style={{ position: 'absolute', top: v.start, width: '100%' }}>
                      <div className="pl-plan">
                        <Clock3 size={16} />
                        <strong title={g.name + ' · ' + g.id}>{g.name}</strong>
                        {advanced ? (
                          <span title={g.id}>只读</span>
                        ) : !fields.length ? (
                          <span>计划详情待核实</span>
                        ) : (
                          <>
                            {fields.some((f) => f.adopted) && (
                              <button
                                title="仅撤销此计划可见字段最近一次采纳，不更改勾选"
                                disabled={disabled}
                                onClick={() => command('undo-adopt', { fields: refs([g]), latest: true })}
                              >
                                <Undo2 size={14} />
                                撤销采纳
                              </button>
                            )}
                            <button
                              title="只采纳此计划已勾选且可见的上调项，优先用 AI，保留手填"
                              disabled={disabled || !fields.some(adoptable)}
                              onClick={() => command('adopt', { fields: refs([g]) }, '已采纳至本机草稿')}
                            >
                              <Sparkles size={14} />
                              一键采纳
                            </button>
                          </>
                        )}
                      </div>
                      {fields.map((f) => (
                        <div key={f.id} className="pl-grid">
                          {picker(g, f)}
                          <span>{f.current}</span>
                          <button title={f.note} onClick={() => samples(g, f)}>
                            {f.formula ? label(f.formula) : f.category === 2 ? '无法推荐' : '未完成'}
                          </button>
                          <button title={f.reason || '查看模型建议和依据'} onClick={() => samples(g, f)}>
                            {f.ai ? label(f.ai) : f.category === 5 ? '人工复核' : f.reason ? '查看原因' : '—'}
                          </button>
                          <button
                            title={'手动编辑拟写值 · ' + f.source}
                            disabled={disabled || !f.valid}
                            onClick={() => openEdit([{ ...g, fields: [f] }])}
                          >
                            {f.draft ? (f.draft === '无' ? '无' : f.draft + ' 分钟') : '手填'}{' '}
                            <small>{f.source}</small>
                          </button>
                          <button title="查看核对区间、样本明细及偏长记录" onClick={() => samples(g, f)}>
                            {f.count === null ? '—' : f.count + ' / ' + f.days + ' 天'}
                          </button>
                          <button
                            title="直接编辑本项拟写值"
                            disabled={disabled || !f.valid}
                            onClick={() => openEdit([{ ...g, fields: [f] }])}
                          >
                            <PencilLine size={14} />
                            编辑
                          </button>
                          <button className="lp-reason" title="查看详细依据" onClick={() => samples(g, f)}>
                            {[f.note, f.reason].filter(Boolean).join(' · ')}
                          </button>
                        </div>
                      ))}
                    </div>
                  )
                })}
              </div>
            )}
          </div>
        </div>
      </section>
      <dialog
        ref={modal}
        className="pl-dialog lp-dialog"
        onCancel={(e) => {
          e.preventDefault()
          close()
        }}
      >
        <div className="lp-title">
          <h2>
            {panel === 'preview'
              ? data?.preview?.undo
                ? '撤回预览'
                : '写入预览'
              : panel === 'ledger'
                ? '写入批次'
                : panel === 'batch'
                  ? '选择撤回字段'
                  : panel === 'prompt'
                    ? 'AI 提示词'
                    : title}
          </h2>
          <button title="关闭窗口" disabled={pending} onClick={close}>
            <X size={18} />
          </button>
        </div>
        {panel === 'edit' && (
          <>
            <p>
              填写 1 至 15840 的整分钟数。保存后勾选本项，清空会取消勾选。
              {allowNone && '选择「无」可以关闭等待限制。'}
            </p>
            {draftVersion.current !== data?.version && (
              <p role="alert">计划或草稿已更新，请取消并重新选择字段。</p>
            )}
            <div className="lp-edit">
              <input
                autoFocus
                title="手填整分钟"
                inputMode="numeric"
                placeholder="输入分钟数"
                value={input}
                onChange={(e) => edit(e.target.value)}
              />
              {allowNone && (
                <button className="btn" title="明确关闭等待限制" onClick={() => edit('无')}>
                  无（不限制等待）
                </button>
              )}
              <button className="btn" title="仅清除拟写值，不会关闭现有超时" onClick={() => edit('')}>
                清空
              </button>
            </div>
            <div className="actions">
              <button className="btn" title="放弃本次编辑" onClick={close}>
                取消
              </button>
              <button
                className="btn primary"
                title="保存到本机草稿"
                disabled={disabled || !legalEdit || draftVersion.current !== data?.version}
                onClick={() => command('edit', { fields: targets, text: input, version: draftVersion.current }, '已保存本机草稿')}
              >
                保存草稿
              </button>
            </div>
          </>
        )}
        {panel === 'prompt' && (
          <>
            <p>每次超时分析都会附加这些要求。留空恢复默认，请勿填写凭证、密钥或口令。</p>
            <textarea
              title="附加到超时分析的提示词"
              rows={9}
              value={input}
              maxLength={4000}
              onChange={(e) => edit(e.target.value)}
            />
            <div className="actions">
              <button
                className="btn primary"
                title="保存到本机设置"
                disabled={!idle}
                onClick={() => command('prompt', { text: input }, '已保存提示词')}
              >
                保存提示词
              </button>
            </div>
          </>
        )}
        {panel === 'history-report' && history && <HistoryReport report={history} />}
        {(panel === 'samples' || panel === 'notice') && <pre>{input || '当前没有可用记录。'}</pre>}
        {panel === 'ledger' &&
          (!batches.length ? (
            <p>本机没有写入记录。只采纳了建议时，可在计划行撤销采纳。</p>
          ) : (
            batches.map((b) => (
              <button
                key={b.id}
                className="lp-batch"
                title="查看写入明细和可撤回字段"
                disabled={pending}
                onClick={() =>
                  request<Review>('batch', { batch: b.id }, (r) => {
                    details(r)
                    choose(b)
                    select([])
                    show('batch')
                  })
                }
              >
                <span>
                  {b.undo ? '撤回' : '写入'} · {b.at.replace('T', ' ').slice(0, 19)}
                </span>
                <small>{b.id}</small>
                <ArrowRight size={15} />
              </button>
            ))
          ))}
        {panel === 'batch' && batch && review && (
          <>
            <pre>{review.text}</pre>
            {!review.changes.length ? (
              <p>没有可撤回字段。只允许撤回已确认且没有后续写入、撤回或待核实记录的字段。</p>
            ) : !data?.writable ? (
              <p>请手动连接影刀并重新读取计划后再选择撤回字段。</p>
            ) : (
              <>
                <div className="lp-edit">
                  {['仅执行', '仅等待', '全部', '清空'].map((text, i) => (
                    <button
                      key={text}
                      title={'选择本批可撤回字段 · ' + text}
                      className="btn"
                      onClick={() =>
                        select(
                          review.changes.flatMap((c, j) => (i === 2 || i === (c.wait ? 1 : 0) ? [j] : [])),
                        )
                      }
                    >
                      {text}
                    </button>
                  ))}
                </div>
                <div className="pl-diff">
                  {review.changes.map((c, i) => (
                    <label key={i} className="pl-change">
                      <input
                        type="checkbox"
                        checked={indices.includes(i)}
                        title="勾选后可只读核对该项"
                        onChange={(e) =>
                          select(e.target.checked ? [...indices, i] : indices.filter((j) => i !== j))
                        }
                      />
                      <span>
                        {c.plan}
                        <br />
                        <small>{c.field}</small>
                      </span>
                      <span>
                        {c.before} → <strong>{c.after}</strong>
                      </span>
                    </label>
                  ))}
                </div>
                <div className="actions">
                  <button
                    className="btn primary"
                    title="核对影刀当前值，下一步预览后再确认"
                    disabled={!idle || !indices.length}
                    onClick={() =>
                      command('undo', {
                        batch: batch.id,
                        indices,
                        selected: indices.map((i) => review.changes[i]),
                      })
                    }
                  >
                    核对并预览 ({indices.length})
                  </button>
                </div>
              </>
            )}
          </>
        )}
        {panel === 'preview' &&
          (data?.preview && data.preview.token === preview.current ? (
            <>
              <p>
                本次涉及 {data.preview.changes.length} 项。已排除隐藏或未核对的 {data.preview.omitted}{' '}
                项。确认后逐计划提交并回读，最后一次读取与写入之间仍可能发生并发变更。
              </p>
              {!!data.preview.skipped.length && <pre>{data.preview.skipped.join('\n')}</pre>}
              <div className="pl-diff">
                {data.preview.changes.map((c, i) => (
                  <div key={i} className="pl-change">
                    <span>
                      {c.plan}
                      <br />
                      <small>
                        {c.field} · {c.source}
                      </small>
                    </span>
                    <span>
                      {c.before} → <strong>{c.after}</strong>
                    </span>
                  </div>
                ))}
              </div>
              <div className="actions">
                <button className="btn" title="放弃预览，保留本地草稿" onClick={close}>
                  取消
                </button>
                <button
                  className="btn primary"
                  title="只提交本次预览内的字段"
                  disabled={!idle || !data.writable}
                  onClick={() => command('confirm', { token: preview.current })}
                >
                  {data.preview.undo ? '确认撤回' : '确认写入'}
                </button>
              </div>
            </>
          ) : (
            <p>预览已经失效，请重新核对。</p>
          ))}
      </dialog>
    </div>
  )
}
