import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import {
  Columns3,
  Copy,
  Image as ImageIcon,
  RefreshCw,
  Search,
  Trash2,
  Undo2,
  Redo2,
  X,
  Timer,
  ChevronLeft,
  ChevronRight,
} from 'lucide-react'
import { postLocal as api } from './localClient'
import { day, clock, states, type Scope, type Mark, type Run } from './data'
import { LiveActions, type LiveAction } from './LiveActions'

export type Row = Run & {
  mark: Mark
  currentState: string
  summary: string
  ai: string
  revision: string
  live: boolean
  hasIssue: boolean
  retrying: boolean
  retryState: string
  hasScreenshot: boolean
  attention: boolean
}
export type Filter = {
  view?: string
  search?: string
  date?: string
  state?: string
  status?: string
  slot?: number
  exactDay?: string
  id?: string
  scope?: Scope
}
type Query = {
  view: string
  q: string
  date: string
  state: string
  mark: string
  advanced: boolean
  robot: string
  offset: number
  slot?: number
  id?: string
  byFailure?: boolean
  excludeLoop?: boolean
  excludeAdvanced?: boolean
}
type Model = { rows: Row[]; total: number; robots: string[] }
type Change = { row: Row; to: Mark }
export type Tools = 'plans' | 'stats' | 'settings' | 'monitor'
export type Shared = {
  notify: (message: string) => void
  refresh: () => void
  revision: number
  openDesktop: (key: Tools) => void
}
export function Dialog({
  title,
  close,
  children,
  wide = false,
}: {
  title: string
  close: () => void
  children: ReactNode
  wide?: boolean
}) {
  const ref = useRef<HTMLDialogElement>(null)
  // Close while still attached so native focus restoration can find the opener.
  useLayoutEffect(() => {
    const d = ref.current!
    d.showModal()
    return () => d.close()
  }, [])
  return (
    <dialog
      ref={ref}
      aria-label={title}
      className={'popup live-dialog' + (wide ? ' live-wide' : '')}
      onCancel={(e) => {
        e.preventDefault()
        e.stopPropagation()
        close()
      }}
      onClick={(e) => {
        if (e.target === ref.current) close()
      }}
    >
      <section>
        <header>
          <h2>{title}</h2>
          <button title="关闭" className="icon-btn" onClick={close}>
            <X size={17} />
          </button>
        </header>
        {children}
      </section>
    </dialog>
  )
}

export function useQuery<T>(route: string, body: Record<string, unknown>, revision: number) {
  const [response, set] = useState<{ key: string; value: T }>(),
    [error, fail] = useState(''),
    [pending, busy] = useState(true)
  const key = JSON.stringify(body)
  useEffect(() => {
    if (!route) return
    let active = true
    busy(true)
    fail('')
    const wait = setTimeout(
      () =>
        api<T>(route, JSON.parse(key))
          .then(
            (v) => {
              if (active) set({ key, value: v })
            },
            (e) => {
              if (active) {
                set(undefined)
                fail(e.message)
              }
            },
          )
          .finally(() => {
            if (active) busy(false)
          }),
      route === 'records' ? 150 : 0,
    )
    return () => {
      clearTimeout(wait)
      active = false
    }
  }, [key, revision, route])
  return { data: response?.key === key ? response.value : undefined, error, pending }
}
function Badge({ value }: { value: string }) {
  const color =
    (
      {
        完成: 'green',
        已解决: 'green',
        异常: 'red',
        待处理: 'amber',
        运行中: 'blue',
        等待调度: 'blue',
        重试中: 'blue',
        停止中: 'amber',
      } as Record<string, string>
    )[value] || 'gray'
  return (
    <span className={'badge ' + color}>
      <i />
      {value || '待核实'}
    </span>
  )
}
function Detail({
  row,
  close,
  notify,
  analyze,
  showImage,
}: {
  row: Row
  close: () => void
  notify: Shared['notify']
  analyze: () => void
  showImage: boolean
}) {
  const [image, picture] = useState(''),
    [zoom, expand] = useState(showImage),
    [issue, fail] = useState('')
  const [attempt, retry] = useState(0)
  useEffect(() => {
    if (!row.hasScreenshot) return
    let active = true
    fail('')
    api<{ image: string }>('screenshot', { id: row.id }).then(
      (v) => { if (active) picture(v.image) },
      () => { if (active) fail('截图读取失败') },
    )
    return () => { active = false }
  }, [row.id, row.hasScreenshot, attempt])
  // Mount as siblings in opening order. A nested dialog would call showModal
  // before its parent when the list opens both in the same render.
  const detail = (
    <Dialog title="执行详情" close={close} wide>
      <div className="dialogtext live-detail">
        <h2>
          {row.name}{' '}
          <button className="icon-btn" title="复制完整任务名" onClick={() => copy(row.name, notify)}>
            <Copy size={15} />
          </button>
        </h2>
        <div className="actions">
          <Badge value={row.currentState || row.state} />
          {row.hasIssue && <Badge value={row.mark} />}
          <small>{row.robot || '未返回机器人'}</small>
        </div>
        <p>
          {row.time ? day(row.time) + ' ' + clock(row.time) : '未知时间'} · {row.id}
        </p>
        {row.summary && (
          <>
            <h3>错误摘要</h3>
            <div className="errorSummary">{row.summary}</div>
          </>
        )}
        {row.hasScreenshot && (
          <>
            <h3>异常截图</h3>
            {image ? (
              <button title="点击查看原图" onClick={() => expand(true)}>
                <img src={image} alt="当前执行异常截图" onError={() => {
                    fail('截图读取失败')
                    picture('')
                  }} />
              </button>
            ) : (
              issue ? <button className="link" onClick={() => retry(attempt + 1)}>{issue}，重新加载</button>
                      : <small role="status">正在读取截图…</small>
            )}
          </>
        )}
        {row.hasIssue && (
          <>
            <h3>AI 分析</h3>
            <p>{row.ai || '暂无已保存的分析结果'}</p>
            {!row.loop && row.live && (
              <button className="btn" title="核对当前任务后发起一次 AI 分析" onClick={analyze}>
                分析当前异常
              </button>
            )}
          </>
        )}
      </div>
    </Dialog>
  )
  return (
    <>
      {detail}
      {zoom && (
        <Dialog title="异常截图" close={() => expand(false)} wide>
          <div className="live-zoom">
            {image ? (
              <img src={image} alt="异常截图原图" />
            ) : issue ? (
              <button className="link" onClick={() => retry(attempt + 1)}>{issue}，重新加载</button>
            ) : (
              <small role="status">正在读取截图…</small>
            )}
          </div>
        </Dialog>
      )}
    </>
  )
}
async function copy(text: string, notify: Shared['notify']) {
  try {
    await navigator.clipboard.writeText(text)
    notify('已复制任务名称')
  } catch {
    notify('可选中任务名称并按 Ctrl+C 复制')
  }
}
const today = () => day(Date.now())
const limit = 50
export function RecordList({
  runs = false,
  initial = {},
  revision,
  notify,
  refresh,
  openDesktop,
  compact,
  job,
  sync,
}: Shared & { runs?: boolean; initial?: Filter; compact?: Row[]; job?: string; sync?: () => void }) {
  const seed: Query = {
    q: initial.search || '',
    view: runs ? 'runs' : initial.view === '全部异常' ? 'errors' : 'attention',
    date: initial.exactDay || (initial.date === '今天' || (!runs && !initial.date) ? today() : ''),
    state: initial.state || '',
    mark: initial.status || '',
    robot: '',
    advanced: false,
    offset: 0,
    slot: initial.slot,
    id: initial.id,
    byFailure: initial.slot !== undefined || initial.state === '异常',
    ...initial.scope,
  }
  const [query, set] = useState(seed),
    [columns, choose] = useState(false),
    [detail, show] = useState<Row>(),
    [showImage, openImage] = useState(false),
    [op, act] = useState<{ action: LiveAction; row?: Row }>(),
    [pending, wait] = useState(''),
    [loops, preview] = useState<{ count: number; revision: string }>()
  const [back, undo] = useState<Change[]>([]),
    [forward, redo] = useState<Change[]>([])
  const columnKey = runs ? 'runs' : 'issues'
  const [hidden, hide] = useState<string[]>(() => {
    try {
      return JSON.parse(sessionStorage.getItem('columns-' + columnKey) || '[]')
    } catch {
      return []
    }
  })
  const setColumns = (v: string[]) => {
    hide(v)
    try {
      sessionStorage.setItem('columns-' + columnKey, JSON.stringify(v))
    } catch {}
  }
  const list = useQuery<Model>(compact ? '' : 'records', { ...query, limit }, revision)
  const rows = compact ?? list.data?.rows ?? [],
    total = list.data?.total || 0
  const update = (patch: Partial<Query>) => set((q) => ({ ...q, offset: 0, ...patch }))
  const recycle = query.view === 'recycle'
  const started = runs && query.byFailure ? '异常时间' : '触发时间'
  const labels = [started, '机器人', runs ? '运行耗时' : '异常摘要', runs ? '运行状态' : '处理状态']
  const visible = (i: number) => !!compact || !hidden.includes(String(i))
  const cols = [
    'minmax(150px,1.1fr)',
    visible(0) ? '114px' : '',
    visible(2) ? (runs ? '96px' : 'minmax(160px,1.4fr)') : '',
    visible(3) ? '92px' : '',
    compact ? '64px' : runs ? '268px' : recycle ? '112px' : '270px',
  ].join(' ')
  const style = {
    gridTemplateColumns: cols,
    minWidth:
      (compact ? 675 : runs ? 450 : recycle ? 420 : 484) +
      (visible(0) ? 114 : 0) +
      (visible(2) ? (runs ? 96 : 160) : 0) +
      (visible(3) ? 92 : 0),
  }
  const mark = async (r: Row, to: string, mode = 'new') => {
    if (pending) return
    wait(r.id)
    try {
      const result = await api<{ mark: Mark; revision: string }>('mark', {
        id: r.id,
        mark: to,
        revision: r.revision,
      })
      const change = { row: { ...r, mark: result.mark, revision: result.revision }, to: r.mark }
      const pop = (stack: Change[]) =>
        stack
          .slice(0, -1)
          .map((c) => (c.row.id === r.id ? { ...c, row: { ...c.row, revision: result.revision } } : c))
      if (to === '恢复' || to === '回收站') {
        undo(back.filter((v) => v.row.id !== r.id))
        redo([])
      } else if (mode === 'undo') {
        undo(pop(back))
        redo([...forward, change])
      } else {
        undo([...back.slice(-99), change])
        redo(mode === 'redo' ? pop(forward) : [])
      }
      notify(to === '恢复' ? '已恢复记录' : '已更新 · ' + result.mark)
      refresh()
    } catch (e) {
      notify((e as Error).message)
      refresh()
    } finally {
      wait('')
    }
  }
  const replay = (mode: 'undo' | 'redo') => {
    const v = (mode === 'undo' ? back : forward).at(-1)
    if (v) void mark(v.row, v.to, mode)
  }
  useEffect(() => {
    if (runs || compact) return
    const onKey = (e: KeyboardEvent) => {
      if (
        !e.ctrlKey ||
        document.querySelector('dialog[open]') ||
        (e.target as HTMLElement)?.matches('input,textarea,[contenteditable]')
      )
        return
      if (['z', 'y'].includes(e.key.toLowerCase())) {
        e.preventDefault()
        replay(e.key.toLowerCase() === 'y' || e.shiftKey ? 'redo' : 'undo')
      }
    }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  })
  const bulk = async (commit: boolean) => {
    try {
      if (!commit) {
        preview(await api('preview-loops'))
        return
      }
      const { changed } = await api<{ changed: number }>('ignore-loops', { revision: loops?.revision })
      notify('已标为无需处理 ' + changed + ' 条')
      refresh()
    } catch (e) {
      notify((e as Error).message)
    } finally {
      if (commit) preview(undefined)
    }
  }
  const action = (action: LiveAction, row?: Row) => {
    show(undefined)
    openImage(false)
    act({ action, row })
  }
  const shown = (r: Row) => {
    const current = r.currentState || r.state
    const canRetry = r.hasIssue && current === '异常' && r.mark === '待处理' && !r.retrying && !r.recovered
    const blocked = !r.live || r.mark === '回收站' || r.retrying
    const canRepeat = ['完成', '异常', '已停止'].includes(current)
    const canStop = ['运行中', '等待调度'].includes(current)
    return (
      <div
        key={r.id}
        data-execution={r.id}
        style={style}
        className={
          'live-grid live-entry' +
          (!runs && !compact && ['已解决', '无需处理'].includes(r.mark) ? ' live-muted' : '')
        }
      >
        <div className="live-name">
          <span>
            <button className="live-title" title={r.name} onClick={() => show(r)}>
              {r.name || '未命名应用'}
            </button>
            <button className="icon-btn" title="复制任务名称" onClick={() => copy(r.name, notify)}>
              <Copy size={13} />
            </button>
          </span>
          <small>
            {[
              visible(1) ? r.robot || '未知机器人' : '',
              r.advanced ? '高级任务' : r.loop ? '循环任务' : '',
              r.recovered ? '已恢复' : '',
            ]
              .filter(Boolean)
              .join(' · ')}
          </small>
        </div>
        {visible(0) && (
          <time title={day(r.time) + ' ' + clock(r.time)}>
            {(query.byFailure ? r.failureTime : r.time)
              ? day(query.byFailure ? r.failureTime! : r.time).slice(5) +
                ' ' +
                clock(query.byFailure ? r.failureTime! : r.time)
              : '—'}
          </time>
        )}
        {visible(2) &&
          (runs ? (
            <span>
              {r.duration > 0
                ? Math.floor(r.duration / 60) + ' 分 ' + Math.floor(r.duration % 60) + ' 秒'
                : '—'}
            </span>
          ) : (
            <div className="live-brief">
              <button title={r.summary || '查看执行详情'} onClick={() => show(r)}>
                {r.summary || '暂无错误摘要'}
              </button>
              {r.hasScreenshot && (
                <button
                  title="查看异常截图"
                  onClick={() => {
                    openImage(true)
                    show(r)
                  }}
                >
                  <ImageIcon size={15} />
                </button>
              )}
            </div>
          ))}
        {visible(3) && (
          <div>
            <Badge value={runs ? r.state : r.retrying ? r.retryState || '重试中' : r.mark} />
          </div>
        )}
        <div className="live-ops">
          {compact ? null : runs ? (
            <>
              <button disabled={blocked || !canStop} title="停止当前执行" onClick={() => action('stop', r)}>
                停止
              </button>
              <button
                disabled={blocked || !canRetry}
                title="重试原异常执行"
                onClick={() => action('retry', r)}
              >
                异常重试
              </button>
              <button
                disabled={blocked || !canRepeat}
                title="独立运行原应用一次"
                onClick={() => action('again', r)}
              >
                再次执行
              </button>
              <button
                disabled={blocked || !(canRepeat || current === '运行中')}
                title="设置定时或空闲操作"
                onClick={() => action('schedule', r)}
              >
                定时
              </button>
            </>
          ) : recycle ? (
            <button title="恢复到原处理状态" onClick={() => mark(r, '恢复')}>
              恢复
            </button>
          ) : (
            <>
              {['已解决', '无需处理'].map((v) => (
                <button
                  key={v}
                  disabled={!!pending || list.pending}
                  aria-pressed={r.mark === v}
                  className={v === '已解决' ? 'live-solve' : ''}
                  title={r.mark === v ? '恢复为待处理' : '仅修改这条异常的处理方式'}
                  onClick={() => mark(r, r.mark === v ? '待处理' : v)}
                >
                  {v}
                </button>
              ))}
              <button
                disabled={blocked || !canRetry}
                title="重试原异常执行"
                onClick={() => action('retry', r)}
              >
                重试
              </button>
              <button
                disabled={blocked || !canRetry}
                title="定时重试（默认空闲后重试）"
                aria-label="定时重试"
                onClick={() => action('timedRetry', r)}
              >
                <Timer size={15} />
              </button>
              <button
                disabled={r.loop || !r.live}
                title={r.loop ? '循环任务跳过 AI' : '分析异常及截图'}
                onClick={() => action('analyze', r)}
              >
                AI
              </button>
              <button disabled={!!pending} title="放入回收站" onClick={() => mark(r, '回收站')}>
                <Trash2 size={14} />
              </button>
            </>
          )}
          <button title="查看完整执行详情" onClick={() => show(r)}>
            详情
          </button>
        </div>
      </div>
    )
  }
  const header = (
    <div className="live-grid live-head" style={style}>
      <span>任务名称{visible(1) ? ' / 机器人' : ''}</span>
      {visible(0) && <span>{started}</span>}
      {visible(2) && <span>{labels[2]}</span>}
      {visible(3) && <span>{compact ? '重试进度' : labels[3]}</span>}
      <span>操作</span>
    </div>
  )
  const table = (
    <div className="live-scroll">
      {header}
      {rows.map(shown)}
      {!rows.length && (
        <div className="live-empty">
          {compact
            ? '当前没有重试中的异常'
            : list.pending
              ? '正在读取本地索引…'
              : list.error || '没有符合条件的记录'}
        </div>
      )}
    </div>
  )
  return (
    <>
      {compact ? (
        table
      ) : (
        <div className="page live-records">
          <div className="heading">
            <div>
              <h1>{runs ? '执行记录' : '异常管理'}</h1>
              <p>{runs ? '按执行 ID 核对影刀记录' : '保留首次异常，处理方式单独记录'}</p>
            </div>
            <div className="actions">
              {runs ? (
                <button
                  className="btn schedule-open"
                  title="查看定时和条件操作的记录，撤销未触发项"
                  onClick={() => action('schedules')}
                >
                  <Timer size={16} />
                  定时管理
                </button>
              ) : (
                <>
                  <button
                    className="icon-btn"
                    title="撤销处理方式 Ctrl+Z"
                    disabled={!back.length || !!pending}
                    onClick={() => replay('undo')}
                  >
                    <Undo2 size={16} />
                  </button>
                  <button
                    className="icon-btn"
                    title="重做 Ctrl+Y"
                    disabled={!forward.length || !!pending}
                    onClick={() => replay('redo')}
                  >
                    <Redo2 size={16} />
                  </button>
                  <button
                    className="btn"
                    title="预览所有日期的待处理循环异常，包括未达阈值记录"
                    onClick={() => bulk(false)}
                  >
                    批量处理循环异常
                  </button>
                </>
              )}
              <button className="btn" title="选择列表中的可见字段" onClick={() => choose(true)}>
                <Columns3 size={15} />
                显示列
              </button>
              {runs ? (
                <button className="btn" title="刷新本地记录" onClick={refresh}>
                  <RefreshCw size={16} />
                  刷新记录
                </button>
              ) : (
                <button
                  className="btn primary"
                  disabled={!!job}
                  title="从影刀复核所有待处理异常和最新终态"
                  onClick={sync}
                >
                  <RefreshCw size={16} />
                  同步
                </button>
              )}
            </div>
          </div>
          <section className="card live-data">
            {!runs && (
              <div className="views">
                {[
                  ['attention', '需关注'],
                  ['errors', '全部异常'],
                  ['recycle', '回收站'],
                ].map(([id, label]) => (
                  <button
                    key={id}
                    className={query.view === id ? 'active' : ''}
                    aria-pressed={query.view === id}
                    title={'查看' + label}
                    onClick={() =>
                      update({ view: id, mark: '', id: undefined, date: id === 'recycle' ? '' : query.date })
                    }
                  >
                    {label}
                  </button>
                ))}
                <button
                  title="在原生工具中交接插件授权并核对跨执行 ID 的重试"
                  onClick={() => openDesktop('monitor')}
                >
                  控制台关联核对 ↗
                </button>
              </div>
            )}
            <div className="live-filters">
              <label className="finder">
                <Search size={15} />
                <input
                  aria-label="记录搜索"
                  type="search"
                  placeholder="搜索任务、机器人或摘要"
                  value={query.q}
                  onChange={(e) => update({ q: e.target.value, id: undefined })}
                />
              </label>
              <input
                type="date"
                aria-label="记录日期"
                title="选择日期，清空后查询全部历史"
                value={query.date}
                onChange={(e) => update({ date: e.target.value, slot: undefined, byFailure: false })}
              />
              <button
                className="link"
                onClick={() => update({ date: query.date ? '' : today(), slot: undefined, byFailure: false })}
                title="在今天与全部历史之间切换"
              >
                {query.date ? '全部日期' : '只看今天'}
              </button>
              <select
                title="筛选记录状态"
                value={runs ? query.state : query.mark}
                onChange={(e) =>
                  update(
                    runs
                      ? { state: e.target.value, slot: undefined, byFailure: false }
                      : { mark: e.target.value },
                  )
                }
              >
                <option value="">全部状态</option>
                {(runs ? states : ['待处理', '重试中', '已解决', '无需处理']).map((s) => (
                  <option key={s}>{s}</option>
                ))}
              </select>
              <select
                title="筛选执行机器人"
                value={query.robot}
                onChange={(e) => update({ robot: e.target.value })}
              >
                <option value="">全部机器人</option>
                {list.data?.robots.filter(Boolean).map((s) => (
                  <option key={s}>{s}</option>
                ))}
              </select>
              <label>
                <input
                  type="checkbox"
                  title="仅展示高级任务"
                  checked={query.advanced}
                  onChange={(e) => update({ advanced: e.target.checked })}
                />
                高级任务
              </label>
              <button
                title="清空关键字、任务定位及时间段和口径过滤"
                className="link"
                onClick={() =>
                  set({
                    view: query.view,
                    q: '',
                    date: '',
                    state: '',
                    robot: '',
                    offset: 0,
                    advanced: false,
                    mark: '',
                  })
                }
              >
                重置筛选
              </button>
            </div>
            {(query.slot !== undefined ||
              query.id ||
              query.excludeLoop ||
              query.excludeAdvanced ||
              query.byFailure) && (
              <p className="live-context">
                {[
                  query.id ? '已定位执行 ' + query.id : '',
                  query.excludeLoop ? '剔除循环任务' : '',
                  query.excludeAdvanced ? '剔除高级任务' : '',
                  query.byFailure ? '按首次异常时间统计' : '',
                  query.slot !== undefined
                    ? String(Math.floor(query.slot / 2)).padStart(2, '0') +
                      (query.slot % 2 ? ':30' : ':00') +
                      ' 起半小时'
                    : '',
                ]
                  .filter(Boolean)
                  .join(' · ')}
              </p>
            )}
            {table}
            <div className="live-page">
              <small>
                {list.pending ? '更新中…' : '共 ' + total.toLocaleString() + ' 条'} · 每页 {limit} 条
              </small>
              <div className="actions">
                <button
                  title="上一页"
                  className="btn"
                  disabled={!query.offset}
                  onClick={() => update({ offset: Math.max(0, query.offset - limit) })}
                >
                  <ChevronLeft size={16} />
                </button>
                {Math.floor(query.offset / limit) + 1} / {Math.max(1, Math.ceil(total / limit))}
                <button
                  className="btn"
                  title="下一页"
                  disabled={query.offset + limit >= total}
                  onClick={() => update({ offset: query.offset + limit })}
                >
                  <ChevronRight size={16} />
                </button>
              </div>
            </div>
          </section>
        </div>
      )}
      {columns && (
        <Dialog title="选择显示列" close={() => choose(false)}>
          <div className="dialogtext column-picker">
            {labels.map((v, i) => (
              <label className="column-option" key={v}>
                <input
                  type="checkbox"
                  title={'切换' + v}
                  checked={visible(i)}
                  onChange={(e) =>
                    setColumns(
                      e.target.checked ? hidden.filter((x) => x !== String(i)) : [...hidden, String(i)],
                    )
                  }
                />
                <span>{v}</span>
              </label>
            ))}
          </div>
          <footer className="actions column-buttons">
            <button className="btn" title="显示全部字段" onClick={() => setColumns([])}>
              恢复默认
            </button>
            <button className="btn primary" title="保留当前选择" onClick={() => choose(false)}>
              完成
            </button>
          </footer>
        </Dialog>
      )}
      {detail && (
        <Detail
          key={detail.id}
          row={detail}
          showImage={showImage}
          close={() => {
            openImage(false)
            show(undefined)
          }}
          notify={notify}
          analyze={() => action('analyze', detail)}
        />
      )}
      {op && <LiveActions {...op} api={api} close={() => act(undefined)} refresh={refresh} notify={notify} />}
      {loops && (
        <Dialog title="循环异常处理预览" close={() => preview(undefined)}>
          <div className="dialogtext">
            所有日期共 {loops.count}{' '}
            条待处理循环异常，含未达阈值和当前筛选外的记录。仅在本机标为无需处理，不能批量撤销。
          </div>
          <footer className="actions">
            <button className="btn" onClick={() => preview(undefined)}>
              取消
            </button>
            <button className="btn primary" disabled={!loops.count} onClick={() => bulk(true)}>
              确认标记 {loops.count} 条
            </button>
          </footer>
        </Dialog>
      )}
    </>
  )
}
